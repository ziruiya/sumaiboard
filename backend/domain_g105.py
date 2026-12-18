"""G1-05 B1 public foundation: lifecycle event base (spec section 2),
block registry + permanent guard rows (PATCH-02-06), dependency object
guards (section 4.2 / 15), fund account balance/holds formalisation
(PATCH-03-09 lock order), post-event tasks and reconciliation records
(section 14.1 / 14.3).

Implements the frozen G1-05 spec (V1.0, PATCHSET-G105-V08-20261130):
- section 1.1 server-side reference validation (existence / same tenant /
  type / business context); cross-tenant direct IDs are refused and the
  refusal is audited on an independent path (LC-64).
- section 1.2 fact precision carrier (fact_at / fact_date /
  fact_precision, strict mutual exclusion; DATE is never promoted to a
  midnight DATETIME; UNKNOWN is never materialised).
- section 2.1 lifecycle_events with the confirmation layer
  (confirmation_status as a real column + confirmation_history append
  rows; confirmed_by != recorded_by; SYSTEM three-identity separation).
- section 2.3 materialisation into conclusion_events through the G1-04
  generation discipline (same insert / identity / audit pattern, inside
  the caller's transaction), conclusion_links append-only link model
  (link_id business identity + link_seq), and conclusion_current_mappings
  registered in the same transaction (double UNIQUE; conflicts go to the
  CONFLICT queue, never last-writer-wins).
- section 2.4 UNMATCHED intake (terms_version_id stays NULL, no
  fictitious version).
- section 2.5 request_key idempotency (same key + different content is a
  CONFLICT, never overwritten) and cross-source duplicate hard blocking.
- section 2.6 correction chains: same root only, current valid head
  only; acceptance and the EVENT_ROOT block are one transaction; guard
  rows are created with the object and never deleted; consumers must
  lock the guard row at the commit point and re-validate under the lock
  (PATCH-02-06 / PATCH-04-04; a read-only check does not count).
- section 2.7 per-kind payload minimum schema, server validated.
- section 14.1 post_event_tasks persisted in the same transaction as
  the source fact for every event kind; fact-driven recovery scan
  regenerates missing tasks idempotently.
- section 14.3 reconciliation_records tracking plus the reverse
  (document -> fact) scan: formal documents without a normative root
  are recorded, never back-filled with fictitious facts.
"""

import hashlib
import json
import re
import uuid
import os
from calendar import monthrange
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from pymysql.err import IntegrityError, OperationalError

from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g105")

NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}

EVENT_KINDS = {
    "CONCLUSION_INITIAL", "CONCLUSION_CHANGE", "CONCLUSION_RENEWAL",
    "STATUTORY_RENEWAL_DETERMINED", "TERMINATION_NOTICE",
    "TERMINATION_AGREED", "TERMINATION_EFFECTIVE", "TERMINATION_CANCELLED",
    "NOTICE_WITHDRAWN", "KEY_HANDOVER", "LEGAL_USE_START", "MOVE_IN",
    "MOVE_OUT_COMPLETED", "RECONTRACT_HANDOVER", "SUCCESSION",
    "RECOVERY_CLAIM_BASIS",
}
AGREEMENT_KINDS = {"CONCLUSION_INITIAL", "CONCLUSION_CHANGE", "CONCLUSION_RENEWAL"}
EVENT_SOURCES = {"SYSTEM", "MANUAL", "MIGRATION", "EXTERNAL_REGISTERED"}
FACT_PRECISIONS = {"DATETIME", "DATE", "UNKNOWN"}
SUBJECT_TYPES = {"MANAGEMENT_CONTRACT", "LEASE"}
SUBJECT_TABLES = {"MANAGEMENT_CONTRACT": "management_contracts", "LEASE": "leases"}
TERMS_TABLES = {"MANAGEMENT_CONTRACT": "contract_terms_versions",
                "LEASE": "lease_terms_versions"}
CONCLUSION_KIND_MAP = {
    "CONCLUSION_INITIAL": "INITIAL",
    "CONCLUSION_CHANGE": "CHANGE",
    "CONCLUSION_RENEWAL": "RENEWAL",
}
CONFIRMATION_STATUSES = {
    "NOT_REQUIRED", "PENDING_CONFIRMATION", "CONFIRMED", "REJECTED",
}
BLOCK_TARGET_TYPES = {"VERSION", "CONTRACT", "OBLIGATION", "EVENT_ROOT", "SETTLEMENT"}
RELEASE_REASON_CODES = {
    "NEW_FACT_RECONCILED",            # (i) new fact determined + re-reconciliation done
    "CORRECTION_REJECTED_OLD_FACT_RECONFIRMED",  # (ii) correction rejected/withdrawn + old fact re-confirmed
}
DEPENDENCY_TARGET_TYPES = {"GRANT", "TEMPLATE_VERSION", "LEGAL_BASELINE"}


def invalid(message):
    raise HTTPException(422, message)


def conflict(message):
    raise HTTPException(409, message)


def _is_int(value):
    return type(value) is int


def _check_str(value, field, max_len, *, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        invalid(f"{field} が正しくありません")
    return value


def register_g105_routes(app, connect, require_actor, audit, normalize_role=None):
    def role_of(actor):
        if normalize_role is not None:
            return normalize_role(actor.account_role)
        return NORMALIZED_ROLES.get(actor.account_role, actor.account_role)

    def require_roles(*roles):
        def dependency(actor=Depends(require_actor)):
            if role_of(actor) not in roles:
                raise HTTPException(403, "この操作を行う権限がありません")
            return actor
        return dependency

    executive = require_roles("executive")
    manager = require_roles("manager", "executive")
    g105_read = require_roles("executive", "hq_finance", "manager")

    # Section 15: fund account balance/holds and dependency guards are
    # written by SYSTEM only (inside fund-operation transactions); human
    # direct writes are prohibited. The SYSTEM identity is carried by a
    # dedicated service token (same pattern as the G1-04 03 identity);
    # unconfigured token = fail-closed for everyone.
    class _G105ServiceActor:
        user_id = None
        account_role = "g105_service"
        store_id = None

    SERVICE_ACTOR = _G105ServiceActor()

    def service_only(x_g105_service_token: str = Header(
            default=None, alias="X-G105-Service-Token")):
        expected = os.environ.get("G105_SERVICE_TOKEN")
        if (not expected or not x_g105_service_token
                or not hashlib.sha256(
                    x_g105_service_token.encode()).hexdigest()
                == hashlib.sha256(expected.encode()).hexdigest()):
            raise HTTPException(403, "SYSTEM 身份でのみ書き込めます")
        return SERVICE_ACTOR

    # -- shared helpers (same discipline as domain_g104) ----------------
    def get(db, table, row_id, *, lock=False):
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?"
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, row_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        return row

    def insert(db, actor, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, created_by, updated_by, {columns}) "
            f"VALUES (?, ?, ?, {placeholders})",
            (TENANT_ID,
             actor.user_id if actor else None,
             actor.user_id if actor else None,
             *values.values()),
        )
        return db.execute("SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def insert_append(db, actor, table, values):
        # Append-only ("追") tables: no updated_by / version maintenance.
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, created_by, {columns}) "
            f"VALUES (?, ?, {placeholders})",
            (TENANT_ID, actor.user_id if actor else None, *values.values()),
        )
        return db.execute("SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def update(db, actor, table, row, values):
        if not values:
            return
        assignments = ", ".join(f"{key}=?" for key in values)
        result = db.execute(
            f"""UPDATE {table} SET {assignments}, updated_by=?, updated_at=UTC_TIMESTAMP(6),
                version=version+1
                WHERE tenant_id=? AND id=? AND version=?""",
            (*values.values(), actor.user_id if actor else None,
             TENANT_ID, row["id"], row["version"]),
        )
        if result.rowcount != 1:
            conflict("他の操作で更新されました。最新のデータを読み込んでください")

    def write(operation):
        try:
            with connect() as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                return operation(db)
        except IntegrityError as error:
            if error.args[0] == 1062:
                conflict("一意制約に違反しています（重複登録）")
            if error.args[0] == 1452:
                invalid("参照先のデータが見つかりません")
            raise
        except OperationalError as error:
            if error.args[0] in {1205, 1213}:
                conflict("同時に変更されています。最新のデータを読み込んでください")
            raise

    def body_of(payload, allowed, required=()):
        if not isinstance(payload, dict):
            invalid("リクエスト形式が正しくありません")
        unknown = payload.keys() - set(allowed)
        if unknown:
            invalid(f"指定・変更できない項目です（{', '.join(sorted(map(str, unknown)))}）")
        missing = [key for key in required if payload.get(key) is None]
        if missing:
            invalid(f"必須項目を入力してください（{', '.join(missing)}）")
        return {key: payload[key] for key in allowed if key in payload}

    def audit105(db, actor, action, target_type, target_id, *,
                 result="SUCCEEDED", ref=None, note=None):
        detail = {"result": result}
        if ref is not None:
            detail["ref"] = ref
        if note is not None:
            detail["note"] = note
        role_override = None
        if actor is not None and getattr(actor, "user_id", None) is None:
            role_override = getattr(actor, "account_role", None) or None
        return audit(
            db, actor.user_id if actor else None, action, target_type,
            target_id, json.dumps(detail, ensure_ascii=False, default=str),
            actor_role_override=role_override,
        )

    def reject_audit(actor, action, target_type, target_id, reason, *, extra=None):
        # Independent refusal audit (LC-64): separate connection so the
        # refusal record survives the rejected operation's rollback.
        detail = {"result": "REJECTED", "reason": reason}
        if extra is not None:
            detail.update(extra)
        detail_json = json.dumps(detail, ensure_ascii=False, default=str)
        with connect() as db2:
            has_events = db2.execute(
                """SELECT 1 FROM information_schema.TABLES
                   WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='audit_events'"""
            ).fetchone()
            if has_events is None:
                return None
            return audit(
                db2, actor.user_id if actor else None, action, target_type,
                target_id, detail_json, result="REJECTED",
                error_code=str(action).upper().replace(".", "_")[:80],
            )

    def ref_or_reject(db, actor, table, row_id, field, action):
        """Section 1.1 server-side validation: existence + same tenant.
        A directly specified foreign-tenant / missing ID is refused and
        the refusal is independently audited (LC-64)."""
        if row_id is None:
            return None
        if not _is_int(row_id):
            invalid(f"{field} は整数で指定してください")
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?",
            (TENANT_ID, row_id)).fetchone()
        if row is None:
            reject_audit(actor, action, table, row_id,
                         "REFERENCE_NOT_FOUND_OR_CROSS_TENANT",
                         extra={"field": field})
            raise HTTPException(404, "対象データが見つかりません")
        return row

    # -- precision (spec 1.2) -------------------------------------------
    def validate_precision(fact_at_raw, fact_date_raw, precision):
        if precision not in FACT_PRECISIONS:
            invalid("fact_precision が正しくありません")
        fact_at = None
        fact_date = None
        if fact_at_raw is not None:
            if isinstance(fact_at_raw, datetime):
                fact_at = fact_at_raw
            else:
                try:
                    fact_at = datetime.fromisoformat(str(fact_at_raw))
                except ValueError:
                    invalid("fact_at の日時が正しくありません")
        if fact_date_raw is not None:
            if isinstance(fact_date_raw, date) and not isinstance(fact_date_raw, datetime):
                fact_date = fact_date_raw
            else:
                try:
                    fact_date = date.fromisoformat(str(fact_date_raw)[:10])
                except ValueError:
                    invalid("fact_date の日付が正しくありません")
        if precision == "DATETIME":
            if fact_at is None or fact_date is not None:
                invalid("DATETIME 精度では fact_at のみが必要です（fact_date は保持しません）")
        elif precision == "DATE":
            # A DATE fact is never promoted to a midnight DATETIME.
            if fact_date is None or fact_at is not None:
                invalid("DATE 精度では fact_date のみが必要です（真夜中への昇格は禁止）")
        else:  # UNKNOWN
            if fact_at is not None or fact_date is not None:
                invalid("UNKNOWN 精度では fact_at / fact_date は共に NULL です")
        return fact_at, fact_date

    def validate_agreement_precision(agreement_at_raw, agreement_date_raw,
                                     agreement_precision):
        if agreement_precision is None:
            if agreement_at_raw is not None or agreement_date_raw is not None:
                invalid("agreement_precision が必要です")
            return None, None, None
        at, dt = validate_precision(agreement_at_raw, agreement_date_raw,
                                    agreement_precision)
        return at, dt, agreement_precision

    # -- payload minimum schema (spec 2.7) -------------------------------
    def validate_payload(db, actor, event_kind, payload, subject_type):
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            invalid("payload はオブジェクトで指定してください")

        def need(key):
            if payload.get(key) is None:
                invalid(f"payload.{key} は必須です（{event_kind}）")
            return payload[key]

        if event_kind in AGREEMENT_KINDS:
            need("terms_basis")
            party = need("counterparty_party_id")
            ref_or_reject(db, actor, "parties", party,
                          "payload.counterparty_party_id",
                          "g105.lifecycle_events.register")
            if event_kind in ("CONCLUSION_CHANGE", "CONCLUSION_RENEWAL"):
                ids = need("amendment_ids")
                if not isinstance(ids, list) or not ids:
                    invalid("payload.amendment_ids は 1 件以上の配列が必要です")
                amendment_table = ("management_contract_amendments"
                                   if subject_type == "MANAGEMENT_CONTRACT"
                                   else "lease_amendments")
                for amendment_id in ids:
                    ref_or_reject(db, actor, amendment_table, amendment_id,
                                  "payload.amendment_ids",
                                  "g105.lifecycle_events.register")
                version_map = need("amendment_version_map")
                if not isinstance(version_map, dict):
                    invalid("payload.amendment_version_map はオブジェクトが必要です")
        elif event_kind == "TERMINATION_NOTICE":
            need("notice_by")
            need("notice_method")
        elif event_kind == "TERMINATION_AGREED":
            need("effective_end_date")
            need("agreement_evidence_ref")
        elif event_kind == "TERMINATION_EFFECTIVE":
            if need("end_kind") not in (
                    "EXPIRY", "AGREED", "UNILATERAL", "STATUTORY_CAUSE"):
                invalid("payload.end_kind が正しくありません")
            need("basis_ref")
            need("qualification_ref")
        elif event_kind == "TERMINATION_CANCELLED":
            need("cancels_event_id")
            need("agreement_evidence_ref")
        elif event_kind in ("KEY_HANDOVER", "MOVE_IN", "MOVE_OUT_COMPLETED"):
            need("actor")
            need("counterpart")
            need("evidence_ref")
        elif event_kind == "LEGAL_USE_START":
            need("use_start_date")
            need("basis_ref")
        elif event_kind == "RECONTRACT_HANDOVER":
            ref_or_reject(db, actor, "leases", need("old_lease_id"),
                          "payload.old_lease_id", "g105.lifecycle_events.register")
            ref_or_reject(db, actor, "leases", need("new_lease_id"),
                          "payload.new_lease_id", "g105.lifecycle_events.register")
            if need("occupancy_continuity") != "CONTINUOUS":
                invalid("payload.occupancy_continuity は CONTINUOUS 固定です")
            need("deposit_disposition_ref")
        elif event_kind == "NOTICE_WITHDRAWN":
            need("withdrawn_notice_event_id")
            need("counterparty_consent_evidence_ref")
        elif event_kind == "STATUTORY_RENEWAL_DETERMINED":
            need("determination_ref")
        elif event_kind == "SUCCESSION":
            ref_or_reject(db, actor, "parties", need("predecessor_party_id"),
                          "payload.predecessor_party_id",
                          "g105.lifecycle_events.register")
            successor = payload.get("successor_party_id")
            mapping_ref = payload.get("succession_mapping_ref")
            if successor is not None:
                ref_or_reject(db, actor, "parties", successor,
                              "payload.successor_party_id",
                              "g105.lifecycle_events.register")
            if successor is None or mapping_ref is None:
                if not payload.get("status_note"):
                    invalid("承継未確定時は status_note（注記）が必須です")
        elif event_kind == "RECOVERY_CLAIM_BASIS":
            need("recovery_claim_ref")
            if need("basis_kind") not in ("NEW_AGREEMENT", "LEGAL_DETERMINATION"):
                invalid("payload.basis_kind が正しくありません")
            need("settlement_revision_ref")
        return payload

    # -- block registry / guard rows (PATCH-02-06) -----------------------
    def ensure_block_guard(db, actor, target_type, target_id):
        row = db.execute(
            """SELECT * FROM block_registry
               WHERE tenant_id=? AND target_type=? AND target_id=?""",
            (TENANT_ID, target_type, target_id)).fetchone()
        if row is not None:
            return row
        row_id = insert(db, actor, "block_registry", dict(
            block_id=0, target_type=target_type, target_id=target_id,
            is_blocked=0,
        ))
        db.execute(
            "UPDATE block_registry SET block_id=? WHERE tenant_id=? AND id=?",
            (row_id, TENANT_ID, row_id))
        return get(db, "block_registry", row_id)

    def lock_block_guard(db, actor, target_type, target_id):
        ensure_block_guard(db, actor, target_type, target_id)
        return db.execute(
            """SELECT * FROM block_registry
               WHERE tenant_id=? AND target_type=? AND target_id=?
               FOR UPDATE""",
            (TENANT_ID, target_type, target_id)).fetchone()

    def assert_not_blocked(db, actor, target_type, target_id):
        """Consumer commit-point protocol (PATCH-02-06 / PATCH-04-04):
        lock the permanent guard row inside the committing transaction
        and re-validate the block state under the lock. A read-only
        check outside the lock does not satisfy the protocol."""
        guard = lock_block_guard(db, actor, target_type, target_id)
        if guard["is_blocked"]:
            conflict(
                f"阻断中です（{target_type}:{target_id} reason="
                f"{guard['block_reason']}）")
        return guard

    def ensure_dependency_guard(db, actor, target_type, target_id):
        row = db.execute(
            """SELECT * FROM dependency_object_guards
               WHERE tenant_id=? AND target_type=? AND target_id=?""",
            (TENANT_ID, target_type, target_id)).fetchone()
        if row is not None:
            return row
        row_id = insert(db, actor, "dependency_object_guards", dict(
            guard_id=0, target_type=target_type, target_id=target_id,
        ))
        db.execute(
            """UPDATE dependency_object_guards SET guard_id=?
               WHERE tenant_id=? AND id=?""",
            (row_id, TENANT_ID, row_id))
        return get(db, "dependency_object_guards", row_id)

    # -- fund accounts (PATCH-03-09) --------------------------------------
    def lock_fund_account(db, account_id):
        """PATCH-03-09 canonical order position for fund operations:
        the fund account balance row and its hold rows (account id
        ascending) are locked here, and balance/holds are re-read under
        the lock before any fund operation commits. B1 fund operations
        (hold create/release, balance adjust) acquire locks only in the
        canonical full order; this helper is the account-position step."""
        account = db.execute(
            "SELECT * FROM fund_accounts WHERE tenant_id=? AND id=? FOR UPDATE",
            (TENANT_ID, account_id)).fetchone()
        if account is None:
            raise HTTPException(404, "対象データが見つかりません")
        holds = db.execute(
            """SELECT * FROM fund_account_holds
               WHERE tenant_id=? AND account_id=? AND status='ACTIVE'
               ORDER BY id FOR UPDATE""",
            (TENANT_ID, account_id)).fetchall()
        return account, holds

    def active_hold_total(holds):
        return sum(int(h["amount"]) for h in holds)

    # -- lifecycle helpers -------------------------------------------------
    def event_view(row, db=None):
        view = dict(row)
        for key in ("payload", "equivalence_evidence", "agreeing_parties"):
            if isinstance(view.get(key), str):
                try:
                    view[key] = json.loads(view[key])
                except ValueError:
                    pass
        for key in ("fact_at", "fact_date", "agreement_at", "agreement_date",
                    "confirmed_at", "created_at", "updated_at"):
            if view.get(key) is not None:
                view[key] = str(view[key])
        if db is not None:
            link = db.execute(
                """SELECT * FROM conclusion_links
                   WHERE tenant_id=? AND lifecycle_event_id=?
                   ORDER BY link_seq DESC LIMIT 1""",
                (TENANT_ID, row["id"])).fetchone()
            view["current_link_status"] = link["link_status"] if link else None
            view["current_conclusion_event_id"] = (
                link["conclusion_event_id"] if link else None)
        return view

    def _canon_json(value):
        # JSON-carried content fields are fingerprinted as the parsed
        # object (same treatment as payload), so the request-side value
        # and the stored JSON text canonicalise identically.
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return value
        return value

    def content_fingerprint(values):
        canon = {
            "subject_type": values["subject_type"],
            "subject_id": values["subject_id"],
            "event_kind": values["event_kind"],
            "fact_at": str(values.get("fact_at")) if values.get("fact_at") else None,
            "fact_date": str(values.get("fact_date")) if values.get("fact_date") else None,
            "fact_precision": values["fact_precision"],
            "source": values["source"],
            "source_ref": values.get("source_ref"),
            "external_fact_key": values.get("external_fact_key"),
            "agreement_at": str(values.get("agreement_at")) if values.get("agreement_at") else None,
            "agreement_date": str(values.get("agreement_date")) if values.get("agreement_date") else None,
            "agreement_precision": values.get("agreement_precision"),
            "agreeing_parties": _canon_json(values.get("agreeing_parties")),
            "agreement_evidence_ref": values.get("agreement_evidence_ref"),
            "terms_version_id": values.get("terms_version_id"),
            "final_content_hash": values.get("final_content_hash"),
            "equivalence_evidence": _canon_json(
                values.get("equivalence_evidence")),
            "payload": values.get("payload") or {},
            "evidence_file_id": values.get("evidence_file_id"),
            "supersedes_event_id": values.get("supersedes_event_id"),
        }
        return hashlib.sha256(json.dumps(
            canon, sort_keys=True, ensure_ascii=False, default=str
        ).encode()).hexdigest()

    def row_fingerprint(row):
        payload = row["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        return content_fingerprint(dict(
            subject_type=row["subject_type"], subject_id=row["subject_id"],
            event_kind=row["event_kind"], fact_at=row["fact_at"],
            fact_date=row["fact_date"], fact_precision=row["fact_precision"],
            source=row["source"], source_ref=row["source_ref"],
            external_fact_key=row["external_fact_key"],
            agreement_at=row["agreement_at"],
            agreement_date=row["agreement_date"],
            agreement_precision=row["agreement_precision"],
            agreeing_parties=_canon_json(row["agreeing_parties"]),
            agreement_evidence_ref=row["agreement_evidence_ref"],
            terms_version_id=row["terms_version_id"],
            final_content_hash=row["final_content_hash"],
            equivalence_evidence=_canon_json(row["equivalence_evidence"]),
            payload=payload, evidence_file_id=row["evidence_file_id"],
            supersedes_event_id=row["supersedes_event_id"],
        ))

    def current_head(db, root_event_id):
        rows = db.execute(
            """SELECT * FROM lifecycle_events
               WHERE tenant_id=? AND root_event_id=? ORDER BY id""",
            (TENANT_ID, root_event_id)).fetchall()
        if not rows:
            return None
        superseded_by_valid = {
            r["supersedes_event_id"] for r in rows
            if r["supersedes_event_id"] is not None
            and r["confirmation_status"] in ("CONFIRMED", "NOT_REQUIRED")
        }
        valid = [r for r in rows
                 if r["confirmation_status"] in ("CONFIRMED", "NOT_REQUIRED")
                 and r["id"] not in superseded_by_valid]
        if valid:
            return valid[-1]
        return None

    def create_task(db, actor, event, task_kind):
        existing = db.execute(
            """SELECT * FROM post_event_tasks
               WHERE tenant_id=? AND source_event_id=? AND task_kind=?""",
            (TENANT_ID, event["id"], task_kind)).fetchone()
        if existing is not None:
            return existing
        row_id = insert(db, actor, "post_event_tasks", dict(
            source_event_id=event["id"], task_kind=task_kind,
            status="PENDING", attempt_count=0,
        ))
        return get(db, "post_event_tasks", row_id)

    def default_task_kind(event):
        if (event["event_kind"] in AGREEMENT_KINDS
                and event["subject_type"] == "MANAGEMENT_CONTRACT"):
            return "OBLIGATION_RECONCILIATION"
        return "FACT_PROCESSING"

    def record_reconciliation(db, actor, recon_key, subject_ref, duty_kind,
                              detail, fact_ref=None):
        existing = db.execute(
            """SELECT * FROM reconciliation_records
               WHERE tenant_id=? AND recon_key=?""",
            (TENANT_ID, recon_key)).fetchone()
        if existing is not None:
            if existing["status"] == "OPEN":
                db.execute(
                    """UPDATE reconciliation_records
                       SET last_checked_at=UTC_TIMESTAMP(6)
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, existing["id"]))
            return existing
        row_id = insert(db, actor, "reconciliation_records", dict(
            recon_key=recon_key, subject_ref=subject_ref, fact_ref=fact_ref,
            duty_kind=duty_kind, status="OPEN", detail=detail,
        ))
        return get(db, "reconciliation_records", row_id)

    def append_link(db, actor, event, conclusion_event_id, status, detail=None):
        root = db.execute(
            """SELECT * FROM conclusion_links
               WHERE tenant_id=? AND lifecycle_event_id=? AND link_seq=1""",
            (TENANT_ID, event["id"])).fetchone()
        if root is None:
            row_id = insert_append(db, actor, "conclusion_links", dict(
                link_id=0, link_seq=1, lifecycle_event_id=event["id"],
                conclusion_event_id=conclusion_event_id,
                link_status=status, link_detail=detail,
                resolved_at=datetime.utcnow() if status == "LINKED" else None,
            ))
            db.execute(
                """UPDATE conclusion_links SET link_id=?
                   WHERE tenant_id=? AND id=?""",
                (row_id, TENANT_ID, row_id))
            return get(db, "conclusion_links", row_id)
        last = db.execute(
            """SELECT * FROM conclusion_links
               WHERE tenant_id=? AND link_id=? ORDER BY link_seq DESC LIMIT 1""",
            (TENANT_ID, root["link_id"])).fetchone()
        if (last["link_status"] == status
                and last["conclusion_event_id"] == conclusion_event_id):
            return last
        row_id = insert_append(db, actor, "conclusion_links", dict(
            link_id=root["link_id"], link_seq=last["link_seq"] + 1,
            lifecycle_event_id=event["id"],
            conclusion_event_id=conclusion_event_id,
            link_status=status, link_detail=detail,
            resolved_at=datetime.utcnow() if status == "LINKED" else None,
        ))
        return get(db, "conclusion_links", row_id)

    def materialize(db, actor, event):
        """Materialise a confirmed agreement fact into conclusion_events
        following the G1-04 generation discipline (identity lookup,
        insert, success audit) inside the current transaction, then
        register conclusion_current_mappings in the same transaction.
        Returns the resulting link status."""
        contract_id = event["subject_id"]
        ce_kind = CONCLUSION_KIND_MAP[event["event_kind"]]
        fact_at = event["fact_at"]
        fact_date = event["fact_date"]
        tv_id = event["terms_version_id"]
        if fact_at is not None:
            identity_sql = """SELECT * FROM conclusion_events
                WHERE tenant_id=? AND contract_id=? AND event_kind=?
                  AND fact_at=?
                  AND (terms_version_id=? OR (terms_version_id IS NULL AND ? IS NULL))
                FOR UPDATE"""
            identity_params = (TENANT_ID, contract_id, ce_kind, fact_at,
                               tv_id, tv_id)
        else:
            identity_sql = """SELECT * FROM conclusion_events
                WHERE tenant_id=? AND contract_id=? AND event_kind=?
                  AND fact_date=?
                  AND (terms_version_id=? OR (terms_version_id IS NULL AND ? IS NULL))
                FOR UPDATE"""
            identity_params = (TENANT_ID, contract_id, ce_kind, fact_date,
                               tv_id, tv_id)
        ce = db.execute(identity_sql, identity_params).fetchone()
        if ce is None:
            ce_id = insert(db, actor, "conclusion_events", dict(
                contract_id=contract_id, event_kind=ce_kind,
                fact_at=fact_at, fact_date=fact_date,
                fact_precision=event["fact_precision"],
                terms_version_id=tv_id, source=event["source"],
                source_ref=f"LIFECYCLE:{event['id']}",
                equivalence_evidence=(
                    json.dumps(event["equivalence_evidence"], ensure_ascii=False)
                    if event.get("equivalence_evidence") else None),
                recorded_by=event["recorded_by"] or actor.user_id,
            ))
            audit105(db, actor, "g104.conclusion_events.create",
                     "conclusion_events", ce_id,
                     ref=f"contract:{contract_id}:{ce_kind}")
            ce = get(db, "conclusion_events", ce_id)
        # Current mapping registration (same transaction; double UNIQUE
        # is the serialisation point -- conflicts go to the CONFLICT
        # queue, never last-writer-wins).
        root_id = event["root_event_id"]
        existing_map = db.execute(
            """SELECT * FROM conclusion_current_mappings
               WHERE tenant_id=? AND lifecycle_root_id=?""",
            (TENANT_ID, root_id)).fetchone()
        if existing_map is not None and int(existing_map["conclusion_event_id"]) != int(ce["id"]):
            link = append_link(db, actor, event, ce["id"], "CONFLICT",
                               "current mapping already bound to another "
                               "conclusion_event for this root")
            record_reconciliation(
                db, actor, f"MAPPING_CONFLICT:{root_id}",
                f"lifecycle_root:{root_id}", "MAPPING_CONFLICT",
                "conclusion_current_mappings conflict; queued as CONFLICT")
            return "CONFLICT"
        other_map = db.execute(
            """SELECT * FROM conclusion_current_mappings
               WHERE tenant_id=? AND conclusion_event_id=?""",
            (TENANT_ID, ce["id"])).fetchone()
        if other_map is not None and int(other_map["lifecycle_root_id"]) != int(root_id):
            append_link(db, actor, event, ce["id"], "CONFLICT",
                        "conclusion_event already bound to another root")
            record_reconciliation(
                db, actor, f"MAPPING_CONFLICT:{root_id}",
                f"lifecycle_root:{root_id}", "MAPPING_CONFLICT",
                "conclusion_event bound to another lifecycle root")
            return "CONFLICT"
        link_status = "LINKED" if tv_id is not None else "UNMATCHED"
        link = append_link(db, actor, event, ce["id"], link_status)
        if existing_map is None:
            insert(db, actor, "conclusion_current_mappings", dict(
                lifecycle_root_id=root_id, source_lifecycle_event_id=event["id"],
                conclusion_event_id=ce["id"], current_link_id=link["link_id"],
            ))
        else:
            update(db, actor, "conclusion_current_mappings", existing_map, dict(
                source_lifecycle_event_id=event["id"],
                conclusion_event_id=ce["id"], current_link_id=link["link_id"],
            ))
        return link_status

    # -- lifecycle event registration (spec 2.1-2.7) ----------------------
    @router.post("/lifecycle-events", status_code=201)
    def register_lifecycle_event(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("subject_type", "subject_id", "event_kind", "fact_at",
             "fact_date", "fact_precision", "source", "source_ref",
             "request_key", "external_fact_key", "agreement_at",
             "agreement_date", "agreement_precision", "agreeing_parties",
             "agreement_evidence_ref", "final_content_hash",
             "terms_version_id", "equivalence_evidence", "payload",
             "evidence_file_id", "supersedes_event_id",
             "confirmation_status"),
            required=("subject_type", "subject_id", "event_kind",
                      "fact_precision", "source", "request_key"),
        )
        if values["subject_type"] not in SUBJECT_TYPES:
            invalid("subject_type が正しくありません")
        if values["event_kind"] not in EVENT_KINDS:
            invalid("event_kind が正しくありません")
        if values["source"] not in EVENT_SOURCES:
            invalid("source が正しくありません")
        _check_str(values["request_key"], "request_key", 160)
        if values.get("source_ref") is not None:
            _check_str(values["source_ref"], "source_ref", 120)
        if values.get("external_fact_key") is not None:
            _check_str(values["external_fact_key"], "external_fact_key", 160)
        if values.get("final_content_hash") is not None:
            _check_str(values["final_content_hash"], "final_content_hash", 64)
        fact_at, fact_date = validate_precision(
            values.get("fact_at"), values.get("fact_date"),
            values["fact_precision"])
        agreement_at, agreement_date, agreement_precision = \
            validate_agreement_precision(
                values.get("agreement_at"), values.get("agreement_date"),
                values.get("agreement_precision"))
        if values["event_kind"] in AGREEMENT_KINDS:
            if values.get("agreement_precision") is None:
                invalid("合意系イベントには agreement_at / agreement_precision が必須です")
            if not values.get("agreeing_parties"):
                invalid("合意系イベントには agreeing_parties が必須です")
            if not values.get("agreement_evidence_ref"):
                invalid("合意系イベントには agreement_evidence_ref が必須です")
            if not values.get("final_content_hash"):
                invalid("合意系イベントには final_content_hash が必須です")
        requested_status = values.get("confirmation_status")
        if requested_status is not None and requested_status not in (
                "NOT_REQUIRED", "PENDING_CONFIRMATION"):
            invalid("登録時の confirmation_status は NOT_REQUIRED / "
                    "PENDING_CONFIRMATION のみ指定できます")
        if values["fact_precision"] == "UNKNOWN" and requested_status == "NOT_REQUIRED":
            invalid("UNKNOWN 精度の事実は PENDING_CONFIRMATION で保持します")

        def operation(db):
            subject = ref_or_reject(
                db, actor, SUBJECT_TABLES[values["subject_type"]],
                values["subject_id"], "subject_id",
                "g105.lifecycle_events.register")
            if values.get("terms_version_id") is not None:
                tv = ref_or_reject(
                    db, actor, TERMS_TABLES[values["subject_type"]],
                    values["terms_version_id"], "terms_version_id",
                    "g105.lifecycle_events.register")
                if int(tv["contract_id"]) != int(values["subject_id"]):
                    invalid("terms_version_id が subject と一致しません")
            if values.get("evidence_file_id") is not None:
                ref_or_reject(db, actor, "stored_files",
                              values["evidence_file_id"], "evidence_file_id",
                              "g105.lifecycle_events.register")
            event_payload = validate_payload(
                db, actor, values["event_kind"], values.get("payload") or {},
                values["subject_type"])

            # request_key idempotency (2.5): same key + same content
            # returns the existing row; same key + different content is
            # a CONFLICT and is never overwritten.
            existing = db.execute(
                """SELECT * FROM lifecycle_events
                   WHERE tenant_id=? AND request_key=? FOR UPDATE""",
                (TENANT_ID, values["request_key"])).fetchone()
            normalised = dict(
                subject_type=values["subject_type"],
                subject_id=values["subject_id"],
                event_kind=values["event_kind"], fact_at=fact_at,
                fact_date=fact_date, fact_precision=values["fact_precision"],
                source=values["source"], source_ref=values.get("source_ref"),
                external_fact_key=values.get("external_fact_key"),
                agreement_at=agreement_at, agreement_date=agreement_date,
                agreement_precision=agreement_precision,
                agreeing_parties=values.get("agreeing_parties"),
                agreement_evidence_ref=values.get("agreement_evidence_ref"),
                terms_version_id=values.get("terms_version_id"),
                final_content_hash=values.get("final_content_hash"),
                equivalence_evidence=values.get("equivalence_evidence"),
                payload=event_payload,
                evidence_file_id=values.get("evidence_file_id"),
                supersedes_event_id=values.get("supersedes_event_id"),
            )
            if existing is not None:
                if row_fingerprint(existing) == content_fingerprint(normalised):
                    return event_view(existing, db)
                # The conflict record must survive the rejection, so it
                # is written on an independent connection before raising.
                with connect() as db2:
                    db2.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                    record_reconciliation(
                        db2, actor,
                        f"REQUEST_KEY_CONFLICT:{values['request_key']}",
                        f"lifecycle_event:{existing['id']}",
                        "REQUEST_KEY_CONFLICT",
                        "same request_key with different content; not overwritten")
                conflict("同一 request_key で異なる内容が送られました（CONFLICT）")

            # Correction chain validation (2.6).
            supersedes = None
            root_event_id = None
            if values.get("supersedes_event_id") is not None:
                supersedes = ref_or_reject(
                    db, actor, "lifecycle_events",
                    values["supersedes_event_id"], "supersedes_event_id",
                    "g105.lifecycle_events.register")
                db.execute(
                    "SELECT * FROM lifecycle_events WHERE tenant_id=? AND id=? FOR UPDATE",
                    (TENANT_ID, supersedes["id"])).fetchone()
                if int(supersedes["subject_id"]) != int(values["subject_id"]) \
                        or supersedes["subject_type"] != values["subject_type"]:
                    invalid("更正は同一 subject の事実根にのみ可能です")
                if supersedes["event_kind"] != values["event_kind"]:
                    invalid("更正行の event_kind は事実根と一致しなければなりません")
                head = current_head(db, supersedes["root_event_id"])
                if head is None or int(head["id"]) != int(supersedes["id"]):
                    invalid("更正は現在の有効チェーン先頭にのみ追加できます")
                root_event_id = supersedes["root_event_id"]

            # Confirmation layer defaults (2.1/2.3).
            if requested_status is not None:
                confirmation_status = requested_status
            elif values["fact_precision"] == "UNKNOWN":
                confirmation_status = "PENDING_CONFIRMATION"
            elif (values["event_kind"] in AGREEMENT_KINDS
                    and values["source"] != "SYSTEM"):
                confirmation_status = "PENDING_CONFIRMATION"
            else:
                confirmation_status = "NOT_REQUIRED"

            # Cross-source duplicate detection (2.5): candidates are
            # matched on subject + kind + external fact key / final
            # content hash / fact day. An unresolved candidate hard
            # blocks a second materialisation.
            duplicate_of = None
            if values["event_kind"] in AGREEMENT_KINDS \
                    and values.get("supersedes_event_id") is None:
                candidates = db.execute(
                    """SELECT * FROM lifecycle_events
                       WHERE tenant_id=? AND subject_type=? AND subject_id=?
                         AND event_kind=? AND confirmation_status<>'REJECTED'
                         AND supersedes_event_id IS NULL
                         AND ((external_fact_key IS NOT NULL AND external_fact_key=?)
                              OR (final_content_hash IS NOT NULL AND final_content_hash=?)
                              OR (fact_date IS NOT NULL AND fact_date=?)
                              OR (fact_at IS NOT NULL AND fact_at=?))
                       ORDER BY id LIMIT 1""",
                    (TENANT_ID, values["subject_type"], values["subject_id"],
                     values["event_kind"], values.get("external_fact_key"),
                     values.get("final_content_hash"), fact_date, fact_at),
                ).fetchone()
                if candidates is not None:
                    duplicate_of = candidates["id"]
                    confirmation_status = "PENDING_CONFIRMATION"

            recorded_actor_type = "SYSTEM" if values["source"] == "SYSTEM" else "USER"
            row_id = insert_append(db, actor, "lifecycle_events", dict(
                subject_type=values["subject_type"],
                subject_id=values["subject_id"],
                event_kind=values["event_kind"],
                fact_at=fact_at, fact_date=fact_date,
                fact_precision=values["fact_precision"],
                source=values["source"], source_ref=values.get("source_ref"),
                request_key=values["request_key"],
                external_fact_key=values.get("external_fact_key"),
                agreement_at=agreement_at, agreement_date=agreement_date,
                agreement_precision=agreement_precision,
                agreeing_parties=(json.dumps(values["agreeing_parties"],
                                             ensure_ascii=False)
                                  if values.get("agreeing_parties") else None),
                agreement_evidence_ref=values.get("agreement_evidence_ref"),
                final_content_hash=values.get("final_content_hash"),
                terms_version_id=values.get("terms_version_id"),
                equivalence_evidence=(json.dumps(values["equivalence_evidence"],
                                                 ensure_ascii=False)
                                      if values.get("equivalence_evidence") else None),
                payload=json.dumps(event_payload, ensure_ascii=False),
                evidence_file_id=values.get("evidence_file_id"),
                supersedes_event_id=values.get("supersedes_event_id"),
                root_event_id=root_event_id if root_event_id is not None else 0,
                confirmation_status=confirmation_status,
                recorded_by=actor.user_id,
                recorded_actor_type=recorded_actor_type,
                initiated_by=actor.user_id if recorded_actor_type == "SYSTEM" else None,
                duplicate_of_event_id=duplicate_of,
            ))
            if root_event_id is None:
                root_event_id = row_id
                db.execute(
                    """UPDATE lifecycle_events SET root_event_id=?
                       WHERE tenant_id=? AND id=?""",
                    (root_event_id, TENANT_ID, row_id))
            event = get(db, "lifecycle_events", row_id)

            # Permanent guard row for the fact root, created in the same
            # transaction as the object (PATCH-02-06); never deleted.
            ensure_block_guard(db, actor, "EVENT_ROOT", root_event_id)

            if duplicate_of is not None:
                record_reconciliation(
                    db, actor, f"DUPLICATE_CANDIDATE:{row_id}",
                    f"lifecycle_event:{row_id}", "DUPLICATE_CANDIDATE",
                    f"duplicate candidate of lifecycle_event:{duplicate_of}; "
                    "materialisation hard-blocked pending human determination")

            # Correction acceptance + EVENT_ROOT block are atomic (2.6):
            # the block is set in this same transaction, under the guard
            # row lock, and the link is marked CORRECTION_PENDING.
            if supersedes is not None:
                guard = lock_block_guard(db, actor, "EVENT_ROOT", root_event_id)
                db.execute(
                    """UPDATE block_registry
                       SET is_blocked=1, block_reason='CORRECTION_PENDING',
                           set_by=?, set_at=UTC_TIMESTAMP(6),
                           set_reason='correction accepted for root',
                           released_by=NULL, released_at=NULL,
                           release_reason_code=NULL, release_reason=NULL,
                           updated_by=?, updated_at=UTC_TIMESTAMP(6),
                           version=version+1
                       WHERE tenant_id=? AND id=?""",
                    (actor.user_id, actor.user_id, TENANT_ID, guard["id"]))
                head_link = db.execute(
                    """SELECT * FROM conclusion_links
                       WHERE tenant_id=? AND lifecycle_event_id=?
                       ORDER BY link_seq DESC LIMIT 1""",
                    (TENANT_ID, supersedes["id"])).fetchone()
                if head_link is not None and head_link["conclusion_event_id"]:
                    append_link(db, actor, supersedes,
                                head_link["conclusion_event_id"],
                                "CORRECTION_PENDING",
                                f"correction event {row_id} accepted")

            # Post-event task persisted with the fact (14.1, all kinds).
            create_task(db, actor, event, default_task_kind(event))

            # Materialisation (2.3/2.4): only for management agreement
            # facts whose confirmation layer is settled and whose
            # precision is known. UNKNOWN never materialises.
            if (values["event_kind"] in AGREEMENT_KINDS
                    and values["subject_type"] == "MANAGEMENT_CONTRACT"
                    and confirmation_status in ("CONFIRMED", "NOT_REQUIRED")
                    and values["fact_precision"] != "UNKNOWN"
                    and duplicate_of is None):
                materialize(db, actor, event)
            elif (values["event_kind"] in AGREEMENT_KINDS
                    and values["subject_type"] == "MANAGEMENT_CONTRACT"
                    and values["fact_precision"] != "UNKNOWN"
                    and duplicate_of is None):
                append_link(db, actor, event, None, "PENDING_LINK")

            audit105(db, actor, "g105.lifecycle_events.register",
                     "lifecycle_events", row_id,
                     ref=f"{values['subject_type']}:{values['subject_id']}:"
                         f"{values['event_kind']}")
            return event_view(get(db, "lifecycle_events", row_id), db)

        return write(operation)

    @router.get("/lifecycle-events/{event_id}", dependencies=[Depends(g105_read)])
    def get_lifecycle_event(event_id: int):
        with connect() as db:
            return event_view(get(db, "lifecycle_events", event_id), db)

    @router.get("/lifecycle-events", dependencies=[Depends(g105_read)])
    def list_lifecycle_events(subject_type: str = None, subject_id: int = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if subject_type is not None:
            clauses.append("subject_type=?")
            args.append(subject_type)
        if subject_id is not None:
            clauses.append("subject_id=?")
            args.append(subject_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM lifecycle_events
                    WHERE {' AND '.join(clauses)} ORDER BY id""", args).fetchall()
            return [event_view(row, db) for row in rows]

    @router.post("/lifecycle-events/{event_id}/confirm")
    def confirm_lifecycle_event(event_id: int, payload: dict,
                                actor=Depends(executive)):
        values = body_of(payload, ("decision", "evidence_ref", "reason"),
                         required=("decision",))
        if values["decision"] not in ("CONFIRMED", "REJECTED"):
            invalid("decision が正しくありません")

        def operation(db):
            event = get(db, "lifecycle_events", event_id, lock=True)
            if event["confirmation_status"] != "PENDING_CONFIRMATION":
                invalid("PENDING_CONFIRMATION の事実のみ確認できます")
            if (event["recorded_actor_type"] == "USER"
                    and event["recorded_by"] is not None
                    and int(event["recorded_by"]) == int(actor.user_id)):
                invalid("確認者は登記者と別でなければなりません（confirmed_by ≠ recorded_by）")
            if values["decision"] == "CONFIRMED" and event["duplicate_of_event_id"]:
                invalid("重複候補が未解消のため実体化できません（同一事実の確定が先です）")
            from_status = event["confirmation_status"]
            insert_append(db, actor, "confirmation_history", dict(
                event_id=event_id, from_status=from_status,
                to_status=values["decision"], actor_id=actor.user_id,
                actor_type="USER", evidence_ref=values.get("evidence_ref"),
                reason=values.get("reason"),
            ))
            db.execute(
                """UPDATE lifecycle_events
                   SET confirmation_status=?, confirmed_by=?, confirmed_at=UTC_TIMESTAMP(6),
                       confirmation_evidence_ref=?
                   WHERE tenant_id=? AND id=?""",
                (values["decision"], actor.user_id,
                 values.get("evidence_ref"), TENANT_ID, event_id))
            event = get(db, "lifecycle_events", event_id)
            if values["decision"] == "CONFIRMED":
                if (event["event_kind"] in AGREEMENT_KINDS
                        and event["subject_type"] == "MANAGEMENT_CONTRACT"
                        and event["fact_precision"] != "UNKNOWN"):
                    materialize(db, actor, event)
            else:  # REJECTED
                if event["supersedes_event_id"] is not None:
                    # Correction did not stand: release the EVENT_ROOT
                    # block with reason class (ii) in the same
                    # transaction (2.6), after re-confirming the old
                    # fact remains the valid head.
                    guard = lock_block_guard(
                        db, actor, "EVENT_ROOT", event["root_event_id"])
                    if guard["is_blocked"]:
                        db.execute(
                            """UPDATE block_registry
                               SET is_blocked=0, released_by=?,
                                   released_at=UTC_TIMESTAMP(6),
                                   release_reason_code=
                                     'CORRECTION_REJECTED_OLD_FACT_RECONFIRMED',
                                   release_reason=?,
                                   updated_by=?, updated_at=UTC_TIMESTAMP(6),
                                   version=version+1
                               WHERE tenant_id=? AND id=?""",
                            (actor.user_id,
                             values.get("reason") or "correction rejected",
                             actor.user_id, TENANT_ID, guard["id"]))
                    head = current_head(db, event["root_event_id"])
                    if head is not None:
                        link = db.execute(
                            """SELECT * FROM conclusion_links
                               WHERE tenant_id=? AND lifecycle_event_id=?
                               ORDER BY link_seq DESC LIMIT 1""",
                            (TENANT_ID, head["id"])).fetchone()
                        if link is not None and link["link_status"] == "CORRECTION_PENDING":
                            append_link(db, actor, head,
                                        link["conclusion_event_id"],
                                        "LINKED" if head["terms_version_id"] else "UNMATCHED",
                                        "correction rejected; old fact re-confirmed")
            audit105(db, actor, "g105.lifecycle_events.confirm",
                     "lifecycle_events", event_id,
                     ref=values["decision"])
            return event_view(get(db, "lifecycle_events", event_id), db)

        return write(operation)

    @router.post("/lifecycle-events/{event_id}/evidence-links", status_code=201)
    def add_evidence_link(event_id: int, payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("evidence_kind", "evidence_ref",
                                   "evidence_file_id"),
                         required=("evidence_kind",))
        if values["evidence_kind"] not in (
                "EXTERNAL_RECEIPT", "MANUAL_RECORD", "FILE"):
            invalid("evidence_kind が正しくありません")

        def operation(db):
            event = get(db, "lifecycle_events", event_id)
            if values.get("evidence_file_id") is not None:
                ref_or_reject(db, actor, "stored_files",
                              values["evidence_file_id"], "evidence_file_id",
                              "g105.lifecycle_events.evidence_link")
            row_id = insert_append(db, actor, "event_evidence_links", dict(
                event_id=event_id, evidence_kind=values["evidence_kind"],
                evidence_ref=values.get("evidence_ref"),
                evidence_file_id=values.get("evidence_file_id"),
                linked_by=actor.user_id, linked_actor_type="USER",
            ))
            audit105(db, actor, "g105.lifecycle_events.evidence_link",
                     "event_evidence_links", row_id,
                     ref=f"lifecycle_event:{event_id}")
            return dict(get(db, "event_evidence_links", row_id),
                        created_at=str(get(db, "event_evidence_links", row_id)["created_at"]))

        return write(operation)

    @router.post("/lifecycle-events/{event_id}/resolve-duplicate")
    def resolve_duplicate(event_id: int, payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("resolution", "reason"),
                         required=("resolution",))
        if values["resolution"] not in ("SAME_FACT", "DISTINCT_FACT"):
            invalid("resolution が正しくありません")

        def operation(db):
            event = get(db, "lifecycle_events", event_id, lock=True)
            if not event["duplicate_of_event_id"]:
                invalid("重複候補ではありません")
            original_id = event["duplicate_of_event_id"]
            if values["resolution"] == "SAME_FACT":
                insert_append(db, actor, "event_evidence_links", dict(
                    event_id=original_id, evidence_kind="EXTERNAL_RECEIPT",
                    evidence_ref=f"lifecycle_event:{event_id}",
                    evidence_file_id=None, linked_by=actor.user_id,
                    linked_actor_type="USER",
                ))
                insert_append(db, actor, "confirmation_history", dict(
                    event_id=event_id,
                    from_status=event["confirmation_status"],
                    to_status="REJECTED", actor_id=actor.user_id,
                    actor_type="USER", evidence_ref=None,
                    reason=f"DUPLICATE_OF:{original_id} "
                           f"{values.get('reason') or ''}".strip(),
                ))
                db.execute(
                    """UPDATE lifecycle_events SET confirmation_status='REJECTED'
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, event_id))
            else:
                db.execute(
                    """UPDATE lifecycle_events SET duplicate_of_event_id=NULL
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, event_id))
            rec = db.execute(
                """SELECT * FROM reconciliation_records
                   WHERE tenant_id=? AND recon_key=?""",
                (TENANT_ID, f"DUPLICATE_CANDIDATE:{event_id}")).fetchone()
            if rec is not None and rec["status"] == "OPEN":
                db.execute(
                    """UPDATE reconciliation_records
                       SET status='RESOLVED', resolved_at=UTC_TIMESTAMP(6),
                           resolution=?
                       WHERE tenant_id=? AND id=?""",
                    (values["resolution"], TENANT_ID, rec["id"]))
            audit105(db, actor, "g105.lifecycle_events.resolve_duplicate",
                     "lifecycle_events", event_id, ref=values["resolution"])
            return event_view(get(db, "lifecycle_events", event_id), db)

        return write(operation)

    @router.post("/conclusion-links/bind")
    def bind_conclusion_link(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("lifecycle_event_id", "conclusion_event_id"),
                         required=("lifecycle_event_id", "conclusion_event_id"))

        def operation(db):
            event = ref_or_reject(db, actor, "lifecycle_events",
                                  values["lifecycle_event_id"],
                                  "lifecycle_event_id", "g105.conclusion_links.bind")
            ce = ref_or_reject(db, actor, "conclusion_events",
                               values["conclusion_event_id"],
                               "conclusion_event_id", "g105.conclusion_links.bind")
            root_id = event["root_event_id"]
            existing = db.execute(
                """SELECT * FROM conclusion_current_mappings
                   WHERE tenant_id=? AND lifecycle_root_id=? FOR UPDATE""",
                (TENANT_ID, root_id)).fetchone()
            conflict_detail = None
            if existing is not None:
                if int(existing["conclusion_event_id"]) == int(ce["id"]):
                    return {"status": "LINKED", "mapping_id": existing["id"]}
                conflict_detail = "root already bound to another conclusion_event"
            else:
                other = db.execute(
                    """SELECT * FROM conclusion_current_mappings
                       WHERE tenant_id=? AND conclusion_event_id=? FOR UPDATE""",
                    (TENANT_ID, ce["id"])).fetchone()
                if other is not None:
                    conflict_detail = "conclusion_event already bound to another root"
            if conflict_detail is not None:
                # CONFLICT queue entries must survive the rejection:
                # write them on an independent connection, then refuse.
                with connect() as db2:
                    db2.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                    append_link(db2, actor, event, ce["id"], "CONFLICT",
                                conflict_detail)
                    record_reconciliation(
                        db2, actor, f"MAPPING_CONFLICT:{root_id}",
                        f"lifecycle_root:{root_id}", "MAPPING_CONFLICT",
                        "bind conflict; queued as CONFLICT")
                conflict("現在の映射が別の規範事件に绑定されています（CONFLICT）")
            link = append_link(db, actor, event, ce["id"], "LINKED")
            row_id = insert(db, actor, "conclusion_current_mappings", dict(
                lifecycle_root_id=root_id,
                source_lifecycle_event_id=event["id"],
                conclusion_event_id=ce["id"], current_link_id=link["link_id"],
            ))
            audit105(db, actor, "g105.conclusion_links.bind",
                     "conclusion_current_mappings", row_id,
                     ref=f"root:{root_id}")
            return {"status": "LINKED", "mapping_id": row_id}

        return write(operation)

    # -- block registry endpoints ------------------------------------------
    @router.get("/block-registry/{target_type}/{target_id}",
                dependencies=[Depends(g105_read)])
    def get_block(target_type: str, target_id: int):
        if target_type not in BLOCK_TARGET_TYPES:
            invalid("target_type が正しくありません")
        with connect() as db:
            row = db.execute(
                """SELECT * FROM block_registry
                   WHERE tenant_id=? AND target_type=? AND target_id=?""",
                (TENANT_ID, target_type, target_id)).fetchone()
            if row is None:
                raise HTTPException(404, "対象データが見つかりません")
            return dict(row, set_at=str(row["set_at"]) if row["set_at"] else None,
                        released_at=str(row["released_at"]) if row["released_at"] else None,
                        created_at=str(row["created_at"]),
                        updated_at=str(row["updated_at"]))

    @router.post("/block-registry/set")
    def set_block(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("target_type", "target_id", "reason",
                                   "period_scope", "basis_ref"),
                         required=("target_type", "target_id", "reason"))
        if values["target_type"] not in BLOCK_TARGET_TYPES:
            invalid("target_type が正しくありません")

        def operation(db):
            guard = lock_block_guard(db, actor, values["target_type"],
                                     values["target_id"])
            db.execute(
                """UPDATE block_registry
                   SET is_blocked=1, block_reason=?, period_scope=?,
                       basis_ref=?, set_by=?, set_at=UTC_TIMESTAMP(6),
                       set_reason=?, released_by=NULL, released_at=NULL,
                       release_reason_code=NULL, release_reason=NULL,
                       updated_by=?, updated_at=UTC_TIMESTAMP(6),
                       version=version+1
                   WHERE tenant_id=? AND id=?""",
                (values["reason"], values.get("period_scope"),
                 values.get("basis_ref"), actor.user_id, values["reason"],
                 actor.user_id, TENANT_ID, guard["id"]))
            audit105(db, actor, "g105.block_registry.set", "block_registry",
                     guard["id"], ref=values["reason"])
            return {"id": guard["id"], "is_blocked": 1,
                    "block_reason": values["reason"]}

        return write(operation)

    @router.post("/block-registry/release")
    def release_block(payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("target_type", "target_id",
                                   "release_reason_code", "reason"),
                         required=("target_type", "target_id",
                                   "release_reason_code"))
        if values["target_type"] not in BLOCK_TARGET_TYPES:
            invalid("target_type が正しくありません")
        if values["target_type"] == "EVENT_ROOT" \
                and values["release_reason_code"] not in RELEASE_REASON_CODES:
            invalid("EVENT_ROOT の解除理由は (i) 新事実確定＋再突合完了 / "
                    "(ii) 更正拒否・撤回＋旧事実再確認 のいずれかが必須です")

        def operation(db):
            guard = lock_block_guard(db, actor, values["target_type"],
                                     values["target_id"])
            if not guard["is_blocked"]:
                invalid("阻断が設定されていません")
            db.execute(
                """UPDATE block_registry
                   SET is_blocked=0, released_by=?, released_at=UTC_TIMESTAMP(6),
                       release_reason_code=?, release_reason=?,
                       updated_by=?, updated_at=UTC_TIMESTAMP(6),
                       version=version+1
                   WHERE tenant_id=? AND id=?""",
                (actor.user_id, values["release_reason_code"],
                 values.get("reason"), actor.user_id, TENANT_ID, guard["id"]))
            audit105(db, actor, "g105.block_registry.release",
                     "block_registry", guard["id"],
                     ref=values["release_reason_code"])
            return {"id": guard["id"], "is_blocked": 0,
                    "release_reason_code": values["release_reason_code"]}

        return write(operation)

    @router.post("/block-registry/consume-check")
    def consume_check(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("target_type", "target_id"),
                         required=("target_type", "target_id"))
        if values["target_type"] not in BLOCK_TARGET_TYPES:
            invalid("target_type が正しくありません")

        def operation(db):
            assert_not_blocked(db, actor, values["target_type"],
                               values["target_id"])
            return {"blocked": False}

        return write(operation)

    # -- dependency object guards (section 4.2 / 15: SYSTEM creation) -----
    @router.post("/dependency-guards/ensure", status_code=201)
    def ensure_dependency_guard_endpoint(payload: dict,
                                         actor=Depends(service_only)):
        values = body_of(payload, ("target_type", "target_id"),
                         required=("target_type", "target_id"))
        if values["target_type"] not in DEPENDENCY_TARGET_TYPES:
            invalid("target_type が正しくありません")

        def operation(db):
            row = ensure_dependency_guard(db, actor, values["target_type"],
                                          values["target_id"])
            audit105(db, actor, "g105.dependency_guards.ensure",
                     "dependency_object_guards", row["id"],
                     ref=values["target_type"])
            return {"id": row["id"], "guard_id": row["guard_id"],
                    "target_type": row["target_type"],
                    "target_id": row["target_id"]}

        return write(operation)

    @router.get("/dependency-guards/{target_type}/{target_id}",
                dependencies=[Depends(g105_read)])
    def get_dependency_guard(target_type: str, target_id: int):
        with connect() as db:
            row = db.execute(
                """SELECT * FROM dependency_object_guards
                   WHERE tenant_id=? AND target_type=? AND target_id=?""",
                (TENANT_ID, target_type, target_id)).fetchone()
            if row is None:
                raise HTTPException(404, "対象データが見つかりません")
            return {"id": row["id"], "guard_id": row["guard_id"],
                    "target_type": row["target_type"],
                    "target_id": row["target_id"]}

    # -- fund accounts (PATCH-03-09; SYSTEM writes only) --------------------
    @router.get("/fund-accounts/{account_id}", dependencies=[Depends(g105_read)])
    def get_fund_account(account_id: int):
        with connect() as db:
            account = get(db, "fund_accounts", account_id)
            holds = db.execute(
                """SELECT * FROM fund_account_holds
                   WHERE tenant_id=? AND account_id=? ORDER BY id""",
                (TENANT_ID, account_id)).fetchall()
            active = sum(int(h["amount"]) for h in holds
                         if h["status"] == "ACTIVE")
            balance = int(account.get("balance_amount") or 0)
            return {
                "id": account["id"], "account_code": account["account_code"],
                "balance_amount": balance,
                "active_hold_amount": active,
                "available_amount": balance - active,
                "holds": [dict(h, created_at=str(h["created_at"]),
                               updated_at=str(h["updated_at"])) for h in holds],
            }

    @router.post("/fund-accounts/{account_id}/holds", status_code=201)
    def create_hold(account_id: int, payload: dict,
                    actor=Depends(service_only)):
        values = body_of(payload, ("fund_category", "amount", "hold_key",
                                   "basis_ref"),
                         required=("fund_category", "amount", "hold_key"))
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数が必要です")

        def operation(db):
            account, holds = lock_fund_account(db, account_id)
            existing = db.execute(
                """SELECT * FROM fund_account_holds
                   WHERE tenant_id=? AND hold_key=?""",
                (TENANT_ID, values["hold_key"])).fetchone()
            if existing is not None:
                return {"id": existing["id"], "status": existing["status"]}
            balance = int(account.get("balance_amount") or 0)
            if balance - active_hold_total(holds) < values["amount"]:
                invalid("可用資金残高を超える占用はできません")
            row_id = insert(db, actor, "fund_account_holds", dict(
                account_id=account_id, fund_category=values["fund_category"],
                amount=values["amount"], status="ACTIVE",
                hold_key=values["hold_key"], basis_ref=values.get("basis_ref"),
            ))
            audit105(db, actor, "g105.fund_account_holds.create",
                     "fund_account_holds", row_id,
                     ref=f"account:{account_id}")
            return {"id": row_id, "status": "ACTIVE"}

        return write(operation)

    @router.post("/fund-accounts/{account_id}/holds/{hold_id}/release")
    def release_hold(account_id: int, hold_id: int,
                     actor=Depends(service_only)):
        def operation(db):
            lock_fund_account(db, account_id)
            hold = get(db, "fund_account_holds", hold_id, lock=True)
            if int(hold["account_id"]) != int(account_id):
                invalid("hold が口座と一致しません")
            if hold["status"] != "ACTIVE":
                invalid("ACTIVE な占用のみ解除できます")
            update(db, actor, "fund_account_holds", hold,
                   {"status": "RELEASED"})
            audit105(db, actor, "g105.fund_account_holds.release",
                     "fund_account_holds", hold_id,
                     ref=f"account:{account_id}")
            return {"id": hold_id, "status": "RELEASED"}

        return write(operation)

    @router.post("/fund-accounts/{account_id}/adjust-balance")
    def adjust_balance(account_id: int, payload: dict,
                       actor=Depends(service_only)):
        values = body_of(payload, ("delta", "basis_ref"), required=("delta",))
        if not _is_int(values["delta"]) or values["delta"] == 0:
            invalid("delta は 0 でない整数が必要です")

        def operation(db):
            account, holds = lock_fund_account(db, account_id)
            new_balance = int(account.get("balance_amount") or 0) + values["delta"]
            if new_balance < active_hold_total(holds):
                invalid("残高が有効な占用の合計を下回る変更はできません")
            update(db, actor, "fund_accounts", account,
                   {"balance_amount": new_balance})
            audit105(db, actor, "g105.fund_accounts.adjust_balance",
                     "fund_accounts", account_id,
                     ref=values.get("basis_ref"))
            return {"id": account_id, "balance_amount": new_balance}

        return write(operation)

    # -- post-event tasks & reconciliation (spec 14.1 / 14.3) ---------------
    @router.get("/post-event-tasks", dependencies=[Depends(g105_read)])
    def list_tasks(source_event_id: int = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if source_event_id is not None:
            clauses.append("source_event_id=?")
            args.append(source_event_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM post_event_tasks
                    WHERE {' AND '.join(clauses)} ORDER BY id""", args).fetchall()
            return [dict(r, created_at=str(r["created_at"]),
                         updated_at=str(r["updated_at"]),
                         resolved_at=str(r["resolved_at"]) if r["resolved_at"] else None)
                    for r in rows]

    @router.post("/post-event-tasks/{task_id}/fail")
    def fail_task(task_id: int, payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("error",), required=("error",))

        def operation(db):
            task = get(db, "post_event_tasks", task_id, lock=True)
            update(db, actor, "post_event_tasks", task, dict(
                status="FAILED", last_error=values["error"],
                attempt_count=int(task["attempt_count"]) + 1))
            audit105(db, actor, "g105.post_event_tasks.fail",
                     "post_event_tasks", task_id)
            return {"id": task_id, "status": "FAILED"}

        return write(operation)

    @router.post("/post-event-tasks/{task_id}/complete")
    def complete_task(task_id: int, actor=Depends(manager)):
        def operation(db):
            task = get(db, "post_event_tasks", task_id, lock=True)
            db.execute(
                """UPDATE post_event_tasks
                   SET status='DONE', resolved_at=UTC_TIMESTAMP(6),
                       updated_by=?, updated_at=UTC_TIMESTAMP(6),
                       version=version+1
                   WHERE tenant_id=? AND id=?""",
                (actor.user_id, TENANT_ID, task_id))
            audit105(db, actor, "g105.post_event_tasks.complete",
                     "post_event_tasks", task_id)
            return {"id": task_id, "status": "DONE"}

        return write(operation)

    @router.get("/reconciliation-records", dependencies=[Depends(g105_read)])
    def list_reconciliation(status: str = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM reconciliation_records
                    WHERE {' AND '.join(clauses)} ORDER BY id""", args).fetchall()
            return [dict(r, created_at=str(r["created_at"]),
                         updated_at=str(r["updated_at"]),
                         first_detected_at=str(r["first_detected_at"]),
                         last_checked_at=str(r["last_checked_at"]) if r["last_checked_at"] else None,
                         resolved_at=str(r["resolved_at"]) if r["resolved_at"] else None)
                    for r in rows]

    @router.post("/reconciliation/scan")
    def reconciliation_scan(actor=Depends(manager)):
        def operation(db):
            regenerated = 0
            events = db.execute(
                "SELECT * FROM lifecycle_events WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,)).fetchall()
            for event in events:
                before = db.execute(
                    """SELECT COUNT(*) AS n FROM post_event_tasks
                       WHERE tenant_id=? AND source_event_id=?""",
                    (TENANT_ID, event["id"])).fetchone()["n"]
                if before == 0:
                    create_task(db, actor, event, default_task_kind(event))
                    regenerated += 1
            retried = 0
            failed = db.execute(
                """SELECT * FROM post_event_tasks
                   WHERE tenant_id=? AND status='FAILED'""",
                (TENANT_ID,)).fetchall()
            for task in failed:
                db.execute(
                    """UPDATE post_event_tasks
                       SET status='PENDING', updated_by=?,
                           updated_at=UTC_TIMESTAMP(6), version=version+1
                       WHERE tenant_id=? AND id=?""",
                    (actor.user_id, TENANT_ID, task["id"]))
                retried += 1
            # Reverse reconciliation (14.3): formal conclusion documents
            # whose normative root does not exist are recorded; no
            # fictitious agreement fact is ever created.
            orphans = db.execute(
                """SELECT di.* FROM document_instances di
                   WHERE di.tenant_id=? AND di.legal_class='STATUTORY_CONCLUSION'
                     AND di.status<>'DRAFT' AND di.intake_kind='NORMAL'
                     AND NOT EXISTS (
                       SELECT 1 FROM conclusion_events ce
                       WHERE ce.tenant_id=di.tenant_id
                         AND (di.source_event_id = CAST(ce.id AS CHAR)
                              OR di.source_event_id = ce.source_ref))
                """, (TENANT_ID,)).fetchall()
            orphan_records = 0
            for doc in orphans:
                before = db.execute(
                    """SELECT COUNT(*) AS n FROM reconciliation_records
                       WHERE tenant_id=? AND recon_key=?""",
                    (TENANT_ID, f"ORPHAN_DOCUMENT:{doc['id']}")).fetchone()["n"]
                record_reconciliation(
                    db, actor, f"ORPHAN_DOCUMENT:{doc['id']}",
                    f"document_instance:{doc['id']}", "ORPHAN_FORMAL_DOCUMENT",
                    "formal conclusion document without a normative "
                    "conclusion_event root (reverse reconciliation)")
                if before == 0:
                    orphan_records += 1
            audit105(db, actor, "g105.reconciliation.scan",
                     "reconciliation_records", None,
                     note=f"regenerated={regenerated} retried={retried} "
                          f"orphans={orphan_records}")
            return {"regenerated_tasks": regenerated,
                    "retried_tasks": retried,
                    "orphan_documents_recorded": orphan_records}

        return write(operation)


    # =====================================================================
    # G1-05 B2: management-contract lifecycle (spec sections 3 / 3.5 / 4 /
    # 5, PATCH-02-08 / 03-02 / 03-04 / 04-05 / 04-06 / 04-07).
    # =====================================================================
    hq = require_roles("hq_finance", "executive")
    SECOND_PERSON_TYPES = {"FEE_TERMS", "DESTINATION", "UNITS"}
    B2_CHANGE_TYPES = {"FEE_TERMS", "SCHEDULE_TERMS", "CONTACT_TERMS",
                       "DESTINATION", "UNITS", "TERM", "BRANCH", "OTHER"}
    # Dependency-set D elements that bar successor-obligation IDENTITY
    # establishment (PATCH-03-08 separation); every other active reason
    # bars payment execution only and is carried over atomically.
    IDENTITY_BLOCKING_REASONS = {"SUCCESSION_UNCONFIRMED"}
    EXECUTION_GATES = {"INSTRUCT", "EXECUTE", "RESUBMIT", "RESULT_PROCESS"}

    def _now():
        return datetime.now()

    def _check_refs(values, spec):
        """Section 18.4 direct-reference discipline: FILE_ID values
        must be stored_file:<id> references; RECORD_REF values must be
        non-empty record references. (The B1 register layer treats
        evidence refs as free-form; the B2 entities carry the typed
        columns, so the type is enforced here.)"""
        for field, kind in spec.items():
            value = values.get(field)
            if value is None:
                continue
            if kind == "FILE_ID":
                if not re.fullmatch(r"stored_file:\d+", str(value)):
                    invalid(f"{field} は stored_file:<id> 形式"
                            "（FILE_ID）が必要です")
            elif not isinstance(value, str) or not value.strip():
                invalid(f"{field}（RECORD_REF）が正しくありません")

    def _jload(value, default=None):
        if value is None:
            return default
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default

    def _pdt(value, field):
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            invalid(f"{field} の日時が正しくありません")

    def _pdate(value, field):
        if value is None:
            return None
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            invalid(f"{field} の日付が正しくありません")

    def lock_contract(db, contract_id):
        return get(db, "management_contracts", contract_id, lock=True)


    # -- G1-06 B6 module D (F-B5-4, spec 9.5): registration-revocation
    # eligibility on the g105 derivation surface. Mirror of the g103
    # assert_not_revoked103 / E-REVOKED-ENTITY form (B5 road 3b): an
    # entity whose registration was revoked (registration_revoked_at
    # IS NOT NULL) has lost ordinary business eligibility, so the
    # version resolution / phase derivation / succession attribution
    # paths below refuse it with 409 instead of silently deriving
    # from it (frozen spec 9.5, M-061).
    REVOKED_TABLES105 = ("buildings", "units", "parties",
                         "management_contracts", "leases")

    def entity_revoked105(db, table, entity_id):
        if table not in REVOKED_TABLES105 or entity_id is None:
            return False
        row = db.execute(
            f"""SELECT registration_revoked_at FROM {table}
                WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(entity_id))).fetchone()
        return row is not None and \
            row["registration_revoked_at"] is not None

    def assert_not_revoked105(db, table, entity_id):
        if entity_revoked105(db, table, entity_id):
            conflict(f"E-REVOKED-ENTITY: {table} {entity_id} "
                     "（登記撤銷済み対象は業務資格を喪失しています"
                     "・冻结规格 §9.5）")

    def resolve_version_on(db, contract_id, on_date):
        assert_not_revoked105(db, "management_contracts", contract_id)
        return db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               AND effective_from<=? AND (effective_to IS NULL OR effective_to>?)
               ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
            (TENANT_ID, contract_id, on_date, on_date)).fetchone()

    def latest_version(db, contract_id):
        assert_not_revoked105(db, "management_contracts", contract_id)
        return db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
            (TENANT_ID, contract_id)).fetchone()

    # -- READY dependency-set protocol (spec 4.2): guard rows are locked
    # first (guard id ascending), then parent contract rows (id
    # ascending); D is re-read under the locks before revalidation.
    def lock_dependency_set(db, actor, dependencies, contract_ids):
        guards = []
        for dep in sorted(dependencies or (),
                          key=lambda d: int(d.get("guard_id") or 0)):
            guard_id = dep.get("guard_id")
            if not _is_int(guard_id):
                invalid("dependencies.guard_id は整数で指定してください")
            row = db.execute(
                """SELECT * FROM dependency_object_guards
                   WHERE tenant_id=? AND guard_id=? FOR UPDATE""",
                (TENANT_ID, guard_id)).fetchone()
            if row is None:
                invalid(f"dependency guard {guard_id} が存在しません")
            guards.append((dep, row))
        contracts = {}
        for cid in sorted({int(c) for c in contract_ids}):
            contracts[cid] = lock_contract(db, cid)
        for dep, row in guards:
            expected = dep.get("expected_version")
            if expected is not None and int(row["version"]) != int(expected):
                conflict("依存集合 D の版が変化しています（再読で不一致）。"
                         "READY から再評価してください")
        return contracts

    def lock_dependency_write(db, actor, guard_id, contract_ids):
        """Dependency WRITE path (spec 4.2 (2)/(6)): the same serialisation
        point as the final commit -- guard row lock first, then every
        affected parent row in id order. A dependency change can never
        slip in between a commit's re-read and its submission."""
        row = db.execute(
            """SELECT * FROM dependency_object_guards
               WHERE tenant_id=? AND guard_id=? FOR UPDATE""",
            (TENANT_ID, guard_id)).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        for cid in sorted({int(c) for c in contract_ids}):
            lock_contract(db, cid)
        return row

    def explanation_instance(db, root_key, contract_id, doc_type=None):
        row = db.execute(
            """SELECT * FROM document_instances WHERE tenant_id=?
               AND business_root_key=? ORDER BY revision_no DESC LIMIT 1""",
            (TENANT_ID, root_key)).fetchone()
        if row is None:
            invalid(f"説明 instance（{root_key}）が存在しません")
        if int(row["management_contract_id"]) != int(contract_id):
            invalid("説明 instance が対象契约と一致しません")
        if doc_type is not None and row["document_type"] != doc_type:
            invalid(f"説明 instance の種別は {doc_type} でなければなりません")
        if row["status"] != "ISSUED":
            invalid("説明 instance が ISSUED ではありません（READY 不成立）")
        return row

    def explanation_completed_at(db, inst):
        rec = db.execute(
            """SELECT * FROM explanation_records WHERE tenant_id=?
               AND instance_id=? AND outcome='COMPLETED'
               ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, inst["id"])).fetchone()
        if rec is not None and rec["ended_at"] is not None:
            return rec["ended_at"]
        return inst["issued_at"]

    def ready_recheck(db, *, root_key, contract_id, doc_type,
                      final_content_hash, agreement_at):
        """READY revalidation inside the parent lock (spec 3.3/4.2/5.3):
        the ISSUED explanation instance for THIS business root must
        exist, its proposed content hash must still equal the agreed
        hash (a later change of the proposed terms voids the earlier
        READY, LC-02/LC-26), and the R2-03 hard timing check decides
        between the atomic commit and the controlled historical intake.
        Returns ('READY', inst) or ('HISTORICAL', inst)."""
        inst = explanation_instance(db, root_key, contract_id, doc_type)
        snap = _jload(inst["content_snapshot"], {}) or {}
        proposed = snap.get("proposed_terms_hash")
        if proposed is not None and proposed != final_content_hash:
            conflict("擬签条項の hash が READY 取得後に変化しています。"
                     "ロック内再校験で不一致を検出したため提交を拒否します")
        completed = explanation_completed_at(db, inst)
        if completed is None:
            invalid("説明完了時刻が証明できません（READY 不成立）")
        if isinstance(completed, date) and not isinstance(completed, datetime):
            completed = datetime(completed.year, completed.month, completed.day)
        if agreement_at is None or completed >= agreement_at:
            return "HISTORICAL", inst
        return "READY", inst

    def create_agreement_event(db, actor, *, contract, event_kind,
                               agreement_at, agreeing_parties,
                               agreement_evidence_ref, final_content_hash,
                               payload, terms_version_id, source="SYSTEM",
                               equivalence_evidence=None,
                               confirmation_status="NOT_REQUIRED"):
        """Internal agreement-fact creation used by the B2 atomic commits
        (same discipline as the register endpoint's tail: guard row,
        post-event task and materialisation in the caller's
        transaction)."""
        row_id = insert(db, actor, "lifecycle_events", dict(
            subject_type="MANAGEMENT_CONTRACT", subject_id=contract["id"],
            event_kind=event_kind, fact_at=agreement_at, fact_date=None,
            fact_precision="DATETIME", source=source,
            source_ref=None, request_key=f"B2-{uuid.uuid4().hex}",
            external_fact_key=None, agreement_at=agreement_at,
            agreement_date=None, agreement_precision="DATETIME",
            agreeing_parties=json.dumps(agreeing_parties, ensure_ascii=False),
            agreement_evidence_ref=agreement_evidence_ref,
            final_content_hash=final_content_hash,
            terms_version_id=terms_version_id,
            equivalence_evidence=(json.dumps(equivalence_evidence, ensure_ascii=False)
                                  if equivalence_evidence else None),
            payload=json.dumps(payload, ensure_ascii=False),
            evidence_file_id=None, supersedes_event_id=None,
            root_event_id=0, confirmation_status=confirmation_status,
            recorded_by=actor.user_id,
            recorded_actor_type=("USER" if actor.user_id else "SYSTEM"),
            initiated_by=actor.user_id if source == "SYSTEM" else None,
            duplicate_of_event_id=None,
        ))
        db.execute(
            "UPDATE lifecycle_events SET root_event_id=? WHERE tenant_id=? AND id=?",
            (row_id, TENANT_ID, row_id))
        event = get(db, "lifecycle_events", row_id)
        ensure_block_guard(db, actor, "EVENT_ROOT", row_id)
        create_task(db, actor, event, default_task_kind(event))
        if confirmation_status in ("CONFIRMED", "NOT_REQUIRED") \
                and event_kind in CONCLUSION_KIND_MAP:
            materialize(db, actor, event)
        elif confirmation_status == "PENDING_CONFIRMATION":
            append_link(db, actor, event, None, "PENDING_LINK")
        return event

    def route_to_historical(db, actor, *, contract, event_kind, agreement_at,
                            agreeing_parties, agreement_evidence_ref,
                            final_content_hash, payload, terms_version_id=None):
        event = create_agreement_event(
            db, actor, contract=contract, event_kind=event_kind,
            agreement_at=agreement_at, agreeing_parties=agreeing_parties,
            agreement_evidence_ref=agreement_evidence_ref,
            final_content_hash=final_content_hash, payload=payload,
            terms_version_id=terms_version_id, source="MANUAL",
            confirmation_status="PENDING_CONFIRMATION")
        audit105(db, actor, "g105.b2.historical_intake", "lifecycle_events",
                 event["id"], ref="R2-03 agreement precedes explanation")
        return {"routed": "PENDING_CONFIRMATION", "event_id": event["id"],
                "confirmation_status": "PENDING_CONFIRMATION"}

    def version_blocked(db, version_id):
        row = db.execute(
            """SELECT * FROM block_registry WHERE tenant_id=?
               AND target_type='VERSION' AND target_id=? AND is_blocked=1""",
            (TENANT_ID, version_id)).fetchone()
        return row

    def assert_version_consumable(db, version_id):
        guard = lock_block_guard(db, SERVICE_ACTOR, "VERSION", version_id)
        if guard["is_blocked"]:
            conflict(f"VERSION_UNDER_REVIEW の版本は消費できません"
                     f"（version {version_id}）")
        return guard

    # -- derived phase (spec 3.1: main phase + independent tags) ---------
    @router.get("/contracts/{contract_id}/phase",
                dependencies=[Depends(g105_read)])
    def contract_phase(contract_id: int, on: str = None):
        on_date = _pdate(on, "on") if on else date.today()
        with connect() as db:
            contract = get(db, "management_contracts", contract_id)
            status = contract["status"]
            version = resolve_version_on(db, contract_id, on_date) \
                or latest_version(db, contract_id)
            snap = _jload(version["terms_snapshot"], {}) if version else {}
            start = _pdate(snap.get("start_date"), "start") if snap else None
            end = _pdate(snap.get("end_date"), "end") if snap else None
            if status == "DRAFT":
                phase = "PREPARATION"
                issued = db.execute(
                    """SELECT COUNT(*) AS n FROM document_instances
                       WHERE tenant_id=? AND management_contract_id=?
                         AND status='ISSUED'""",
                    (TENANT_ID, contract_id)).fetchone()["n"]
                if issued:
                    phase = "READY"
            elif status == "ENDED":
                phase = "CLOSED"
            elif end is not None and on_date > end:
                phase = "POST_TERM"
            elif start is not None and on_date < start:
                phase = "READY"
            else:
                phase = "IN_TERM"
            tags = []
            if status == "ACTIVE" and end is not None:
                if 0 <= (end - on_date).days <= 92 or on_date > end:
                    tags.append("RENEWAL_WINDOW")
            notice = db.execute(
                """SELECT COUNT(*) AS n FROM lifecycle_events
                   WHERE tenant_id=? AND subject_type='MANAGEMENT_CONTRACT'
                     AND subject_id=? AND event_kind='TERMINATION_NOTICE'
                     AND confirmation_status<>'REJECTED'""",
                (TENANT_ID, contract_id)).fetchone()["n"]
            if notice:
                tags.append("NOTICE_ACTIVE")
            succ = db.execute(
                """SELECT COUNT(*) AS n FROM succession_mappings
                   WHERE tenant_id=? AND contract_id=?
                     AND status='PENDING_SUCCESSOR'""",
                (TENANT_ID, contract_id)).fetchone()["n"]
            if succ:
                tags.append("SUCCESSION_PENDING")
            if phase == "POST_TERM":
                tags.append("HOLDOVER_REVIEW")
            return {"contract_id": contract_id, "phase": phase, "tags": tags,
                    "term_start": str(start) if start else None,
                    "term_end": str(end) if end else None}

    # -- dependency write path (spec 4.2 protocol, shared point) ---------
    @router.post("/dependency-guards/{guard_id}/touch")
    def touch_dependency_guard(guard_id: int, payload: dict,
                               actor=Depends(manager)):
        values = body_of(payload, ("contract_ids",), required=("contract_ids",))
        if not isinstance(values["contract_ids"], list) or \
                not values["contract_ids"]:
            invalid("contract_ids は 1 件以上の配列が必要です")

        def operation(db):
            row = lock_dependency_write(db, actor, guard_id,
                                        values["contract_ids"])
            bumped = db.execute(
                """UPDATE dependency_object_guards
                   SET version=version+1, updated_by=?,
                       updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=? AND version=?""",
                (actor.user_id, TENANT_ID, row["id"], row["version"]))
            if bumped.rowcount != 1:
                conflict("他の操作で更新されました")
            fresh = get(db, "dependency_object_guards", row["id"])
            audit105(db, actor, "g105.dependency_guards.touch",
                     "dependency_object_guards", row["id"],
                     ref=f"version:{fresh['version']}")
            return {"guard_id": guard_id, "version": fresh["version"]}

        return write(operation)

    # -- spec 3.3 atomic conclusion commit --------------------------------
    @router.post("/contracts/{contract_id}/conclusion/commit")
    def commit_conclusion(contract_id: int, payload: dict,
                          actor=Depends(executive)):
        values = body_of(payload, (
            "agreement_at", "agreeing_parties", "agreement_evidence_ref",
            "final_content_hash", "terms_snapshot", "explanation_root_key",
            "dependencies",
        ), required=("agreement_at", "agreeing_parties",
                     "agreement_evidence_ref", "final_content_hash",
                     "terms_snapshot"))
        agreement_at, _agreement_date, _precision = (
            validate_agreement_precision(values["agreement_at"], None,
                                         "DATETIME"))
        if not isinstance(values["terms_snapshot"], dict):
            invalid("terms_snapshot は object が必要です")
        root_key = values.get("explanation_root_key") or f"CONCL:{contract_id}"

        def operation(db):
            lock_dependency_set(db, actor, values.get("dependencies"),
                                [contract_id])
            contract = lock_contract(db, contract_id)
            if contract["status"] != "DRAFT":
                conflict("締結原子提交は DRAFT 契约にのみ適用できます")
            state, inst = ready_recheck(
                db, root_key=root_key, contract_id=contract_id,
                doc_type="EXPLANATION_INITIAL",
                final_content_hash=values["final_content_hash"],
                agreement_at=agreement_at)
            if state == "HISTORICAL":
                # R2-03: the real agreement precedes the explanation --
                # nothing is generated; the fact is taken in as history.
                return route_to_historical(
                    db, actor, contract=contract,
                    event_kind="CONCLUSION_INITIAL",
                    agreement_at=agreement_at,
                    agreeing_parties=values["agreeing_parties"],
                    agreement_evidence_ref=values["agreement_evidence_ref"],
                    final_content_hash=values["final_content_hash"],
                    payload={"conclusion_commit": True})
            from backend.rental import g102_ensure_terms_v1
            db.execute(
                "UPDATE management_contracts SET status='ACTIVE' "
                "WHERE tenant_id=? AND id=?", (TENANT_ID, contract_id))
            contract = lock_contract(db, contract_id)
            v1_id = g102_ensure_terms_v1(db, "management", contract,
                                         actor_id=actor.user_id)
            if v1_id is None:
                invalid("V1 条項版本を生成できませんでした")
            event = create_agreement_event(
                db, actor, contract=contract, event_kind="CONCLUSION_INITIAL",
                agreement_at=agreement_at,
                agreeing_parties=values["agreeing_parties"],
                agreement_evidence_ref=values["agreement_evidence_ref"],
                final_content_hash=values["final_content_hash"],
                payload={"terms_version_id": v1_id,
                         "conclusion_commit": True},
                terms_version_id=v1_id, source="USER_INPUT")
            record_reconciliation(
                db, actor, f"conclusion:{event['id']}:immediate",
                f"lifecycle_events:{event['id']}",
                "POST_COMMIT_RECONCILIATION",
                "B2:3.3 immediate post-commit reconciliation: MATCHED")
            audit105(db, actor, "g105.b2.conclusion_commit",
                     "management_contracts", contract_id,
                     ref=f"event:{event['id']}")
            return {"event_id": event["id"], "terms_version_id": v1_id,
                    "contract_status": "ACTIVE", "routed": "COMMITTED"}

        return write(operation)

    # -- PENDING_CONFIRMATION controlled intake (spec 3.3 / 5.3) ---------
    @router.post("/lifecycle-events/{event_id}/controlled-intake/confirm")
    def confirm_controlled_intake(event_id: int, payload: dict,
                                  actor=Depends(executive)):
        values = body_of(payload, ("terms_snapshot", "reason"),
                         required=("reason",))
        _check_str(values["reason"], "reason", 4000)

        def operation(db):
            event = get(db, "lifecycle_events", event_id, lock=True)
            if event["event_kind"] not in ("CONCLUSION_INITIAL",
                                           "CONCLUSION_RENEWAL",
                                           "CONCLUSION_CHANGE"):
                invalid("受控承接の対象事件種別ではありません")
            if event["confirmation_status"] != "PENDING_CONFIRMATION":
                conflict("PENDING_CONFIRMATION の事件のみ承接できます")
            if event["subject_type"] != "MANAGEMENT_CONTRACT":
                invalid("管理契约の事件のみ受控承接できます")
            if int(event["recorded_by"] or 0) == int(actor.user_id):
                invalid("受控承接の確認者は登记者と別人でなければ"
                        "なりません（confirmed_by ≠ recorded_by）")
            contract = lock_contract(db, event["subject_id"])
            insert_append(db, actor, "confirmation_history", dict(
                event_id=event_id, from_status="PENDING_CONFIRMATION",
                to_status="CONFIRMED", actor_id=actor.user_id,
                actor_type="USER", evidence_ref=None,
                reason=values["reason"]))
            db.execute(
                """UPDATE lifecycle_events
                   SET confirmation_status='CONFIRMED', confirmed_by=?,
                       confirmed_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (actor.user_id, TENANT_ID, event_id))
            fresh = get(db, "lifecycle_events", event_id)
            terms_version_id = event["terms_version_id"]
            if event["event_kind"] == "CONCLUSION_INITIAL":
                from backend.rental import g102_ensure_terms_v1
                db.execute(
                    "UPDATE management_contracts SET status='ACTIVE' "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, contract["id"]))
                contract = lock_contract(db, contract["id"])
                terms_version_id = g102_ensure_terms_v1(
                    db, "management", contract, actor_id=actor.user_id)
                if terms_version_id is None:
                    invalid("V1 条項版本を生成できませんでした")
                db.execute(
                    """UPDATE lifecycle_events SET terms_version_id=?
                       WHERE tenant_id=? AND id=?""",
                    (terms_version_id, TENANT_ID, event_id))
                fresh = get(db, "lifecycle_events", event_id)
            materialize(db, actor, fresh)
            audit105(db, actor, "g105.b2.controlled_intake_confirm",
                     "lifecycle_events", event_id,
                     ref=f"terms_version:{terms_version_id}")
            fresh_contract = get(db, "management_contracts",
                                 contract["id"])
            return {"event_id": event_id, "confirmation_status": "CONFIRMED",
                    "terms_version_id": terms_version_id,
                    "contract_status": fresh_contract["status"]}

        return write(operation)

    # -- VERSION_UNDER_REVIEW two-layer isolation (spec 3.4) --------------
    @router.post("/versions/{version_id}/review-isolation",
                 status_code=201)
    def open_review_isolation(version_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, ("reason",), required=("reason",))
        _check_str(values["reason"], "reason", 4000)

        def operation(db):
            version = get(db, "contract_terms_versions", version_id)
            guard = lock_block_guard(db, actor, "VERSION", version_id)
            if guard["is_blocked"]:
                conflict("当該版本は既に VERSION_UNDER_REVIEW です")
            update(db, actor, "block_registry", guard, dict(
                is_blocked=1, block_reason="VERSION_UNDER_REVIEW",
                basis_ref=f"spec:3.4 review isolation: {values['reason']}",
                set_by=actor.user_id, set_at=_now(), released_by=None,
                released_at=None, release_reason=None))
            record_reconciliation(
                db, actor, f"version-review:{version_id}:open",
                f"contract_terms_versions:{version_id}",
                "VERSION_UNDER_REVIEW",
                "B2:3.4 layer-2: dependent money effects suspended; "
                "consumption blocked at 02/03 entries (layer-1)")
            audit105(db, actor, "g105.b2.review_isolation_open",
                     "contract_terms_versions", version_id)
            return {"version_id": version_id, "is_blocked": True,
                    "contract_id": version["contract_id"]}

        return write(operation)

    @router.post("/versions/{version_id}/review-isolation/release")
    def release_review_isolation(version_id: int, payload: dict,
                                 actor=Depends(executive)):
        values = body_of(payload, ("reason", "equivalence_evidence_ref"),
                         required=("reason", "equivalence_evidence_ref"))
        _check_str(values["reason"], "reason", 4000)

        def operation(db):
            get(db, "contract_terms_versions", version_id)
            guard = lock_block_guard(db, actor, "VERSION", version_id)
            if not guard["is_blocked"]:
                conflict("VERSION_UNDER_REVIEW ではありません")
            fresh = get(db, "block_registry", guard["id"])
            update(db, actor, "block_registry", fresh, dict(
                is_blocked=0, released_by=actor.user_id, released_at=_now(),
                release_reason=(
                    f"{values['reason']} | equivalence_evidence:"
                    f"{values['equivalence_evidence_ref']}")))
            record_reconciliation(
                db, actor, f"version-review:{version_id}:release",
                f"contract_terms_versions:{version_id}",
                "VERSION_REVIEW_RELEASE",
                "B2:3.4 released only by equivalence confirmation")
            audit105(db, actor, "g105.b2.review_isolation_release",
                     "contract_terms_versions", version_id)
            return {"version_id": version_id, "is_blocked": False}

        return write(operation)

    # -- spec 3.6 ENDED transition ----------------------------------------
    @router.post("/lifecycle-events/{event_id}/ended-transition")
    def ended_transition(event_id: int, payload: dict,
                         actor=Depends(executive)):
        body_of(payload, ())

        def operation(db):
            event = get(db, "lifecycle_events", event_id, lock=True)
            if event["event_kind"] != "TERMINATION_EFFECTIVE":
                invalid("ENDED 遷移は TERMINATION_EFFECTIVE 登記時点でのみ"
                        "行います")
            if event["subject_type"] != "MANAGEMENT_CONTRACT":
                invalid("管理契约の事件のみ対象です")
            contract = lock_contract(db, event["subject_id"])
            if contract["status"] != "ACTIVE":
                conflict("ACTIVE 契约のみ ENDED へ遷移できます")
            db.execute(
                "UPDATE management_contracts SET status='ENDED' "
                "WHERE tenant_id=? AND id=?",
                (TENANT_ID, contract["id"]))
            create_task(db, actor, event, "POST_TERMINATION_TASKS")
            audit105(db, actor, "g105.b2.ended_transition",
                     "management_contracts", contract["id"],
                     ref=f"event:{event_id}")
            return {"contract_id": contract["id"],
                    "contract_status": "ENDED",
                    "task_kind": "POST_TERMINATION_TASKS"}

        return write(operation)

    # -- spec 3.5 succession ----------------------------------------------
    @router.post("/succession-mappings", status_code=201)
    def register_succession(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "mapping_id", "contract_id", "predecessor_party_id",
            "successor_party_id", "effective_from", "effective_precision",
            "rights_scope", "basis_ref", "new_destination_id",
        ), required=("mapping_id", "contract_id", "predecessor_party_id",
                     "basis_ref"))
        if not _is_int(values["mapping_id"]):
            invalid("mapping_id は整数で指定してください")
        _check_refs(values, {"basis_ref": "RECORD_REF"})

        def operation(db):
            contract = get(db, "management_contracts",
                           values["contract_id"])
            get(db, "parties", values["predecessor_party_id"])
            if values.get("successor_party_id") is not None:
                get(db, "parties", values["successor_party_id"])
            if int(contract["owner_party_id"]) != \
                    int(values["predecessor_party_id"]):
                invalid("predecessor は契约の現 owner でなければなりません")
            row_id = insert(db, actor, "succession_mappings", dict(
                mapping_id=values["mapping_id"],
                contract_id=values["contract_id"],
                predecessor_party_id=values["predecessor_party_id"],
                successor_party_id=values.get("successor_party_id"),
                effective_from=_pdate(values.get("effective_from"),
                                      "effective_from"),
                effective_precision=values.get("effective_precision"),
                rights_scope=(json.dumps(values["rights_scope"],
                                         ensure_ascii=False)
                              if values.get("rights_scope") else None),
                basis_ref=values["basis_ref"],
                status=("REGISTERED" if values.get("successor_party_id")
                        else "PENDING_SUCCESSOR"),
                confirmed_by=None, confirmed_at=None,
                new_destination_id=values.get("new_destination_id"),
                created_actor_type="USER"))
            audit105(db, actor, "g105.succession_mappings.register",
                     "succession_mappings", row_id)
            return get(db, "succession_mappings", row_id)

        return write(operation)

    @router.post("/succession-mappings/{row_id}/confirm")
    def confirm_succession(row_id: int, payload: dict,
                           actor=Depends(executive)):
        values = body_of(payload, ("successor_party_id",
                                   "new_destination_id", "effective_from"),
                         required=())

        def operation(db):
            mapping = get(db, "succession_mappings", row_id, lock=True)
            if mapping["status"] == "CONFIRMED":
                conflict("承継映射は既に CONFIRMED です")
            if int(mapping["created_by"]) == int(actor.user_id):
                invalid("承継映射の確定は登记者以外が行わなければなりません"
                        "（§15）")
            successor = values.get("successor_party_id") or \
                mapping["successor_party_id"]
            if successor is None:
                invalid("successor_party_id が未確定です")
            get(db, "parties", successor)
            dest_id = values.get("new_destination_id") or \
                mapping["new_destination_id"]
            update(db, actor, "succession_mappings", mapping, dict(
                successor_party_id=successor,
                new_destination_id=dest_id,
                effective_from=(_pdate(values.get("effective_from"),
                                       "effective_from")
                                or mapping["effective_from"]),
                status="CONFIRMED", confirmed_by=actor.user_id,
                confirmed_at=_now()))
            fresh = get(db, "succession_mappings", row_id)
            audit105(db, actor, "g105.succession_mappings.confirm",
                     "succession_mappings", row_id)
            return fresh

        return write(operation)

    def succession_attribution(db, contract_id, on_date):
        assert_not_revoked105(db, "management_contracts", contract_id)
        mapping = db.execute(
            """SELECT * FROM succession_mappings WHERE tenant_id=?
               AND contract_id=? AND status='CONFIRMED'
               AND (effective_from IS NULL OR effective_from<=?)
               ORDER BY effective_from DESC, id DESC LIMIT 1""",
            (TENANT_ID, contract_id, on_date)).fetchone()
        if mapping is None:
            return None
        return mapping

    @router.get("/contracts/{contract_id}/payee-attribution",
                dependencies=[Depends(g105_read)])
    def payee_attribution(contract_id: int, on: str):
        on_date = _pdate(on, "on")
        with connect() as db:
            contract = get(db, "management_contracts", contract_id)
            mapping = succession_attribution(db, contract_id, on_date)
            if mapping is None:
                return {"contract_id": contract_id,
                        "payee_party_id": contract["owner_party_id"],
                        "source": "CONTRACT",
                        "b16_exception_eligible": False}
            return {"contract_id": contract_id,
                    "payee_party_id": mapping["successor_party_id"],
                    "source": "SUCCESSION_MAPPING",
                    "mapping_id": mapping["id"],
                    "rights_scope": _jload(mapping["rights_scope"]),
                    "b16_exception_eligible": True}

    @router.get("/contracts/{contract_id}/b16-exception-check",
                dependencies=[Depends(g105_read)])
    def b16_exception_check(contract_id: int, on: str,
                            destination_id: int):
        """PATCH-02-08 consumption: the B16 exception needs BOTH a
        CONFIRMED succession mapping AND a confirmed (ACTIVE) new
        destination of the successor."""
        on_date = _pdate(on, "on")
        with connect() as db:
            mapping = succession_attribution(db, contract_id, on_date)
            if mapping is None:
                return {"eligible": False,
                        "reason": "no CONFIRMED succession mapping"}
            dest = db.execute(
                """SELECT * FROM remittance_destinations WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, destination_id)).fetchone()
            if dest is None:
                raise HTTPException(404, "対象データが見つかりません")
            ok = (int(dest["payee_party_id"]) ==
                  int(mapping["successor_party_id"])
                  and dest["status"] == "ACTIVE")
            return {"eligible": bool(ok),
                    "mapping_id": mapping["id"],
                    "destination_status": dest["status"]}

    @router.get("/contracts/{contract_id}/document-attribution",
                dependencies=[Depends(g105_read)])
    def document_attribution(contract_id: int, on: str):
        """PATCH-04-07 consumption: new documents follow the mapping;
        already-issued documents are never rewritten; while the
        successor is unconfirmed, attribution-dependent issuance is
        held."""
        on_date = _pdate(on, "on")
        with connect() as db:
            contract = get(db, "management_contracts", contract_id)
            mapping = succession_attribution(db, contract_id, on_date)
            pending = db.execute(
                """SELECT COUNT(*) AS n FROM succession_mappings
                   WHERE tenant_id=? AND contract_id=?
                     AND status<>'CONFIRMED'""",
                (TENANT_ID, contract_id)).fetchone()["n"]
            if mapping is not None:
                return {"party_id": mapping["successor_party_id"],
                        "source": "SUCCESSION_MAPPING",
                        "issuance_held": False}
            if pending:
                return {"party_id": contract["owner_party_id"],
                        "source": "CONTRACT", "issuance_held": True,
                        "reason": "successor unconfirmed: attribution-"
                                  "dependent issuance held (PATCH-04-07)"}
            return {"party_id": contract["owner_party_id"],
                    "source": "CONTRACT", "issuance_held": False}

    # -- PATCH-03-02 execution blocks --------------------------------------
    def active_blocks(db, obligation_id):
        return db.execute(
            """SELECT * FROM execution_blocks WHERE tenant_id=?
               AND obligation_id=? AND status='ACTIVE' ORDER BY id""",
            (TENANT_ID, obligation_id)).fetchall()

    def set_execution_block(db, actor, obligation_id, reason, basis_ref,
                            set_by):
        existing = db.execute(
            """SELECT * FROM execution_blocks WHERE tenant_id=?
               AND obligation_id=? AND reason=? AND status='ACTIVE'""",
            (TENANT_ID, obligation_id, reason)).fetchone()
        if existing is not None:
            return existing
        row_id = insert(db, actor, "execution_blocks", dict(
            block_id=db.execute(
                "SELECT COALESCE(MAX(block_id),0)+1 AS n FROM "
                "execution_blocks WHERE tenant_id=?",
                (TENANT_ID,)).fetchone()["n"],
            obligation_id=obligation_id, reason=reason, status="ACTIVE",
            basis_ref=basis_ref, set_by=set_by, set_at=_now(),
            released_by=None, released_at=None, release_reason=None,
            successor_obligation_id=None,
            created_actor_type=("SYSTEM" if set_by is None else "USER")))
        return get(db, "execution_blocks", row_id)

    @router.post("/execution-blocks/succession-risk", status_code=201)
    def register_succession_risk(payload: dict, actor=Depends(manager)):
        """Two-layer hold at succession-risk registration (PATCH-03-02):
        (1) the successor destination is prevented from becoming ACTIVE
        (status stays PENDING_CONFIRMATION, audit-noted), and (2) every
        unfinished obligation of the contract gets an ACTIVE execution
        block. The gate itself is enforced at the real g103 entrances:
        backend.rental.g105_active_execution_blocks is consulted by
        the remittance batch draft, file generation, first file
        delivery, submit registration and resend paths, which refuse
        while a block is ACTIVE. Result registration is not blocked
        (an already-occurred bank result is recorded as a fact,
        PATCH-03-08); the import response only discloses active
        blocks. This module's endpoints are the read-only gate
        inquiry surface (execution-gate / block release)."""
        values = body_of(payload, ("contract_id", "mapping_id", "basis_ref"),
                         required=("contract_id", "basis_ref"))
        _check_refs(values, {"basis_ref": "RECORD_REF"})

        def operation(db):
            contract = get(db, "management_contracts", values["contract_id"])
            dest_ids = set()
            if values.get("mapping_id") is not None:
                mapping = get(db, "succession_mappings",
                              values["mapping_id"])
                if mapping["new_destination_id"]:
                    dest_ids.add(int(mapping["new_destination_id"]))
            for obl in db.execute(
                    """SELECT * FROM remittance_obligations
                       WHERE tenant_id=? AND settlement_id IN
                         (SELECT id FROM owner_settlements
                          WHERE tenant_id=? AND management_contract_id=?)
                         AND status NOT IN ('CONFIRMED','CANCELLED',
                                            'SUCCESSION_REPLACED')""",
                    (TENANT_ID, TENANT_ID, contract["id"])).fetchall():
                set_execution_block(db, actor, obl["id"], "SUCCESSION_RISK",
                                    values["basis_ref"], actor.user_id)
                if obl["payee_destination_id"]:
                    dest_ids.add(int(obl["payee_destination_id"]))
            held = []
            for dest_id in sorted(dest_ids):
                dest = db.execute(
                    """SELECT * FROM remittance_destinations
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, dest_id)).fetchone()
                if dest is not None and dest["status"] == "PENDING_CONFIRMATION":
                    held.append(dest_id)
            audit105(db, actor, "g105.execution_blocks.succession_risk",
                     "management_contracts", contract["id"],
                     ref=f"destinations_held:{sorted(held)}")
            blocked = db.execute(
                """SELECT COUNT(*) AS n FROM execution_blocks eb
                   WHERE eb.tenant_id=? AND eb.status='ACTIVE'
                     AND eb.reason='SUCCESSION_RISK' AND eb.obligation_id IN
                       (SELECT id FROM remittance_obligations
                        WHERE tenant_id=? AND settlement_id IN
                          (SELECT id FROM owner_settlements
                           WHERE tenant_id=? AND management_contract_id=?))""",
                (TENANT_ID, TENANT_ID, TENANT_ID,
                 contract["id"])).fetchone()["n"]
            return {"contract_id": contract["id"],
                    "blocked_obligations": blocked,
                    "destinations_held": held}

        return write(operation)

    @router.post("/execution-blocks/{block_id}/release")
    def release_execution_block(block_id: int, payload: dict,
                                actor=Depends(executive)):
        values = body_of(payload, ("reason",), required=("reason",))
        _check_str(values["reason"], "reason", 4000)

        def operation(db):
            block = get(db, "execution_blocks", block_id, lock=True)
            if block["status"] != "ACTIVE":
                conflict("ACTIVE な執行阻断のみ解除できます")
            update(db, actor, "execution_blocks", block, dict(
                status="RELEASED", released_by=actor.user_id,
                released_at=_now(), release_reason=values["reason"]))
            audit105(db, actor, "g105.execution_blocks.release",
                     "execution_blocks", block_id)
            return get(db, "execution_blocks", block_id)

        return write(operation)

    @router.get("/obligations/{obligation_id}/execution-gate",
                dependencies=[Depends(g105_read)])
    def execution_gate(obligation_id: int, gate: str):
        if gate not in EXECUTION_GATES:
            invalid("gate は INSTRUCT/EXECUTE/RESUBMIT/RESULT_PROCESS の"
                    "いずれかです")
        with connect() as db:
            get(db, "remittance_obligations", obligation_id)
            blocks = active_blocks(db, obligation_id)
            return {"obligation_id": obligation_id, "gate": gate,
                    "allowed": not blocks,
                    "active_blocks": [
                        {"block_id": b["id"], "reason": b["reason"]}
                        for b in blocks]}

    # -- PATCH-03-02 successor obligations ---------------------------------
    @router.post("/obligations/{obligation_id}/successor", status_code=201)
    def create_successor_obligation(obligation_id: int, payload: dict,
                                    actor=Depends(executive)):
        """Atomic with the predecessor's SUCCESSION_REPLACED close:
        identity establishment (executive, separate from payment
        execution qualification) -- INSTRUCTED/UNKNOWN predecessors need
        a determined result first; FAILED / partially paid predecessors
        pass only the remaining amount; fund holds carry over; every
        non-identity-blocking ACTIVE block is carried to the successor
        atomically; the predecessor link is UNIQUE (one successor)."""
        values = body_of(payload, (
            "idempotency_key", "result_determination", "paid_amount",
            "new_destination_id", "fund_account_id",
        ), required=("idempotency_key",))

        def operation(db):
            obl = get(db, "remittance_obligations", obligation_id,
                      lock=True)
            status = obl["status"]
            if status == "SUCCESSION_REPLACED":
                conflict("当該義務は既に SUCCESSION_REPLACED で終結して"
                         "います（後継は 1 件のみ）")
            determination = values.get("result_determination") or {}
            paid = values.get("paid_amount")
            if status in ("INSTRUCTED", "UNKNOWN"):
                if determination.get("outcome") not in (
                        "CONFIRMED_PAID", "CONFIRMED_UNPAID", "FAILED"):
                    invalid("INSTRUCTED／UNKNOWN の後継は結果確定が先行"
                            "条件です（PATCH-03-02）")
                if determination["outcome"] == "CONFIRMED_PAID":
                    paid = obl["amount"]
                elif determination["outcome"] == "CONFIRMED_UNPAID":
                    paid = 0
            if paid is None:
                paid = 0
            if not _is_int(paid) or paid < 0 or paid > int(obl["amount"]):
                invalid("paid_amount が義務額の範囲外です")
            remaining = int(obl["amount"]) - int(paid)
            if remaining <= 0:
                invalid("承継可能な残額がありません")
            blocks = active_blocks(db, obligation_id)
            if any(b["reason"] in IDENTITY_BLOCKING_REASONS
                   for b in blocks):
                conflict("承継未確定の阻断が ACTIVE のため後継義務の身份"
                         "建立はできません（身份建立資格と付款執行資格の"
                         "分離）")
            dest_id = values.get("new_destination_id") or \
                obl["payee_destination_id"]
            fund_id = values.get("fund_account_id") or \
                obl["fund_account_id"]
            account, holds = (lock_fund_account(db, fund_id)
                              if fund_id else (None, []))
            # The successor obligation carries its own settlement
            # identity: a SUPPLEMENTARY settlement of the predecessor's
            # settlement (the plain UNIQUE(tenant, settlement_id) on
            # remittance_obligations -- which an FK depends on -- stays
            # intact), while the debt identity chain is the
            # predecessor_obligation_id link plus the audit trail.
            orig = get(db, "owner_settlements", obl["settlement_id"])
            # PATCH-03-08 identity separation (B3 completion): a
            # CORRECTION_PENDING hold on the contract guard bars
            # successor IDENTITY establishment when the corrected fact
            # determines the amount or the payee; other holds bar
            # payment execution only and are carried over below.
            _cguard = lock_block_guard(
                db, actor, "CONTRACT", orig["management_contract_id"])
            if _cguard["is_blocked"] and \
                    _cguard["block_reason"] == "CORRECTION_PENDING":
                conflict("金額・收款主体を定める事実が更正中のため後継"
                         "義務の身份建立はできません（PATCH-03-08 "
                         "資格分離）")
            db.execute(
                """INSERT INTO owner_settlements
                   (tenant_id, settlement_code, management_contract_id,
                    settlement_month, cutoff_date,
                    opening_available_balance, collected_income,
                    management_fee, approved_expenses, adjustment_amount,
                    payable_amount, closing_available_balance,
                    outstanding_expense_balance, calculation_snapshot,
                    status, settlement_kind, original_settlement_id,
                    supplementary_seq, created_by, updated_by)
                   SELECT tenant_id, ?, management_contract_id,
                    settlement_month, cutoff_date,
                    opening_available_balance, collected_income,
                    management_fee, approved_expenses, adjustment_amount,
                    ?, closing_available_balance,
                    outstanding_expense_balance, calculation_snapshot,
                    'FINALIZED', 'SUPPLEMENTARY', id,
                    (SELECT COALESCE(MAX(s2.supplementary_seq),0)+1
                     FROM owner_settlements s2
                     WHERE s2.original_settlement_id =
                           owner_settlements.id),
                    ?, ?
                   FROM owner_settlements WHERE tenant_id=? AND id=?""",
                (f"STL-SUCC-{uuid.uuid4().hex[:12]}", remaining,
                 actor.user_id, actor.user_id, TENANT_ID, orig["id"]))
            succ_settlement_id = db.execute(
                "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
            successor_id = insert(db, actor, "remittance_obligations", dict(
                settlement_id=succ_settlement_id,
                payee_destination_id=dest_id,
                destination_snapshot=obl["destination_snapshot"],
                amount=remaining, status="OPEN",
                fund_account_id=fund_id,
                idempotency_key=values["idempotency_key"],
                predecessor_obligation_id=obligation_id))
            update(db, actor, "remittance_obligations", obl, dict(
                status="SUCCESSION_REPLACED"))
            carried = []
            for block in blocks:
                if block["reason"] in IDENTITY_BLOCKING_REASONS:
                    continue
                update(db, actor, "execution_blocks", block, dict(
                    successor_obligation_id=successor_id))
                set_execution_block(db, actor, successor_id,
                                    block["reason"], block["basis_ref"],
                                    block["set_by"])
                carried.append(block["reason"])
            if account is not None:
                for hold in holds:
                    if hold["status"] == "ACTIVE" and \
                            int(hold["held_amount"]) > 0:
                        insert(db, actor, "fund_account_holds", dict(
                            fund_account_id=account["id"],
                            hold_reason="SUCCESSION_CARRYOVER",
                            source_type="remittance_obligations",
                            source_id=successor_id,
                            held_amount=hold["held_amount"],
                            released_amount=0, status="ACTIVE",
                            idempotency_key=(
                                f"succession-carry:{successor_id}:"
                                f"{hold['id']}")))
            audit105(db, actor, "g105.obligations.successor",
                     "remittance_obligations", successor_id,
                     ref=f"predecessor:{obligation_id} remaining:{remaining} "
                         f"carried_blocks:{carried}")
            return get(db, "remittance_obligations", successor_id)

        return write(operation)

    # -- spec 4 amendment flow ----------------------------------------------
    @router.post("/amendment-proposals", status_code=201)
    def register_proposal(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "proposal_id", "contract_id", "change_type", "after_snapshot",
            "reason", "planned_effective_date",
        ), required=("proposal_id", "contract_id", "change_type",
                     "after_snapshot", "reason", "planned_effective_date"))
        if not _is_int(values["proposal_id"]):
            invalid("proposal_id は整数で指定してください")
        if values["change_type"] not in B2_CHANGE_TYPES:
            invalid("change_type が値域外です")
        if not isinstance(values["after_snapshot"], dict):
            invalid("after_snapshot は object が必要です")

        def operation(db):
            contract = lock_contract(db, values["contract_id"])
            if contract["status"] != "ACTIVE":
                conflict("amendment 提案は ACTIVE 契约にのみ登記できます")
            current = latest_version(db, contract["id"])
            if current is None:
                invalid("現行条項版本が存在しません")
            before = _jload(current["terms_snapshot"], {})
            row_id = insert(db, actor, "amendment_proposals", dict(
                proposal_id=values["proposal_id"],
                contract_id=contract["id"],
                change_type=values["change_type"],
                before_snapshot=json.dumps(before, ensure_ascii=False),
                after_snapshot=json.dumps(values["after_snapshot"],
                                          ensure_ascii=False),
                reason=values["reason"],
                planned_effective_date=_pdate(
                    values["planned_effective_date"],
                    "planned_effective_date"),
                proposal_status="DRAFT", reviewed_by=None,
                reviewed_at=None, amendment_id=None,
                agreement_event_id=None, created_actor_type="USER"))
            audit105(db, actor, "g105.amendment_proposals.register",
                     "amendment_proposals", row_id)
            return get(db, "amendment_proposals", row_id)

        return write(operation)

    @router.post("/amendment-proposals/{row_id}/review")
    def review_proposal(row_id: int, payload: dict,
                        actor=Depends(executive)):
        values = body_of(payload, ("decision",), required=("decision",))
        if values["decision"] not in ("APPROVED", "REJECTED_INTERNAL",
                                      "WITHDRAWN"):
            invalid("decision が値域外です")

        def operation(db):
            proposal = get(db, "amendment_proposals", row_id, lock=True)
            if proposal["proposal_status"] not in ("DRAFT", "PENDING_CREATED"):
                conflict("審査可能な提案状態ではありません")
            if values["decision"] in ("REJECTED_INTERNAL", "WITHDRAWN"):
                # spec 4.4: the same transaction cancels the pre-created
                # PENDING amendment; a reverse amendment is NOT the
                # routine remedy.
                if proposal["amendment_id"] is not None:
                    amendment = get(db, "management_contract_amendments",
                                    proposal["amendment_id"], lock=True)
                    if amendment["approval_status"] == "PENDING":
                        update(db, actor, "management_contract_amendments",
                               amendment, dict(approval_status="CANCELLED"))
                update(db, actor, "amendment_proposals", proposal, dict(
                    proposal_status=values["decision"],
                    reviewed_by=actor.user_id, reviewed_at=_now()))
            else:
                if proposal["proposal_status"] != "DRAFT":
                    conflict("PENDING amendment は既に生成済みです")
                # Pre-create the PENDING amendment (spec 4.2 flow): the
                # proposed snapshot for the change re-explanation is this
                # amendment's after_snapshot, and created_by is the
                # PENDING creator for the second-person check.
                _before = _jload(proposal["before_snapshot"], {}) or {}
                _after = _jload(proposal["after_snapshot"], {}) or {}
                _keys = [k for k in _after if _before.get(k) != _after[k]]
                _seq = db.execute(
                    """SELECT COALESCE(MAX(amendment_seq),0) AS n
                       FROM management_contract_amendments
                       WHERE tenant_id=? AND contract_id=?""",
                    (TENANT_ID, proposal["contract_id"])).fetchone()["n"]
                amendment_id = insert(db, actor,
                                      "management_contract_amendments", dict(
                    contract_id=proposal["contract_id"],
                    amendment_seq=int(_seq) + 1,
                    change_type=proposal["change_type"],
                    before_snapshot=json.dumps(
                        {k: _before.get(k) for k in _keys},
                        ensure_ascii=False),
                    after_snapshot=json.dumps(
                        {k: _after.get(k) for k in _keys},
                        ensure_ascii=False),
                    reason=proposal["reason"],
                    effective_date=proposal["planned_effective_date"],
                    approval_status="PENDING"))
                update(db, actor, "amendment_proposals", proposal, dict(
                    proposal_status="PENDING_CREATED",
                    amendment_id=amendment_id,
                    reviewed_by=actor.user_id, reviewed_at=_now()))
            fresh = get(db, "amendment_proposals", row_id)
            audit105(db, actor, "g105.amendment_proposals.review",
                     "amendment_proposals", row_id,
                     ref=f"decision:{values['decision']}")
            return fresh

        return write(operation)

    B2_FIELD_MATRIX = {
        "FEE_TERMS": {"fee_plan_id"},
        "SCHEDULE_TERMS": {"settlement_cutoff_day", "remittance_day"},
        "CONTACT_TERMS": {"contact_note", "deposit_custodian"},
        "DESTINATION": {"payee_destination_id", "payee_party_id"},
        "UNITS": {"unit_ids"},
        "TERM": {"start_date", "end_date"},
        "BRANCH": {"branch_id"},
        "OTHER": {"deposit_custodian"},
    }

    def validate_b2_change(db, contract, change_type, before, after,
                           effective_date=None):
        """Field-matrix validation mirroring the 02 validate_change_fields
        management matrix (the original is private to the 02 closure):
        identity fields are immutable, only whitelisted fields may ride
        a change type, and a payee change is DESTINATION-only and bound
        to an ACTIVE destination of the new payee."""
        if change_type not in B2_FIELD_MATRIX:
            invalid("change_type が正しくありません")
        delta = {k: v for k, v in after.items() if before.get(k) != v}
        if not delta:
            invalid("変更内容を指定してください")
        identity = {"owner_party_id", "principal_party_id", "contract_code"}
        if identity & delta.keys():
            invalid("変更で当事者は変更できません。新契約として締結して"
                    "ください")
        if "payee_party_id" in delta and change_type != "DESTINATION":
            invalid("payee の変更は DESTINATION 変更でのみ指定できます")
        allowed = B2_FIELD_MATRIX[change_type]
        for key in delta:
            if key in ("fee_plan_version", "fee_plan_snapshot") and \
                    "fee_plan_id" in delta:
                continue
            if key not in allowed:
                invalid(f"この変更種別（{change_type}）では変更できない"
                        f"項目です（{key}）")
        if change_type == "DESTINATION" and "payee_party_id" in delta:
            dest_id = delta.get("payee_destination_id")
            if not _is_int(dest_id):
                invalid("payee 変更には確定済み送金先バージョンが必要です")
            dest = get(db, "remittance_destinations", dest_id)
            if int(dest["payee_party_id"]) != int(delta["payee_party_id"]) \
                    or dest["status"] != "ACTIVE":
                invalid("payee 変更は新 payee の ACTIVE な送金先に"
                        "結び付けなければなりません")
            if effective_date is not None and \
                    dest["effective_from"] is not None and \
                    dest["effective_from"] > effective_date:
                # C-3 parity with the 02 validator (M-03-R1-R1-R1):
                # ACTIVE is not enough -- the destination version must
                # already be in effect on the change effective date.
                invalid("送金先バージョンは変更の効力発生日時点で"
                        "有効でなければなりません"
                        f"（送金先の効力発生日 {dest['effective_from']} "
                        f"> 変更効力発生日 {effective_date}）")
        return delta

    def commit_amendments_core(db, actor, *, contract, proposals,
                               agreement_at, agreeing_parties,
                               agreement_evidence_ref, final_content_hash,
                               effective_date):
        """Same-day multi-change composition, mirroring the 02 section
        3.3 rule (base = the version effective the day before, or
        today's already-CONFIRMED version; same-day predecessors become
        SUPERSEDED with effective_to = effective date; new version is
        max+1; EVERY amendment's creator must differ from the confirmer
        -- the 02 rule, which section 4.2 incorporates in full)."""
        base = resolve_version_on(db, contract["id"],
                                  effective_date - timedelta(days=1))
        if base is None:
            base = db.execute(
                """SELECT * FROM contract_terms_versions WHERE tenant_id=?
                   AND contract_id=? AND effective_from=?
                   AND version_status='EFFECTIVE'
                   ORDER BY terms_version DESC LIMIT 1""",
                (TENANT_ID, contract["id"], effective_date)).fetchone()
        if base is None:
            invalid("合成の基礎となる条項版本が解決できません")
        merged = _jload(base["terms_snapshot"], {}) or {}
        amendment_ids = []
        prepared = []
        for proposal in proposals:
            amendment = get(db, "management_contract_amendments",
                            proposal["amendment_id"], lock=True)
            if amendment["approval_status"] != "PENDING":
                conflict("PENDING でない amendment が含まれています")
            if proposal["change_type"] in SECOND_PERSON_TYPES and \
                    int(amendment["created_by"]) == int(actor.user_id):
                invalid("FEE_TERMS／DESTINATION／UNITS の確認者は PENDING "
                        "生成者と別人でなければなりません（§4.2）")
            delta = validate_b2_change(
                db, contract, proposal["change_type"],
                _jload(proposal["before_snapshot"], {}) or {},
                _jload(proposal["after_snapshot"], {}) or {},
                effective_date=effective_date)
            merged.update(delta)
            amendment_ids.append(int(proposal["amendment_id"]))
            prepared.append((proposal, amendment))
        siblings = db.execute(
            """SELECT DISTINCT created_by FROM
               management_contract_amendments WHERE tenant_id=?
               AND contract_id=? AND effective_date=?
               AND approval_status='CONFIRMED' AND id NOT IN (%s)""" % (
                ",".join("?" * len(amendment_ids))),
            (TENANT_ID, contract["id"], effective_date,
             *amendment_ids)).fetchall()
        for sib in siblings:
            if int(sib["created_by"]) == int(actor.user_id):
                conflict("同日合成では各 amendment の作成者と確認者を"
                         "分離しなければなりません（02 §3.3）")
        for proposal, amendment in prepared:
            update(db, actor, "management_contract_amendments", amendment,
                   dict(approval_status="CONFIRMED",
                        confirmed_by=actor.user_id))
        for old in db.execute(
                """SELECT * FROM contract_terms_versions WHERE tenant_id=?
                   AND contract_id=? AND (effective_from>=? OR id=?)
                   AND version_status<>'SUPERSEDED'
                   ORDER BY effective_from""",
                (TENANT_ID, contract["id"], effective_date,
                 base["id"])).fetchall():
            if int(old["id"]) == int(base["id"]) and \
                    old["effective_from"] < effective_date:
                update(db, actor, "contract_terms_versions", old,
                       dict(effective_to=effective_date))
            elif int(old["id"]) != int(base["id"]):
                update(db, actor, "contract_terms_versions", old, dict(
                    version_status="SUPERSEDED",
                    effective_to=(effective_date
                                  if old["effective_from"] >= effective_date
                                  else old["effective_to"])))
            elif (int(old["id"]) == int(base["id"]) and
                    old["effective_from"] >= effective_date):
                update(db, actor, "contract_terms_versions", old, dict(
                    version_status="SUPERSEDED",
                    effective_to=effective_date))
        max_version = db.execute(
            """SELECT COALESCE(MAX(terms_version),0) AS n
               FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=?""",
            (TENANT_ID, contract["id"])).fetchone()["n"]
        new_version_id = insert(db, actor, "contract_terms_versions", dict(
            contract_id=contract["id"], terms_version=max_version + 1,
            effective_from=effective_date, effective_to=None,
            version_status="EFFECTIVE",
            terms_snapshot=json.dumps(merged, ensure_ascii=False)))
        version_map = {str(aid): new_version_id for aid in amendment_ids}
        event = create_agreement_event(
            db, actor, contract=contract, event_kind="CONCLUSION_CHANGE",
            agreement_at=agreement_at, agreeing_parties=agreeing_parties,
            agreement_evidence_ref=agreement_evidence_ref,
            final_content_hash=final_content_hash,
            payload={"amendment_ids": amendment_ids,
                     "amendment_version_map": version_map},
            terms_version_id=new_version_id, source="USER_INPUT")
        for proposal, _amendment in prepared:
            update(db, actor, "amendment_proposals", proposal, dict(
                proposal_status="COMMITTED", agreement_event_id=event["id"]))
        return event, new_version_id, amendment_ids, version_map

    @router.post("/contracts/{contract_id}/amendments/commit")
    def commit_amendments(contract_id: int, payload: dict,
                          actor=Depends(executive)):
        values = body_of(payload, (
            "proposal_ids", "agreement_at", "agreeing_parties",
            "agreement_evidence_ref", "final_content_hash",
            "effective_date", "dependencies",
        ), required=("proposal_ids", "agreement_at", "agreeing_parties",
                     "agreement_evidence_ref", "final_content_hash",
                     "effective_date"))
        if not isinstance(values["proposal_ids"], list) or \
                not values["proposal_ids"]:
            invalid("proposal_ids は 1 件以上の配列が必要です")
        agreement_at = _pdt(values["agreement_at"], "agreement_at")
        effective_date = _pdate(values["effective_date"], "effective_date")

        def operation(db):
            lock_dependency_set(db, actor, values.get("dependencies"),
                                [contract_id])
            contract = lock_contract(db, contract_id)
            if contract["status"] != "ACTIVE":
                conflict("amendment 原子提交は ACTIVE 契约にのみ適用"
                         "できます")
            proposals = []
            for pid in values["proposal_ids"]:
                proposal = get(db, "amendment_proposals", pid, lock=True)
                if int(proposal["contract_id"]) != contract_id or \
                        proposal["proposal_status"] != "PENDING_CREATED" or \
                        proposal["amendment_id"] is None:
                    invalid("PENDING_CREATED でない提案が含まれています")
                proposals.append(proposal)
            state = "READY"
            for proposal in proposals:
                one_state, _inst = ready_recheck(
                    db,
                    root_key=(f"EXPL-CHG:"
                              f"{proposal['amendment_id']}"),
                    contract_id=contract_id,
                    doc_type="EXPLANATION_CHANGE",
                    final_content_hash=values["final_content_hash"],
                    agreement_at=agreement_at)
                if one_state == "HISTORICAL":
                    state = "HISTORICAL"
                    break
            if state == "HISTORICAL":
                return route_to_historical(
                    db, actor, contract=contract,
                    event_kind="CONCLUSION_CHANGE",
                    agreement_at=agreement_at,
                    agreeing_parties=values["agreeing_parties"],
                    agreement_evidence_ref=values["agreement_evidence_ref"],
                    final_content_hash=values["final_content_hash"],
                    payload={"proposal_ids": values["proposal_ids"]})
            event, version_id, amendment_ids, version_map = \
                commit_amendments_core(
                    db, actor, contract=contract, proposals=proposals,
                    agreement_at=agreement_at,
                    agreeing_parties=values["agreeing_parties"],
                    agreement_evidence_ref=values["agreement_evidence_ref"],
                    final_content_hash=values["final_content_hash"],
                    effective_date=effective_date)
            return {"event_id": event["id"], "terms_version_id": version_id,
                    "amendment_ids": amendment_ids,
                    "amendment_version_map": version_map,
                    "routed": "COMMITTED"}

        return write(operation)

    @router.get("/conclusion-events/{event_id}/document-obligation",
                dependencies=[Depends(g105_read)])
    def merged_document_obligation(event_id: int):
        """PATCH-04-05: exactly one merged document-obligation set per
        conclusion event; the root is CONCL:<event_id>, children keep
        their own references, the lookup is idempotent, and sufficiency
        is judged on the merged set as a whole."""
        with connect() as db:
            event = get(db, "lifecycle_events", event_id)
            payload = _jload(event["payload"], {}) or {}
            return {"root": f"CONCL:{event_id}",
                    "event_id": event_id,
                    "amendment_ids": payload.get("amendment_ids", []),
                    "amendment_version_map":
                        payload.get("amendment_version_map", {}),
                    "task_kinds": [t["task_kind"] for t in db.execute(
                        """SELECT DISTINCT task_kind FROM post_event_tasks
                           WHERE tenant_id=? AND source_event_id=?""",
                        (TENANT_ID, event_id)).fetchall()]}

    # -- spec 4.3 equivalence confirmation ----------------------------------
    @router.post("/versions/{version_id}/equivalence-confirmation")
    def confirm_version_equivalence(version_id: int, payload: dict,
                                    actor=Depends(executive)):
        values = body_of(payload, (
            "agreement_at", "agreeing_parties", "agreement_evidence_ref",
            "final_content_hash", "equivalence_evidence",
        ), required=("agreement_at", "agreeing_parties",
                     "agreement_evidence_ref", "final_content_hash",
                     "equivalence_evidence"))
        agreement_at = _pdt(values["agreement_at"], "agreement_at")

        def operation(db):
            version = get(db, "contract_terms_versions", version_id)
            contract = lock_contract(db, version["contract_id"])
            event = create_agreement_event(
                db, actor, contract=contract,
                event_kind="EQUIVALENCE_CONFIRMATION",
                agreement_at=agreement_at,
                agreeing_parties=values["agreeing_parties"],
                agreement_evidence_ref=values["agreement_evidence_ref"],
                final_content_hash=values["final_content_hash"],
                payload={"terms_version_id": version_id},
                terms_version_id=version_id, source="USER_INPUT",
                equivalence_evidence=values["equivalence_evidence"])
            guard = lock_block_guard(db, actor, "VERSION", version_id)
            released = False
            if guard["is_blocked"]:
                fresh = get(db, "block_registry", guard["id"])
                update(db, actor, "block_registry", fresh, dict(
                    is_blocked=0, released_by=actor.user_id,
                    released_at=_now(),
                    release_reason="equivalence confirmation event "
                                   f"{event['id']}"))
                released = True
            audit105(db, actor, "g105.b2.equivalence_confirmation",
                     "contract_terms_versions", version_id,
                     ref=f"event:{event['id']}")
            return {"event_id": event["id"], "version_id": version_id,
                    "isolation_released": released}

        return write(operation)

    # -- spec 5 renewal (management side) -----------------------------------
    RENEWAL_CLASSES = ("RENEWAL_AGREED", "NOTICE_ONLY", "ESCALATION_REVIEW",
                       "NO_RENEWAL", "OUT_OF_SCOPE")

    @router.post("/renewals/extract")
    def extract_renewals(payload: dict, actor=Depends(manager)):
        """Spec 5.1 extraction: the term end is read from the terms
        snapshot (never the contract master); the mother set is every
        distinct term_identity (contract x term window) whose end falls
        in the window; classes are mutually exclusive and their counts
        reconcile to the mother set; SUPERSEDED versions are excluded;
        the run is recorded and re-runs are idempotent."""
        values = body_of(payload, ("as_of", "window_days"),
                         required=("as_of",))
        as_of = _pdate(values["as_of"], "as_of")
        window = int(values.get("window_days") or 92)
        start, end = as_of, as_of + timedelta(days=window)

        def operation(db):
            contracts = db.execute(
                """SELECT * FROM management_contracts
                   WHERE tenant_id=? AND status IN ('ACTIVE','DRAFT')
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            mother, classes = [], {c: 0 for c in RENEWAL_CLASSES}
            case_ids = {}
            for contract in contracts:
                if entity_revoked105(db, "management_contracts",
                                     contract["id"]):
                    continue
                seen = set()
                for version in db.execute(
                        """SELECT * FROM contract_terms_versions
                           WHERE tenant_id=? AND contract_id=?
                             AND version_status<>'SUPERSEDED'
                           ORDER BY effective_from""",
                        (TENANT_ID, contract["id"])).fetchall():
                    snap = _jload(version["terms_snapshot"], {}) or {}
                    t_start = _pdate(snap.get("start_date"), "start")
                    t_end = _pdate(snap.get("end_date"), "end")
                    if t_start is None or t_end is None:
                        continue
                    identity = f"{contract['id']}:{t_start}:{t_end}"
                    if identity in seen:
                        continue
                    seen.add(identity)
                    if not (start <= t_end <= end):
                        continue
                    mother.append(identity)
                    agreed = db.execute(
                        """SELECT COUNT(*) AS n FROM renewal_cases
                           WHERE tenant_id=? AND term_identity=?
                             AND case_status IN ('AGREED_REACHED',
                                                 'FULLY_CLOSED')""",
                        (TENANT_ID, identity)).fetchone()["n"]
                    notices = db.execute(
                        """SELECT COUNT(*) AS n FROM lifecycle_events
                           WHERE tenant_id=?
                             AND subject_type='MANAGEMENT_CONTRACT'
                             AND subject_id=? AND event_kind IN
                               ('RENEWAL_NOTICE','TERMINATION_NOTICE')
                             AND confirmation_status<>'REJECTED'""",
                        (TENANT_ID, contract["id"])).fetchone()["n"]
                    if agreed:
                        cls = "RENEWAL_AGREED"
                    elif notices:
                        cls = "NOTICE_ONLY"
                    elif t_end < as_of:
                        cls = "ESCALATION_REVIEW"
                    else:
                        cls = "NO_RENEWAL"
                    classes[cls] += 1
                    existing = db.execute(
                        """SELECT * FROM renewal_cases WHERE tenant_id=?
                           AND subject_type='MANAGEMENT_CONTRACT'
                           AND term_identity=?""",
                        (TENANT_ID, identity)).fetchone()
                    if existing is None:
                        row_id = insert(db, actor, "renewal_cases", dict(
                            case_id=db.execute(
                                "SELECT COALESCE(MAX(case_id),0)+1 AS n "
                                "FROM renewal_cases WHERE tenant_id=?",
                                (TENANT_ID,)).fetchone()["n"],
                            subject_type="MANAGEMENT_CONTRACT",
                            subject_id=contract["id"],
                            contract_id=contract["id"],
                            term_identity=identity, term_start=t_start,
                            term_end=t_end,
                            case_status=("ESCALATED" if cls ==
                                         "ESCALATION_REVIEW" else "OPEN"),
                            superseded_by_case_id=None,
                            escalated=1 if cls == "ESCALATION_REVIEW" else 0,
                            created_actor_type="USER"))
                        case_ids[identity] = row_id
                    else:
                        case_ids[identity] = existing["id"]
            total = sum(classes.values())
            record_reconciliation(
                db, actor,
                f"RENEWAL_EXTRACTION:{as_of}:{window}",
                "renewal_cases:extraction",
                "RENEWAL_EXTRACTION",
                json.dumps({"mother": len(mother), "classes": classes,
                            "identities": mother,
                            "reconciliation": (
                                "MATCHED" if total == len(mother)
                                else "MISMATCH")}, ensure_ascii=False))
            audit105(db, actor, "g105.b2.renewal_extract", "renewal_cases",
                     0, ref=f"mother:{len(mother)}")
            return {"as_of": str(as_of), "mother_count": len(mother),
                    "classes": classes, "total": total,
                    "case_ids": case_ids}

        return write(operation)

    @router.post("/renewal-cases/{case_id}/generations", status_code=201)
    def register_generation(case_id: int, payload: dict,
                            actor=Depends(manager)):
        """Spec 5.2: generations are never rewritten; the business root
        is RENEWAL:<case_id>:<generation_seq>."""
        values = body_of(payload, ("generation_kind", "instance_ref",
                                   "delivery_status"),
                         required=("generation_kind",))
        if values["generation_kind"] not in (
                "INITIAL_NOTICE", "REVISED_NOTICE", "AGREEMENT_DOC"):
            invalid("generation_kind が値域外です")

        def operation(db):
            case = get(db, "renewal_cases", case_id, lock=True)
            seq = db.execute(
                """SELECT COALESCE(MAX(generation_seq),0)+1 AS n
                   FROM notice_generations WHERE tenant_id=?
                   AND case_id=?""",
                (TENANT_ID, case_id)).fetchone()["n"]
            row_id = insert(db, actor, "notice_generations", dict(
                case_id=case_id, generation_seq=seq,
                generation_kind=values["generation_kind"],
                instance_ref=values.get("instance_ref"),
                delivery_status=values.get("delivery_status"),
                business_root_key=f"RENEWAL:{case['case_id']}:{seq}",
                created_actor_type="USER"))
            audit105(db, actor, "g105.renewal_generations.register",
                     "notice_generations", row_id)
            return get(db, "notice_generations", row_id)

        return write(operation)

    def maybe_create_renewal_receivables(db, actor, *, contract, event,
                                         clause_inputs):
        """Spec 5.7 occurrence: inside the 5.3 atomic commit -- a
        receivable is generated only when the terms define it AND the
        amount is reproducible from the recorded derivation; otherwise
        only a candidate record is kept (no receivable row)."""
        created, candidates = [], []
        for item in clause_inputs or ():
            kind = item.get("receivable_kind")
            key = (f"owner-receivable:{contract['id']}:{event['id']}:{kind}")
            derivation = item.get("amount_derivation") or {}
            amount = item.get("amount")
            reproducible = (
                _is_int(amount) and amount > 0
                and _is_int(derivation.get("base_amount"))
                and _is_int(derivation.get("quantity"))
                and int(derivation["base_amount"]) * int(derivation["quantity"])
                == int(amount)
                and item.get("basis_terms_version_id")
                and item.get("basis_clause_ref"))
            if not reproducible:
                candidates.append({"receivable_kind": kind,
                                   "idempotency_key": key,
                                   "reason": "terms definition or "
                                             "reproducibility missing"})
                continue
            existing = db.execute(
                """SELECT * FROM owner_nonperiodic_receivables
                   WHERE tenant_id=? AND idempotency_key=?""",
                (TENANT_ID, key)).fetchone()
            if existing is not None:
                created.append(existing["id"])
                continue
            row_id = insert(db, actor, "owner_nonperiodic_receivables", dict(
                contract_id=contract["id"], receivable_kind=kind,
                basis_terms_version_id=item["basis_terms_version_id"],
                basis_clause_ref=item["basis_clause_ref"], amount=amount,
                amount_derivation=json.dumps(derivation, ensure_ascii=False),
                debtor_party_id=contract["owner_party_id"],
                creditor="COMPANY",
                due_date=_pdate(item.get("due_date"), "due_date"),
                source_event_id=event["id"], idempotency_key=key,
                status="ACCRUED", recovered_amount=0, settlement_ref=None,
                basis_ref=item.get("basis_ref"),
                created_actor_type="USER"))
            created.append(row_id)
        if candidates:
            record_reconciliation(
                db, actor, f"receivable-candidates:{event['id']}",
                f"lifecycle_events:{event['id']}",
                "RECEIVABLE_CANDIDATES",
                json.dumps({"candidates": candidates},
                           ensure_ascii=False))
        return created

    @router.post("/renewal-cases/{case_id}/commit")
    def commit_renewal(case_id: int, payload: dict,
                       actor=Depends(executive)):
        """Spec 5.3 atomic commit (PATCH-04-06): READY is re-checked
        under the case/contract locks against the EXPLANATION_INITIAL
        instance rooted at EXPL-RENEWAL:<case_id> (branch A/B only --
        branch C and historical-explanation reuse are refused), R2-03
        routes early agreements to the controlled intake, exactly one
        CONCLUSION_RENEWAL event is the normative identity, attached
        amendments ride in its payload, 5.7 receivables are generated in
        the same transaction, and FULLY_CLOSED is reached only through
        the single post-processing definition (steps 6+7)."""
        values = body_of(payload, (
            "agreement_at", "agreeing_parties", "agreement_evidence_ref",
            "final_content_hash", "branch", "proposal_ids",
            "new_term", "receivable_clauses", "dependencies",
            "post_steps",
        ), required=("agreement_at", "agreeing_parties",
                     "agreement_evidence_ref", "final_content_hash",
                     "branch", "new_term"))
        if values["branch"] not in ("A", "BRANCH_A", "B", "BRANCH_B"):
            invalid("更新の原子提交は分支 A／B のみです（分支 C は不可、"
                    "PATCH-04-06）")
        if not isinstance(values["new_term"], dict) or \
                not values["new_term"].get("start_date") or \
                not values["new_term"].get("end_date"):
            invalid("new_term（start_date／end_date）が必要です")
        agreement_at = _pdt(values["agreement_at"], "agreement_at")
        post_steps = values.get("post_steps") or {}

        def operation(db):
            case = get(db, "renewal_cases", case_id, lock=True)
            contract_id = case["contract_id"]
            lock_dependency_set(db, actor, values.get("dependencies"),
                                [contract_id])
            contract = lock_contract(db, contract_id)
            if case["case_status"] in ("AGREED_REACHED", "FULLY_CLOSED"):
                conflict("当該 case は既に合意到達済みです")
            state, inst = ready_recheck(
                db, root_key=f"EXPL-RENEWAL:{case['case_id']}",
                contract_id=contract_id, doc_type="EXPLANATION_INITIAL",
                final_content_hash=values["final_content_hash"],
                agreement_at=agreement_at)
            if state == "HISTORICAL":
                return route_to_historical(
                    db, actor, contract=contract,
                    event_kind="CONCLUSION_RENEWAL",
                    agreement_at=agreement_at,
                    agreeing_parties=values["agreeing_parties"],
                    agreement_evidence_ref=values["agreement_evidence_ref"],
                    final_content_hash=values["final_content_hash"],
                    payload={"renewal_case_id": case["case_id"]})
            proposals = []
            for pid in values.get("proposal_ids") or ():
                proposal = get(db, "amendment_proposals", pid, lock=True)
                if proposal["proposal_status"] != "PENDING_CREATED":
                    invalid("附帯変更は PENDING_CREATED の提案のみです")
                proposals.append(proposal)
            for proposal in proposals:
                att_state, _att_inst = ready_recheck(
                    db,
                    root_key=(f"EXPL-CHG:"
                              f"{proposal['amendment_id']}"),
                    contract_id=contract_id,
                    doc_type="EXPLANATION_CHANGE",
                    final_content_hash=values["final_content_hash"],
                    agreement_at=agreement_at)
                if att_state == "HISTORICAL":
                    return route_to_historical(
                        db, actor, contract=contract,
                        event_kind="CONCLUSION_RENEWAL",
                        agreement_at=agreement_at,
                        agreeing_parties=values["agreeing_parties"],
                        agreement_evidence_ref=values[
                            "agreement_evidence_ref"],
                        final_content_hash=values["final_content_hash"],
                        payload={"renewal_case_id": case["case_id"],
                                 "proposal_ids": [
                                     int(pr["id"]) for pr in proposals],
                                 "historical_reason":
                                     "ATTACHED_EXPLANATION_STALE"})
            current = latest_version(db, contract_id)
            merged = _jload(current["terms_snapshot"], {}) or {}
            merged.update(values["new_term"])
            for proposal in proposals:
                merged.update(validate_b2_change(
                    db, contract, proposal["change_type"],
                    _jload(proposal["before_snapshot"], {}) or {},
                    _jload(proposal["after_snapshot"], {}) or {},
                    effective_date=_pdate(
                        values["new_term"]["start_date"], "start")))
            new_start = _pdate(values["new_term"]["start_date"], "start")
            new_end = _pdate(values["new_term"]["end_date"], "end")
            for old in db.execute(
                    """SELECT * FROM contract_terms_versions
                       WHERE tenant_id=? AND contract_id=?
                         AND version_status<>'SUPERSEDED'
                       ORDER BY effective_from""",
                    (TENANT_ID, contract_id)).fetchall():
                if old["effective_from"] < new_start:
                    update(db, actor, "contract_terms_versions", old,
                           dict(effective_to=new_start))
                else:
                    update(db, actor, "contract_terms_versions", old, dict(
                        version_status="SUPERSEDED",
                        effective_to=new_start))
            max_version = db.execute(
                """SELECT COALESCE(MAX(terms_version),0) AS n
                   FROM contract_terms_versions WHERE tenant_id=?
                   AND contract_id=?""",
                (TENANT_ID, contract_id)).fetchone()["n"]
            new_version_id = insert(db, actor, "contract_terms_versions",
                                    dict(
                contract_id=contract_id, terms_version=max_version + 1,
                effective_from=new_start, effective_to=None,
                version_status="EFFECTIVE",
                terms_snapshot=json.dumps(merged, ensure_ascii=False)))
            amendment_ids, version_map = [], {}
            for proposal in proposals:
                amendment = get(db, "management_contract_amendments",
                                proposal["amendment_id"], lock=True)
                if proposal["change_type"] in SECOND_PERSON_TYPES and \
                        int(amendment["created_by"]) == int(actor.user_id):
                    invalid("附帯変更（FEE_TERMS／DESTINATION／UNITS）の"
                            "確認者は PENDING 生成者と別人でなければ"
                            "なりません（§4.2）")
                update(db, actor, "management_contract_amendments",
                       amendment, dict(approval_status="CONFIRMED",
                                       confirmed_by=actor.user_id))
                amendment_ids.append(int(proposal["amendment_id"]))
                version_map[str(proposal["amendment_id"])] = new_version_id
            event = create_agreement_event(
                db, actor, contract=contract, event_kind="CONCLUSION_RENEWAL",
                agreement_at=agreement_at,
                agreeing_parties=values["agreeing_parties"],
                agreement_evidence_ref=values["agreement_evidence_ref"],
                final_content_hash=values["final_content_hash"],
                payload={"renewal_case_id": case["case_id"],
                         "amendment_ids": amendment_ids,
                         "amendment_version_map": version_map},
                terms_version_id=new_version_id, source="USER_INPUT")
            for proposal in proposals:
                update(db, actor, "amendment_proposals", proposal, dict(
                    proposal_status="COMMITTED",
                    agreement_event_id=event["id"]))
            receivable_ids = maybe_create_renewal_receivables(
                db, actor, contract=contract, event=event,
                clause_inputs=values.get("receivable_clauses"))
            # Post-processing: the ONLY definition of FULLY_CLOSED is
            # steps 6 (successor case for the new term registered) AND
            # 7 (notice generation for the new term registered).
            fully_closed = False
            if post_steps.get("step6_successor_case") and \
                    post_steps.get("step7_notice_generation"):
                new_identity = (f"{contract_id}:{new_start}:{new_end}")
                successor_case = db.execute(
                    """SELECT * FROM renewal_cases WHERE tenant_id=?
                       AND subject_type='MANAGEMENT_CONTRACT'
                       AND term_identity=?""",
                    (TENANT_ID, new_identity)).fetchone()
                if successor_case is None:
                    successor_id = insert(db, actor, "renewal_cases", dict(
                        case_id=db.execute(
                            "SELECT COALESCE(MAX(case_id),0)+1 AS n FROM "
                            "renewal_cases WHERE tenant_id=?",
                            (TENANT_ID,)).fetchone()["n"],
                        subject_type="MANAGEMENT_CONTRACT",
                        subject_id=contract_id, contract_id=contract_id,
                        term_identity=new_identity, term_start=new_start,
                        term_end=new_end, case_status="OPEN",
                        superseded_by_case_id=None, escalated=0,
                        created_actor_type="USER"))
                    successor_case = get(db, "renewal_cases", successor_id)
                gen = db.execute(
                    """SELECT * FROM notice_generations WHERE tenant_id=?
                       AND case_id=? AND generation_kind='INITIAL_NOTICE'""",
                    (TENANT_ID, successor_case["id"])).fetchone()
                if gen is None:
                    insert(db, actor, "notice_generations", dict(
                        case_id=successor_case["id"], generation_seq=1,
                        generation_kind="INITIAL_NOTICE",
                        instance_ref=None, delivery_status="REGISTERED",
                        business_root_key=(
                            f"RENEWAL:{successor_case['case_id']}:1"),
                        created_actor_type="USER"))
                fully_closed = True
            update(db, actor, "renewal_cases", case, dict(
                case_status=("FULLY_CLOSED" if fully_closed
                             else "AGREED_REACHED")))
            audit105(db, actor, "g105.b2.renewal_commit", "renewal_cases",
                     case_id, ref=f"event:{event['id']} "
                                  f"fully_closed:{fully_closed}")
            return {"event_id": event["id"],
                    "terms_version_id": new_version_id,
                    "case_status": ("FULLY_CLOSED" if fully_closed
                                    else "AGREED_REACHED"),
                    "receivable_ids": receivable_ids,
                    "routed": "COMMITTED"}

        return write(operation)

    @router.post("/renewal-cases/{case_id}/tacit-renewal")
    def register_tacit_renewal(case_id: int, payload: dict,
                               actor=Depends(executive)):
        """Spec 5.5: classification-3 escalation only -- an unconfirmed
        tacit renewal is never presumed to have ended the contract; the
        renewal fact, when confirmed, is a CONCLUSION_RENEWAL event
        with source MANUAL."""
        values = body_of(payload, (
            "confirmed", "agreement_at", "agreeing_parties",
            "agreement_evidence_ref", "final_content_hash", "new_term",
        ), required=("confirmed",))

        def operation(db):
            case = get(db, "renewal_cases", case_id, lock=True)
            contract = lock_contract(db, case["contract_id"])
            if not values["confirmed"]:
                update(db, actor, "renewal_cases", case, dict(
                    case_status="ESCALATED", escalated=1))
                audit105(db, actor, "g105.b2.tacit_renewal_escalation",
                         "renewal_cases", case_id,
                         ref="unconfirmed: not presumed ended (5.5)")
                return {"case_id": case_id, "case_status": "ESCALATED",
                        "event_id": None}
            for field in ("agreement_at", "agreeing_parties",
                          "agreement_evidence_ref", "final_content_hash",
                          "new_term"):
                if values.get(field) is None:
                    invalid(f"確認済み黙示更新には {field} が必要です")
            event = create_agreement_event(
                db, actor, contract=contract, event_kind="CONCLUSION_RENEWAL",
                agreement_at=_pdt(values["agreement_at"], "agreement_at"),
                agreeing_parties=values["agreeing_parties"],
                agreement_evidence_ref=values["agreement_evidence_ref"],
                final_content_hash=values["final_content_hash"],
                payload={"renewal_case_id": case["case_id"],
                         "tacit": True},
                terms_version_id=None, source="MANUAL")
            update(db, actor, "renewal_cases", case, dict(
                case_status="AGREED_REACHED"))
            audit105(db, actor, "g105.b2.tacit_renewal", "renewal_cases",
                     case_id, ref=f"event:{event['id']}")
            return {"case_id": case_id, "case_status": "AGREED_REACHED",
                    "event_id": event["id"]}

        return write(operation)

    # -- spec 5.7 + PATCH-03-04 receivables ----------------------------------
    def lock_receivable_context(db, receivable_id, fund_account_id=None):
        """PATCH-03-09 full lock order: receivable row lock, then the
        fund-account row and its holds under the shared account lock."""
        receivable = get(db, "owner_nonperiodic_receivables", receivable_id,
                         lock=True)
        account = holds = None
        if fund_account_id is not None:
            account, holds = lock_fund_account(db, fund_account_id)
        return receivable, account, holds

    @router.post("/receivables/{receivable_id}/apply-settlement")
    def apply_receivable_settlement(receivable_id: int, payload: dict,
                                    actor=Depends(executive)):
        """PATCH-03-04 settlement application: deduction is capped at
        min(remaining, settlement payable, eligible fund balance);
        partial recovery keeps ACCRUED with recovered_amount preserved;
        only full recovery settles; the fund conversion entry, the
        deduction and the settlement confirmation happen in one
        transaction under the PATCH-03-09 lock order."""
        values = body_of(payload, ("settlement_id", "fund_account_id",
                                   "expected_version"),
                         required=("settlement_id", "fund_account_id"))

        def operation(db):
            receivable, account, holds = lock_receivable_context(
                db, receivable_id, values["fund_account_id"])
            if values.get("expected_version") is not None and \
                    int(receivable["version"]) != \
                    int(values["expected_version"]):
                conflict("債権の版が変化しています")
            if receivable["status"] != "ACCRUED":
                conflict("ACCRUED の債権のみ精算算入できます")
            settlement = get(db, "owner_settlements",
                             values["settlement_id"], lock=True)
            # PATCH-03-08 (B3 verification/fill): the settlement
            # application is a listed consumption entrance -- the
            # SETTLEMENT and CONTRACT guard rows are locked and the
            # block state re-validated at this submission point.
            assert_not_blocked(db, actor, "SETTLEMENT", settlement["id"])
            assert_not_blocked(db, actor, "CONTRACT",
                               settlement["management_contract_id"])
            if int(settlement["management_contract_id"]) != \
                    int(receivable["contract_id"]):
                invalid("精算と債権の契约が一致しません")
            contract = get(db, "management_contracts",
                           receivable["contract_id"])
            if int(contract["owner_party_id"]) != \
                    int(receivable["debtor_party_id"]):
                invalid("主体同一性が成立しません（債権の debtor と精算"
                        "契约の owner が不一致）")
            remaining = int(receivable["amount"]) - \
                int(receivable["recovered_amount"])
            held = sum(int(h["held_amount"]) - int(h["released_amount"])
                       for h in holds if h["status"] == "ACTIVE")
            eligible = max(0, int(account["balance_amount"]) - held)
            deduction = min(remaining, int(settlement["payable_amount"]),
                            eligible)
            if deduction <= 0:
                invalid("控除可能額がありません（残額・payable・適格残高"
                        "のいずれかが 0）")
            today = date.today()
            entry_id = insert(db, actor, "fund_ledger_entries", dict(
                entry_code=f"ONR-CONV-{receivable_id}-{uuid.uuid4().hex[:10]}",
                transaction_group_id=f"onr-settle:{receivable_id}:"
                                     f"{settlement['id']}",
                fund_account_id=account["id"],
                management_contract_id=receivable["contract_id"],
                fund_category="OWNER_FUNDS", entry_type="CONVERSION",
                direction="OUT", amount=deduction, posting_date=today,
                accounting_month=date(today.year, today.month, 1),
                source_type="owner_nonperiodic_receivables",
                source_id=receivable_id, reversal_of_id=None,
                reason="PATCH-03-04 settlement deduction "
                       "(OWNER_NONPERIODIC_RECEIVABLE)"))
            db.execute(
                """UPDATE fund_accounts SET balance_amount=balance_amount-?
                   WHERE tenant_id=? AND id=?""",
                (deduction, TENANT_ID, account["id"]))
            recovered = int(receivable["recovered_amount"]) + deduction
            # Spec 5.7: partial recovery keeps status ACCRUED and the
            # progress lives in recovered_amount; SETTLED only at full
            # recovery.
            new_status = ("SETTLED" if recovered >= int(receivable["amount"])
                          else receivable["status"])
            update(db, actor, "owner_nonperiodic_receivables", receivable,
                   dict(recovered_amount=recovered, status=new_status,
                        settlement_ref=settlement["id"]))
            audit105(db, actor, "g105.receivables.apply_settlement",
                     "owner_nonperiodic_receivables", receivable_id,
                     ref=f"deduction:{deduction} entry:{entry_id} "
                         f"line_type:OWNER_NONPERIODIC_RECEIVABLE")
            return {"receivable_id": receivable_id, "deduction": deduction,
                    "remaining": int(receivable["amount"]) - recovered,
                    "status": new_status, "ledger_entry_id": entry_id}

        return write(operation)

    @router.post("/receivables/{receivable_id}/direct-payment")
    def record_direct_payment(receivable_id: int, payload: dict,
                              actor=Depends(manager)):
        """Direct payment is a formal cash application and requires
        bank evidence (PATCH-03-04); without it nothing is recorded."""
        values = body_of(payload, ("amount", "bank_evidence_ref",
                                   "fund_account_id", "expected_version"),
                         required=("amount", "bank_evidence_ref",
                                   "fund_account_id"))
        _check_refs(values, {"bank_evidence_ref": "FILE_ID"})
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数が必要です")

        def operation(db):
            receivable, account, _holds = lock_receivable_context(
                db, receivable_id, values["fund_account_id"])
            if values.get("expected_version") is not None and \
                    int(receivable["version"]) != \
                    int(values["expected_version"]):
                conflict("債権の版が変化しています")
            if receivable["status"] != "ACCRUED":
                conflict("消込可能な債権状態ではありません")
            remaining = int(receivable["amount"]) - \
                int(receivable["recovered_amount"])
            if int(values["amount"]) > remaining:
                invalid("支払額が債権残額を超えています")
            today = date.today()
            entry_id = insert(db, actor, "fund_ledger_entries", dict(
                entry_code=f"ONR-PAY-{receivable_id}-{uuid.uuid4().hex[:10]}",
                transaction_group_id=f"onr-pay:{receivable_id}",
                fund_account_id=account["id"],
                management_contract_id=receivable["contract_id"],
                fund_category="OWNER_FUNDS",
                entry_type="DIRECT_PAYMENT", direction="IN",
                amount=values["amount"], posting_date=today,
                accounting_month=date(today.year, today.month, 1),
                source_type="owner_nonperiodic_receivables",
                source_id=receivable_id, reversal_of_id=None,
                reason=f"direct payment bank_evidence:"
                       f"{values['bank_evidence_ref']}"))
            recovered = int(receivable["recovered_amount"]) + \
                int(values["amount"])
            new_status = ("SETTLED" if recovered >= int(receivable["amount"])
                          else receivable["status"])
            update(db, actor, "owner_nonperiodic_receivables", receivable,
                   dict(recovered_amount=recovered, status=new_status))
            audit105(db, actor, "g105.receivables.direct_payment",
                     "owner_nonperiodic_receivables", receivable_id,
                     ref=f"amount:{values['amount']} entry:{entry_id}")
            return {"receivable_id": receivable_id,
                    "recovered_amount": recovered,
                    "remaining": int(receivable["amount"]) - recovered,
                    "status": new_status, "ledger_entry_id": entry_id}

        return write(operation)

    @router.post("/receivables/{receivable_id}/reverse")
    def reverse_receivable_execution(receivable_id: int, payload: dict,
                                     actor=Depends(executive)):
        """Reversals never rewrite the original row: a reversal_records
        row (reversal_of mandatory) carries the reversal, cumulative
        partial reversals never exceed the recovered amount, and the
        receivable returns to ACCRUED for the reversed part."""
        values = body_of(payload, ("amount", "reversal_kind",
                                   "idempotency_key", "bank_evidence_ref",
                                   "basis_ref"),
                         required=("amount", "reversal_kind",
                                   "idempotency_key"))
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数が必要です")
        if values.get("bank_evidence_ref"):
            _check_refs(values, {"bank_evidence_ref": "FILE_ID"})

        def operation(db):
            receivable = get(db, "owner_nonperiodic_receivables",
                             receivable_id, lock=True)
            prior = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS n FROM reversal_records
                   WHERE tenant_id=? AND receivable_id=?""",
                (TENANT_ID, receivable_id)).fetchone()["n"]
            if int(prior) + int(values["amount"]) > \
                    int(receivable["recovered_amount"]):
                invalid("逆向累計が回収済額を超えています（部分逆向の上限）")
            row_id = insert(db, actor, "reversal_records", dict(
                reversal_id=db.execute(
                    "SELECT COALESCE(MAX(reversal_id),0)+1 AS n FROM "
                    "reversal_records WHERE tenant_id=?",
                    (TENANT_ID,)).fetchone()["n"],
                reversal_of=receivable_id,
                reversal_kind=values["reversal_kind"],
                amount=values["amount"], receivable_id=receivable_id,
                idempotency_key=values["idempotency_key"],
                bank_evidence_ref=values.get("bank_evidence_ref"),
                basis_ref=values.get("basis_ref"),
                created_actor_type="USER"))
            recovered = int(receivable["recovered_amount"]) - \
                int(values["amount"])
            update(db, actor, "owner_nonperiodic_receivables", receivable,
                   dict(recovered_amount=recovered, status="ACCRUED"))
            audit105(db, actor, "g105.receivables.reverse",
                     "owner_nonperiodic_receivables", receivable_id,
                     ref=f"reversal:{row_id} amount:{values['amount']}")
            return {"reversal_id": row_id, "receivable_id": receivable_id,
                    "recovered_amount": recovered}

        return write(operation)

    @router.get("/receivables/{receivable_id}",
                dependencies=[Depends(g105_read)])
    def get_receivable(receivable_id: int):
        with connect() as db:
            return get(db, "owner_nonperiodic_receivables", receivable_id)

    @router.get("/succession-mappings/{row_id}",
                dependencies=[Depends(g105_read)])
    def get_succession(row_id: int):
        with connect() as db:
            return get(db, "succession_mappings", row_id)

    @router.get("/renewal-cases/{case_id}",
                dependencies=[Depends(g105_read)])
    def get_renewal_case(case_id: int):
        with connect() as db:
            return get(db, "renewal_cases", case_id)

    @router.get("/amendment-proposals/{row_id}",
                dependencies=[Depends(g105_read)])
    def get_proposal(row_id: int):
        with connect() as db:
            return get(db, "amendment_proposals", row_id)

    
    # =====================================================================
    # G1-05 B3: termination & settlement interface (spec sections 6 / 7.1 /
    # 7.3, PATCH-03-03 / 03-05 / 03-07 / 03-08, PATCH-04-04 handover).
    # =====================================================================
    B3_ITEM_KEYS = (
        "FINAL_SETTLEMENT", "RESIDUAL_RECEIVABLE", "ADVANCE_UNRECOVERED",
        "UNALLOCATED_RECEIPTS", "REMITTANCE_OBLIGATIONS",
        "SUPPLEMENTARY_OPEN", "SUBROGATION_PENDING", "EXPIRY_REPORT",
        "CONCLUSION_DUTIES", "DEPOSIT_SETTLEMENT", "GUARANTEE_CONTRACT",
        "BOOKS_RETENTION",
    )
    TRANSFER_WHITELIST = {
        "DEPOSIT_SETTLEMENT": "DEPOSIT_SHORTFALL_COLLECTION",
        "RESIDUAL_RECEIVABLE": "RESIDUAL_RECEIVABLE_COLLECTION",
    }
    TRANSFER_FORBIDDEN = {
        "REMITTANCE_OBLIGATIONS", "EXPIRY_REPORT", "CONCLUSION_DUTIES",
    }

    def b3_case_view(db, case):
        items = db.execute(
            """SELECT * FROM termination_case_items WHERE tenant_id=?
               AND case_id=? ORDER BY item_key""",
            (TENANT_ID, case["case_id"])).fetchall()
        view = dict(case)
        view["items"] = [dict(i) for i in items]
        view["overdue_items"] = [
            i["item_key"] for i in items
            if i["due_date"] is not None
            and str(i["due_date"]) < str(date.today())
            and i["item_status"] == "OPEN"]
        return view

    def b3_lock_subject_parent(db, subject_type, subject_id):
        table = ("management_contracts" if subject_type
                 == "MANAGEMENT_CONTRACT" else "leases")
        return get(db, table, subject_id, lock=True)

    def b3_candidate_current(db, candidate_id):
        return db.execute(
            """SELECT * FROM termination_candidates WHERE tenant_id=?
               AND candidate_id=? ORDER BY transition_seq DESC LIMIT 1""",
            (TENANT_ID, candidate_id)).fetchone()

    def b3_append_candidate(db, actor, *, candidate_id, case_id,
                            subject_type, subject_id, event_id,
                            candidate_kind, qualification, reason=None,
                            evidence_ref=None, confirmed_event_id=None,
                            candidate_end_date=None):
        current = b3_candidate_current(db, candidate_id)
        seq = int(current["transition_seq"]) + 1 if current else 1
        row_id = insert_append(db, actor, "termination_candidates", dict(
            candidate_id=candidate_id, transition_seq=seq,
            case_id=case_id, subject_type=subject_type,
            subject_id=subject_id, event_id=event_id,
            candidate_kind=candidate_kind, qualification=qualification,
            reason=reason, evidence_ref=evidence_ref,
            confirmed_event_id=confirmed_event_id,
            candidate_end_date=candidate_end_date,
            created_actor_type="USER"))
        return get(db, "termination_candidates", row_id)

    # -- spec 6.1: case process identity, merge / reopen / new process --
    @router.post("/termination-cases/open", status_code=201)
    def open_termination_case(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "subject_type", "subject_id", "scheduled_end_date",
            "source_event_id", "belongs_to_process_id",
        ), required=("subject_type", "subject_id"))
        if values["subject_type"] not in ("MANAGEMENT_CONTRACT", "LEASE"):
            invalid("subject_type が正しくありません")

        def operation(db):
            b3_lock_subject_parent(db, values["subject_type"],
                                   values["subject_id"])
            subject_type, subject_id = (values["subject_type"],
                                        values["subject_id"])
            belongs = values.get("belongs_to_process_id")
            if belongs is not None:
                old = db.execute(
                    """SELECT * FROM termination_cases WHERE tenant_id=?
                       AND case_id=? AND subject_type=? AND subject_id=?
                       FOR UPDATE""",
                    (TENANT_ID, belongs, subject_type, subject_id)
                ).fetchone()
                if old is None:
                    invalid("帰属先の旧過程 case が存在しません")
                history = _jload(old["reopen_history"], []) or []
                history.append({
                    "at": _now().isoformat(), "reason": "LATE_FACT",
                    "mode": "TRACKING_ONLY",
                    "source_event_id": values.get("source_event_id")})
                update(db, actor, "termination_cases", old, dict(
                    case_status=("POST_TASKS" if old["case_status"]
                                 == "CLOSED" else old["case_status"]),
                    tracking_only=1,
                    reopen_count=int(old["reopen_count"]) + 1,
                    reopen_history=json.dumps(history, ensure_ascii=False)))
                audit105(db, actor, "g105.b3.cases.reopen_tracking",
                         "termination_cases", old["id"],
                         ref=f"process:{belongs}")
                return b3_case_view(db, get(db, "termination_cases",
                                            old["id"]))
            active = db.execute(
                """SELECT * FROM termination_cases WHERE tenant_id=?
                   AND subject_type=? AND subject_id=?
                   AND case_status<>'CLOSED' AND tracking_only=0
                   ORDER BY id LIMIT 1 FOR UPDATE""",
                (TENANT_ID, subject_type, subject_id)).fetchone()
            if active is not None:
                audit105(db, actor, "g105.b3.cases.merge",
                         "termination_cases", active["id"],
                         ref=f"event:{values.get('source_event_id')}")
                return b3_case_view(db, active)
            prior = db.execute(
                """SELECT * FROM termination_cases WHERE tenant_id=?
                   AND subject_type=? AND subject_id=?
                   AND case_status='CLOSED' AND tracking_only=0
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, subject_type, subject_id)).fetchone()
            row_id = insert(db, actor, "termination_cases", dict(
                case_id=0, termination_process_id=None,
                subject_type=subject_type, subject_id=subject_id,
                contract_id=(subject_id if subject_type
                             == "MANAGEMENT_CONTRACT" else None),
                case_status="OPEN", tracking_only=0,
                prior_case_id=(prior["case_id"] if prior else None),
                scheduled_end_date=_pdate(
                    values.get("scheduled_end_date"), "scheduled_end_date"),
                created_actor_type="USER"))
            db.execute(
                """UPDATE termination_cases SET case_id=?,
                   termination_process_id=? WHERE tenant_id=? AND id=?""",
                (row_id, row_id, TENANT_ID, row_id))
            audit105(db, actor, "g105.b3.cases.open",
                     "termination_cases", row_id,
                     ref=f"prior:{prior['case_id'] if prior else None}")
            return b3_case_view(db, get(db, "termination_cases", row_id))

        return write(operation)

    @router.get("/termination-cases", dependencies=[Depends(g105_read)])
    def list_termination_cases(subject_type: str = None,
                               subject_id: int = None):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM termination_cases WHERE tenant_id=?
                   AND (? IS NULL OR subject_type=?)
                   AND (? IS NULL OR subject_id=?) ORDER BY id""",
                (TENANT_ID, subject_type, subject_type,
                 subject_id, subject_id)).fetchall()
            return [b3_case_view(db, r) for r in rows]

    @router.get("/termination-cases/{row_id}",
                dependencies=[Depends(g105_read)])
    def get_termination_case(row_id: int):
        with connect() as db:
            return b3_case_view(db, get(db, "termination_cases", row_id))

    # -- spec 6.1: fixed item rows, three-value applicability -----------
    @router.post("/termination-cases/{row_id}/items", status_code=201)
    def set_case_item(row_id: int, payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "item_key", "owner_user_id", "due_date", "applicability",
            "basis_ref", "unknown_reason", "next_check_date",
            "completion_ref",
        ), required=("item_key", "applicability"))
        if values["item_key"] not in B3_ITEM_KEYS:
            invalid("item_key が標準項目にありません")
        if values["applicability"] not in (
                "APPLICABLE", "NOT_APPLICABLE", "UNKNOWN"):
            invalid("applicability は三値のいずれかです")
        if values["applicability"] == "NOT_APPLICABLE" and \
                not values.get("basis_ref"):
            invalid("NOT_APPLICABLE は basis_ref（根拠）が必須です")
        if values["applicability"] == "UNKNOWN" and (
                not values.get("unknown_reason")
                or not values.get("next_check_date")):
            invalid("UNKNOWN は理由と次回確認日が必須です"
                    "（完了として扱いません）")

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            existing = db.execute(
                """SELECT * FROM termination_case_items WHERE tenant_id=?
                   AND case_id=? AND item_key=? FOR UPDATE""",
                (TENANT_ID, case["case_id"], values["item_key"])
            ).fetchone()
            if existing:
                history = (_jload(existing["correction_history"], [])
                           or [])
                history.append({
                    "at": _now().isoformat(),
                    "applicability": existing["applicability"],
                    "item_status": existing["item_status"]})
                update(db, actor, "termination_case_items", existing, dict(
                    owner_user_id=values.get("owner_user_id"),
                    due_date=_pdate(values.get("due_date"), "due_date"),
                    applicability=values["applicability"],
                    basis_ref=values.get("basis_ref"),
                    unknown_reason=values.get("unknown_reason"),
                    next_check_date=_pdate(values.get("next_check_date"),
                                           "next_check_date"),
                    completion_ref=values.get("completion_ref"),
                    correction_history=json.dumps(
                        history, ensure_ascii=False)))
                return get(db, "termination_case_items", existing["id"])
            new_id = insert(db, actor, "termination_case_items", dict(
                case_id=case["case_id"], item_key=values["item_key"],
                owner_user_id=values.get("owner_user_id"),
                due_date=_pdate(values.get("due_date"), "due_date"),
                applicability=values["applicability"],
                basis_ref=values.get("basis_ref"),
                unknown_reason=values.get("unknown_reason"),
                next_check_date=_pdate(values.get("next_check_date"),
                                       "next_check_date"),
                completion_ref=values.get("completion_ref"),
                item_status="OPEN",
                correction_history=json.dumps([], ensure_ascii=False),
                created_actor_type="USER"))
            return get(db, "termination_case_items", new_id)

        return write(operation)

    # -- spec 6.2: legal determinations ----------------------------------
    @router.post("/legal-determinations", status_code=201)
    def register_legal_determination(payload: dict,
                                     actor=Depends(manager)):
        values = body_of(payload, (
            "subject_type", "subject_id", "topic",
            "determination_status", "effective_date", "evidence_ref",
            "basis",
        ), required=("subject_type", "subject_id", "topic"))
        if values.get("determination_status") not in (
                None, "PENDING", "CONFIRMED_EFFECTIVE", "DISPUTED",
                "REJECTED"):
            invalid("determination_status が正しくありません")
        if values.get("evidence_ref"):
            _check_refs(values, {"evidence_ref": "FILE_ID"})

        def operation(db):
            row_id = insert(db, actor, "legal_determinations", dict(
                determination_id=0,
                subject_type=values["subject_type"],
                subject_id=values["subject_id"], topic=values["topic"],
                determination_status=values.get("determination_status")
                or "PENDING",
                effective_date=_pdate(values.get("effective_date"),
                                      "effective_date"),
                evidence_ref=values.get("evidence_ref"),
                basis=values.get("basis"),
                determined_by=actor.user_id, created_actor_type="USER"))
            db.execute(
                """UPDATE legal_determinations SET determination_id=?
                   WHERE tenant_id=? AND id=?""",
                (row_id, TENANT_ID, row_id))
            audit105(db, actor, "g105.b3.legal_determinations.register",
                     "legal_determinations", row_id)
            return get(db, "legal_determinations", row_id)

        return write(operation)

    @router.get("/legal-determinations",
                dependencies=[Depends(g105_read)])
    def list_legal_determinations(subject_type: str = None,
                                  subject_id: int = None):
        with connect() as db:
            return db.execute(
                """SELECT * FROM legal_determinations WHERE tenant_id=?
                   AND (? IS NULL OR subject_type=?)
                   AND (? IS NULL OR subject_id=?) ORDER BY id""",
                (TENANT_ID, subject_type, subject_type,
                 subject_id, subject_id)).fetchall()

    def b3_latest_determination(db, subject_type, subject_id, topic):
        return db.execute(
            """SELECT * FROM legal_determinations WHERE tenant_id=?
               AND subject_type=? AND subject_id=? AND topic=?
               ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, subject_type, subject_id, topic)).fetchone()

    # -- spec 6.2: candidates (qualification separation) ------------------
    @router.post("/termination-candidates", status_code=201)
    def register_candidate(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "case_id", "subject_type", "subject_id", "event_id",
            "candidate_kind", "reason", "evidence_ref",
        ), required=("subject_type", "subject_id", "candidate_kind"))

        def operation(db):
            row_id = insert_append(db, actor, "termination_candidates",
                                   dict(
                candidate_id=0, transition_seq=1,
                case_id=values.get("case_id"),
                subject_type=values["subject_type"],
                subject_id=values["subject_id"],
                event_id=values.get("event_id"),
                candidate_kind=values["candidate_kind"],
                qualification="CANDIDATE", reason=values.get("reason"),
                evidence_ref=values.get("evidence_ref"),
                created_actor_type="USER"))
            db.execute(
                """UPDATE termination_candidates SET candidate_id=?
                   WHERE tenant_id=? AND id=?""",
                (row_id, TENANT_ID, row_id))
            audit105(db, actor, "g105.b3.candidates.register",
                     "termination_candidates", row_id)
            return get(db, "termination_candidates", row_id)

        return write(operation)

    @router.get("/termination-candidates/{candidate_id}",
                dependencies=[Depends(g105_read)])
    def get_candidate(candidate_id: int):
        with connect() as db:
            current = b3_candidate_current(db, candidate_id)
            if current is None:
                raise HTTPException(404, "対象データが見つかりません")
            history = db.execute(
                """SELECT * FROM termination_candidates WHERE tenant_id=?
                   AND candidate_id=? ORDER BY transition_seq""",
                (TENANT_ID, candidate_id)).fetchall()
            view = dict(current)
            view["history"] = [dict(r) for r in history]
            view["counts_as_effective"] = (
                current["qualification"] == "CONFIRMED_EFFECTIVE")
            return view

    @router.post("/termination-candidates/{candidate_id}/confirm-effective")
    def confirm_candidate(candidate_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, (
            "effective_event_id", "determination_id", "reason",
        ), required=("effective_event_id",))

        def operation(db):
            current = b3_candidate_current(db, candidate_id)
            if current is None:
                raise HTTPException(404, "対象データが見つかりません")
            if current["qualification"] != "CANDIDATE":
                conflict("候補は既に確定済みです")
            event = get(db, "lifecycle_events",
                        values["effective_event_id"], lock=True)
            if event["event_kind"] != "TERMINATION_EFFECTIVE":
                invalid("昇格は TERMINATION_EFFECTIVE 登記時点でのみ"
                        "行います（確認記録必須）")
            if values.get("determination_id") is not None:
                det = get(db, "legal_determinations",
                          values["determination_id"])
                if det["determination_status"] != "CONFIRMED_EFFECTIVE":
                    conflict("legal_determinations が効果確認済では"
                             "ありません")
            row = b3_append_candidate(
                db, actor, candidate_id=candidate_id,
                case_id=current["case_id"],
                subject_type=current["subject_type"],
                subject_id=current["subject_id"],
                event_id=current["event_id"],
                candidate_kind=current["candidate_kind"],
                qualification="CONFIRMED_EFFECTIVE",
                reason=values.get("reason"),
                confirmed_event_id=values["effective_event_id"])
            audit105(db, actor, "g105.b3.candidates.confirm",
                     "termination_candidates", row["id"])
            return row

        return write(operation)

    @router.post("/termination-candidates/{candidate_id}/reject")
    def reject_candidate(candidate_id: int, payload: dict,
                         actor=Depends(manager)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            current = b3_candidate_current(db, candidate_id)
            if current is None:
                raise HTTPException(404, "対象データが見つかりません")
            if current["qualification"] != "CANDIDATE":
                conflict("候補は既に確定済みです")
            return b3_append_candidate(
                db, actor, candidate_id=candidate_id,
                case_id=current["case_id"],
                subject_type=current["subject_type"],
                subject_id=current["subject_id"],
                event_id=current["event_id"],
                candidate_kind=current["candidate_kind"],
                qualification="REJECTED", reason=values["reason"])

        return write(operation)

    # -- spec 6.2: unilateral notice three-stage dates --------------------
    @router.post("/termination-cases/{row_id}/notice-dates")
    def record_notice_dates(row_id: int, payload: dict,
                            actor=Depends(manager)):
        values = body_of(payload, (
            "requested_end_date", "candidate_end_date",
        ), required=("requested_end_date",))

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            update(db, actor, "termination_cases", case, dict(
                scheduled_end_date=_pdate(values["requested_end_date"],
                                          "requested_end_date")))
            if values.get("candidate_end_date"):
                candidate_date = _pdate(values["candidate_end_date"],
                                        "candidate_end_date")
                rows = db.execute(
                    """SELECT * FROM termination_candidates
                       WHERE tenant_id=? AND case_id=?
                       ORDER BY candidate_id, transition_seq""",
                    (TENANT_ID, case["case_id"])).fetchall()
                latest = {}
                for row in rows:
                    latest[int(row["candidate_id"])] = row
                target = None
                for row in latest.values():
                    if row["qualification"] == "CANDIDATE":
                        target = row
                        break
                if target is None and latest:
                    target = next(iter(latest.values()))
                if target is not None:
                    b3_append_candidate(
                        db, actor, candidate_id=target["candidate_id"],
                        case_id=case["case_id"],
                        subject_type=case["subject_type"],
                        subject_id=case["subject_id"],
                        event_id=target["event_id"],
                        candidate_kind=target["candidate_kind"],
                        qualification=target["qualification"],
                        reason=target["reason"],
                        evidence_ref=target["evidence_ref"],
                        confirmed_event_id=target["confirmed_event_id"],
                        candidate_end_date=candidate_date)
                else:
                    new_row = insert_append(
                        db, actor, "termination_candidates", dict(
                            candidate_id=0, transition_seq=1,
                            case_id=case["case_id"],
                            subject_type=case["subject_type"],
                            subject_id=case["subject_id"], event_id=None,
                            candidate_kind="UNILATERAL_NOTICE",
                            qualification="CANDIDATE",
                            reason="notice flow candidate end date",
                            evidence_ref=None, confirmed_event_id=None,
                            candidate_end_date=candidate_date,
                            created_actor_type="USER"))
                    db.execute(
                        """UPDATE termination_candidates
                           SET candidate_id=? WHERE tenant_id=? AND id=?""",
                        (new_row, TENANT_ID, new_row))
            fresh = get(db, "termination_cases", row_id)
            fresh["notice_requested_end_date"] = \
                values["requested_end_date"]
            fresh["notice_candidate_end_date"] = \
                values.get("candidate_end_date")
            fresh["confirmed_effective_end_date"] = \
                fresh["legal_end_date"]
            audit105(db, actor, "g105.b3.cases.notice_dates",
                     "termination_cases", row_id)
            return fresh

        return write(operation)

    @router.post("/termination-cases/{row_id}/confirm-effective-date")
    def confirm_effective_date(row_id: int, payload: dict,
                               actor=Depends(manager)):
        values = body_of(payload, (
            "confirmed_end_date", "notice_period_satisfied",
            "recorded_by_manager",
        ), required=("confirmed_end_date", "notice_period_satisfied"))

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            if not values["notice_period_satisfied"]:
                conflict("予告期間充足の確認（担当者記録＋manager 確認）"
                         "がないため有効終了日は確定できません")
            update(db, actor, "termination_cases", case, dict(
                legal_end_date=_pdate(values["confirmed_end_date"],
                                      "confirmed_end_date")))
            audit105(db, actor, "g105.b3.cases.confirm_effective_date",
                     "termination_cases", row_id)
            return get(db, "termination_cases", row_id)

        return write(operation)

    # -- spec 6.2: effect-occurrence task (section 4.2 commit protocol) ---
    @router.post("/termination-cases/{row_id}/effect-task/run")
    def run_effect_task(row_id: int, payload: dict,
                        actor=Depends(manager)):
        values = body_of(payload, (
            "agreed_event_id", "planned_version_marker",
            "move_out_completed", "recontract_handover", "move_out_date",
        ), required=("agreed_event_id",))

        def operation(db):
            case = get(db, "termination_cases", row_id)
            parent = b3_lock_subject_parent(db, case["subject_type"],
                                            case["subject_id"])
            case = get(db, "termination_cases", row_id, lock=True)
            agreed = get(db, "lifecycle_events",
                         values["agreed_event_id"], lock=True)
            if agreed["event_kind"] != "TERMINATION_AGREED":
                invalid("根拠は TERMINATION_AGREED でなければなりません")
            agreed_payload = _jload(agreed["payload"], {}) or {}
            queue = {"queued_for_confirmation": True, "case_id": row_id}

            def queued(reason):
                queue["reason"] = reason
                audit105(db, actor, "g105.b3.effect_task.queued",
                         "termination_cases", row_id, ref=reason)
                return queue

            cancel_rows = db.execute(
                """SELECT * FROM lifecycle_events
                   WHERE tenant_id=? AND subject_type=? AND subject_id=?
                     AND event_kind='TERMINATION_CANCELLED'""",
                (TENANT_ID, case["subject_type"], case["subject_id"])
            ).fetchall()
            cancelled = any(
                int(r["root_event_id"]) == int(agreed["root_event_id"])
                or int((_jload(r["payload"], {}) or {}).get(
                    "cancels_event_id") or 0) == int(agreed["id"])
                for r in cancel_rows)
            if cancelled:
                return queued("TERMINATION_CANCELLED_EXISTS")
            marker = values.get("planned_version_marker")
            if marker is not None and str(
                    agreed_payload.get("version_marker")) != str(marker):
                return queued("PLANNED_VERSION_MISMATCH")
            det = b3_latest_determination(db, case["subject_type"],
                                          case["subject_id"],
                                          "TERMINATION_EFFECT")
            if det is not None and det["determination_status"] in (
                    "PENDING", "DISPUTED"):
                return queued("LEGAL_DETERMINATION_UNCONFIRMED")
            if agreed_payload.get("statutory_cause"):
                if det is None or det["determination_status"] != \
                        "CONFIRMED_EFFECTIVE":
                    return queued("STATUTORY_CAUSE_NOT_CONFIRMED")
            existing = db.execute(
                """SELECT * FROM lifecycle_events WHERE tenant_id=?
                   AND root_event_id=? AND
                   event_kind='TERMINATION_EFFECTIVE' LIMIT 1""",
                (TENANT_ID, agreed["root_event_id"])).fetchone()
            if existing is not None:
                return {"queued_for_confirmation": False,
                        "effective_event_id": existing["id"],
                        "idempotent_replay": True}
            head = current_head(db, agreed["root_event_id"])
            if head is None or int(head["id"]) != int(agreed["id"]):
                return queued("AGREED_NOT_CHAIN_HEAD")
            effective_date = agreed_payload.get("effective_end_date")
            eff_id = insert(db, actor, "lifecycle_events", dict(
                subject_type=case["subject_type"],
                subject_id=case["subject_id"],
                event_kind="TERMINATION_EFFECTIVE",
                fact_at=None,
                fact_date=_pdate(effective_date, "effective_end_date"),
                fact_precision="DATE", source="MANUAL",
                source_ref=f"effect-task:case:{row_id}",
                request_key=f"B3-EFFECT-{agreed['root_event_id']}",
                agreement_at=agreed["agreement_at"],
                agreement_date=agreed["agreement_date"],
                agreement_precision=agreed["agreement_precision"],
                agreeing_parties=agreed["agreeing_parties"],
                agreement_evidence_ref=agreed["agreement_evidence_ref"],
                final_content_hash=agreed["final_content_hash"],
                terms_version_id=agreed["terms_version_id"],
                equivalence_evidence=None,
                payload=json.dumps({
                    "effective_end_date": effective_date,
                    "end_kind": agreed_payload.get("end_kind", "AGREED"),
                    "case_id": case["case_id"]}, ensure_ascii=False),
                evidence_file_id=None,
                supersedes_event_id=None,
                root_event_id=agreed["root_event_id"],
                confirmation_status="CONFIRMED",
                confirmed_by=actor.user_id, confirmed_at=_now(),
                confirmation_evidence_ref=None,
                recorded_by=actor.user_id, recorded_actor_type="USER",
                initiated_by=actor.user_id, duplicate_of_event_id=None,
                created_actor_type="USER"))
            if case["subject_type"] == "MANAGEMENT_CONTRACT":
                branch = "ENDED_TRANSITION_AVAILABLE"
            elif values.get("move_out_completed") or \
                    values.get("recontract_handover"):
                branch = "ENDED_READY"
            else:
                branch = "LEGAL_END_ONLY"
            updates = dict(legal_end_date=_pdate(effective_date,
                                                "effective_end_date"))
            if values.get("move_out_date"):
                updates["actual_move_out_date"] = _pdate(
                    values["move_out_date"], "move_out_date")
            update(db, actor, "termination_cases", case, updates)
            audit105(db, actor, "g105.b3.effect_task.run",
                     "termination_cases", row_id,
                     ref=f"effective_event:{eff_id} branch:{branch}")
            return {"queued_for_confirmation": False,
                    "effective_event_id": eff_id, "branch": branch,
                    "contract_status": parent["status"]}

        return write(operation)

    # -- spec 6.4: checklist generation + reference-rule evaluation -------
    @router.post("/termination-cases/{row_id}/generate-checklist",
                 status_code=201)
    def generate_checklist(row_id: int, payload: dict,
                           actor=Depends(manager)):
        body_of(payload, ())

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            if case["subject_type"] == "MANAGEMENT_CONTRACT":
                contract = get(db, "management_contracts",
                               case["subject_id"])
                if contract["status"] != "ENDED":
                    conflict("チェックリストは ENDED 遷移時に生成します")
            created = 0
            for key in B3_ITEM_KEYS:
                existing = db.execute(
                    """SELECT id FROM termination_case_items
                       WHERE tenant_id=? AND case_id=? AND item_key=?""",
                    (TENANT_ID, case["case_id"], key)).fetchone()
                if existing:
                    continue
                insert(db, actor, "termination_case_items", dict(
                    case_id=case["case_id"], item_key=key,
                    applicability="UNKNOWN",
                    unknown_reason="参照規則の材料が未確定です",
                    next_check_date=date.today().isoformat(),
                    item_status="OPEN",
                    correction_history=json.dumps([], ensure_ascii=False),
                    created_actor_type="USER"))
                created += 1
            if case["case_status"] != "POST_TASKS":
                update(db, actor, "termination_cases", case,
                       dict(case_status="POST_TASKS"))
            audit105(db, actor, "g105.b3.cases.generate_checklist",
                     "termination_cases", row_id,
                     note=f"created={created}")
            return b3_case_view(db, get(db, "termination_cases", row_id))

        return write(operation)

    def b3_chain_terminal(db, obligation):
        """Spec 6.4 chain-terminal judgement (C-4 early implementation):
        a SUCCESSION_REPLACED obligation is judged by the terminal
        obligation of its successor chain -- walked via the
        predecessor links across SUPPLEMENTARY settlement rows -- and
        by the terminal's real unpaid remainder."""
        seen = set()
        current = obligation
        while current["status"] == "SUCCESSION_REPLACED":
            if int(current["id"]) in seen:
                return current, None
            seen.add(int(current["id"]))
            nxt = db.execute(
                """SELECT * FROM remittance_obligations WHERE tenant_id=?
                   AND predecessor_obligation_id=? LIMIT 1""",
                (TENANT_ID, current["id"])).fetchone()
            if nxt is None:
                return current, None
            current = nxt
        if current["status"] == "CONFIRMED":
            return current, 0
        if current["status"] == "CANCELLED":
            if current["debit_evidence_status"] == "DEBT_EXTINGUISHED":
                return current, 0
            return current, int(current["amount"])
        return current, int(current["amount"])

    def b3_final_predicate(db, case):
        """Spec 6.4 FINAL_SETTLEMENT predicates (A)/(B) over the real
        snapshot fields (PATCH-03-07); the snapshot is never rebound --
        (B) is identity-correction record + supplementary difference
        completion only."""
        contract_id = case["contract_id"] or (
            case["subject_id"] if case["subject_type"]
            == "MANAGEMENT_CONTRACT" else None)
        if contract_id is None or case["legal_end_date"] is None:
            return False, "NO_FINAL_CANDIDATE"
        month = str(case["legal_end_date"])[:7] + "-01"
        finals = db.execute(
            """SELECT * FROM owner_settlements WHERE tenant_id=?
               AND management_contract_id=? AND settlement_kind='FINAL'
               AND status='FINALIZED' AND settlement_month=?
               AND original_settlement_id IS NULL""",
            (TENANT_ID, contract_id, month)).fetchall()
        if len(finals) != 1:
            return False, "NO_FINAL_CANDIDATE"
        fin = finals[0]
        record0 = db.execute(
            """SELECT * FROM identity_correction_records
               WHERE tenant_id=? AND settlement_id=?
                 AND status='CONFIRMED'
               ORDER BY correction_seq DESC LIMIT 1""",
            (TENANT_ID, fin["id"])).fetchone()
        event_id = fin["end_event_id"] or (
            record0["new_end_event_id"] if record0 else None)
        if not event_id:
            return False, "NO_FINAL_CANDIDATE"
        pending = db.execute(
            """SELECT COUNT(*) AS n FROM lifecycle_events
               WHERE tenant_id=? AND root_event_id=?
                 AND confirmation_status='PENDING_CONFIRMATION'""",
            (TENANT_ID, event_id)).fetchone()["n"]
        if pending:
            return False, "CORRECTION_PENDING"
        head = current_head(db, event_id)
        head_payload = (_jload(head["payload"], {}) or {}) \
            if head is not None else {}
        if head is not None and \
                int(fin["end_event_head_id"] or 0) == int(head["id"]) \
                and int(fin["terms_version_id"] or 0) == \
                int(head["terms_version_id"] or 0) \
                and str(fin["effective_end_date"]) == \
                str(case["legal_end_date"]) \
                and str(head_payload.get("effective_end_date")) == \
                str(case["legal_end_date"]):
            return True, "A"
        record = db.execute(
            """SELECT * FROM identity_correction_records
               WHERE tenant_id=? AND settlement_id=?
                 AND status='CONFIRMED'
               ORDER BY correction_seq DESC LIMIT 1""",
            (TENANT_ID, fin["id"])).fetchone()
        if record is None:
            return False, "SNAPSHOT_MISMATCH"
        supps = db.execute(
            """SELECT * FROM owner_settlements WHERE tenant_id=?
               AND original_settlement_id=? AND
               settlement_kind='SUPPLEMENTARY' AND status='FINALIZED'""",
            (TENANT_ID, fin["id"])).fetchall()
        if not supps:
            return False, "DIFFERENCE_NOT_COMPLETED"
        for supp in supps:
            for obl in db.execute(
                    """SELECT * FROM remittance_obligations
                       WHERE tenant_id=? AND settlement_id=?""",
                    (TENANT_ID, supp["id"])).fetchall():
                terminal, remainder = b3_chain_terminal(db, obl)
                if terminal["status"] == "CONFIRMED":
                    continue
                if terminal["status"] == "CANCELLED" and remainder == 0:
                    continue
                return False, "DIFFERENCE_OBLIGATION_OPEN"
        return True, "B"

    def b3_evaluate_item(db, case, item):
        key = item["item_key"]
        if item["applicability"] == "NOT_APPLICABLE":
            return True, "NOT_APPLICABLE"
        if item["applicability"] == "UNKNOWN":
            return False, "UNKNOWN_NOT_COMPLETE"
        if key == "FINAL_SETTLEMENT":
            return b3_final_predicate(db, case)
        if key == "REMITTANCE_OBLIGATIONS":
            contract_id = case["contract_id"] or case["subject_id"]
            obligations = db.execute(
                """SELECT ro.* FROM remittance_obligations ro
                   JOIN owner_settlements s ON s.tenant_id=ro.tenant_id
                     AND s.id=ro.settlement_id
                   WHERE ro.tenant_id=? AND s.management_contract_id=?""",
                (TENANT_ID, contract_id)).fetchall()
            for obl in obligations:
                terminal, remainder = b3_chain_terminal(db, obl)
                if terminal["status"] == "CONFIRMED":
                    continue
                if terminal["status"] == "CANCELLED" and remainder == 0:
                    continue
                return False, f"OBLIGATION_OPEN:{terminal['id']}"
            return True, "ALL_TERMINAL_COMPLETE"
        if key == "SUPPLEMENTARY_OPEN":
            contract_id = case["contract_id"] or case["subject_id"]
            open_supp = db.execute(
                """SELECT COUNT(*) AS n FROM owner_settlements
                   WHERE tenant_id=? AND management_contract_id=?
                     AND settlement_kind='SUPPLEMENTARY'
                     AND status<>'FINALIZED'""",
                (TENANT_ID, contract_id)).fetchone()["n"]
            return (open_supp == 0), "SUPPLEMENTARY_STATE"
        if item["completion_ref"]:
            return True, "REFERENCE_MATERIAL_RECORDED"
        return False, "REFERENCE_MATERIAL_MISSING"

    @router.post("/termination-cases/{row_id}/evaluate")
    def evaluate_case(row_id: int, payload: dict, actor=Depends(manager)):
        body_of(payload, ())

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            items = db.execute(
                """SELECT * FROM termination_case_items WHERE tenant_id=?
                   AND case_id=? ORDER BY item_key FOR UPDATE""",
                (TENANT_ID, case["case_id"])).fetchall()
            results = {}
            for item in items:
                if item["item_status"] == "TRANSFERRED":
                    results[item["item_key"]] = "TRANSFERRED"
                    continue
                complete, detail = b3_evaluate_item(db, case, item)
                results[item["item_key"]] = detail
                new_status = "COMPLETED" if complete else "OPEN"
                if item["item_status"] != new_status:
                    update(db, actor, "termination_case_items", item,
                           dict(item_status=new_status))
            audit105(db, actor, "g105.b3.cases.evaluate",
                     "termination_cases", row_id)
            view = b3_case_view(db, get(db, "termination_cases", row_id))
            view["evaluation"] = results
            return view

        return write(operation)

    @router.post("/termination-cases/{row_id}/items/{item_key}/manual-complete")
    def manual_complete_item(row_id: int, item_key: str, payload: dict,
                             actor=Depends(manager)):
        invalid("チェックリスト項目は参照規則でのみ完了します"
                "（手動チェックで完了にはできません）")

    # -- spec 6.4: responsibility transfers (whitelist only) --------------
    @router.post("/responsibility-transfers", status_code=201)
    def register_transfer(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "case_row_id", "item_key", "target_ref", "amount",
        ), required=("case_row_id", "item_key", "target_ref"))

        def operation(db):
            case = get(db, "termination_cases", values["case_row_id"],
                       lock=True)
            item = db.execute(
                """SELECT * FROM termination_case_items WHERE tenant_id=?
                   AND case_id=? AND item_key=? FOR UPDATE""",
                (TENANT_ID, case["case_id"], values["item_key"])
            ).fetchone()
            if item is None:
                invalid("移転対象の項目が case に存在しません")
            if values["item_key"] in TRANSFER_FORBIDDEN:
                conflict("送金義務の未完・法定義務の未完は責任移転では"
                         "閉鎖できません（白名单外）")
            if values["item_key"] not in TRANSFER_WHITELIST:
                conflict("責任移転の白名单項目ではありません"
                         "（金銭債権の追跡に帰着する項目のみ）")
            if item["item_status"] == "COMPLETED":
                conflict("完了済み項目は移転対象ではありません")
            target = db.execute(
                """SELECT COUNT(*) AS n FROM reconciliation_records
                   WHERE tenant_id=? AND recon_key=?""",
                (TENANT_ID, values["target_ref"])).fetchone()["n"]
            if not target:
                invalid("移転先の追跡対象が実在しません"
                        "（具体的な case／担当キューへの参照が必須）")
            row_id = insert_append(db, actor, "responsibility_transfers",
                                   dict(
                transfer_id=0, case_id=case["case_id"],
                item_key=values["item_key"],
                transfer_kind=TRANSFER_WHITELIST[values["item_key"]],
                target_ref=values["target_ref"],
                amount=values.get("amount"),
                status="PENDING_ACCEPTANCE",
                created_actor_type="USER"))
            db.execute(
                """UPDATE responsibility_transfers SET transfer_id=?
                   WHERE tenant_id=? AND id=?""",
                (row_id, TENANT_ID, row_id))
            audit105(db, actor, "g105.b3.transfers.register",
                     "responsibility_transfers", row_id)
            return get(db, "responsibility_transfers", row_id)

        return write(operation)

    @router.post("/responsibility-transfers/{row_id}/accept")
    def accept_transfer(row_id: int, payload: dict,
                        actor=Depends(executive)):
        values = body_of(payload, ("acceptance_ref",),
                         required=("acceptance_ref",))

        def operation(db):
            transfer = get(db, "responsibility_transfers", row_id,
                           lock=True)
            if transfer["status"] != "PENDING_ACCEPTANCE":
                conflict("受入確認は PENDING_ACCEPTANCE の移転にのみ"
                         "行います")
            update(db, actor, "responsibility_transfers", transfer, dict(
                status="ACCEPTED", accepted_by=actor.user_id,
                acceptance_ref=values["acceptance_ref"]))
            item = db.execute(
                """SELECT * FROM termination_case_items WHERE tenant_id=?
                   AND case_id=? AND item_key=? FOR UPDATE""",
                (TENANT_ID, transfer["case_id"], transfer["item_key"])
            ).fetchone()
            if item is not None:
                update(db, actor, "termination_case_items", item, dict(
                    item_status="TRANSFERRED", transfer_id=row_id))
            audit105(db, actor, "g105.b3.transfers.accept",
                     "responsibility_transfers", row_id)
            return get(db, "responsibility_transfers", row_id)

        return write(operation)

    @router.post("/termination-cases/{row_id}/close")
    def close_case(row_id: int, payload: dict, actor=Depends(manager)):
        body_of(payload, ())

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            items = db.execute(
                """SELECT * FROM termination_case_items WHERE tenant_id=?
                   AND case_id=? FOR UPDATE""",
                (TENANT_ID, case["case_id"])).fetchall()
            for item in items:
                if item["item_status"] == "TRANSFERRED":
                    transfer = get(db, "responsibility_transfers",
                                   item["transfer_id"])
                    if transfer["status"] != "ACCEPTED":
                        conflict("受入確認のない責任移転では閉鎖でき"
                                 "ません")
                    continue
                complete, detail = b3_evaluate_item(db, case, item)
                if not complete:
                    conflict(f"未完項目 {item['item_key']} があるため"
                             f"閉鎖できません（{detail}）")
            history = _jload(case["reopen_history"], []) or []
            history.append({"at": _now().isoformat(), "reason": "CLOSED"})
            update(db, actor, "termination_cases", case, dict(
                case_status="CLOSED",
                reopen_history=json.dumps(history, ensure_ascii=False)))
            audit105(db, actor, "g105.b3.cases.close",
                     "termination_cases", row_id)
            return get(db, "termination_cases", row_id)

        return write(operation)

    @router.post("/termination-cases/{row_id}/post-task-fact")
    def post_task_fact(row_id: int, payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("fact_ref", "reason"),
                         required=("fact_ref",))

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            if case["case_status"] == "CLOSED":
                history = _jload(case["reopen_history"], []) or []
                history.append({
                    "at": _now().isoformat(), "reason": "POST_TASKS",
                    "fact_ref": values["fact_ref"],
                    "detail": values.get("reason")})
                update(db, actor, "termination_cases", case, dict(
                    case_status="POST_TASKS",
                    reopen_count=int(case["reopen_count"]) + 1,
                    reopen_history=json.dumps(
                        history, ensure_ascii=False)))
                audit105(db, actor, "g105.b3.cases.post_tasks_reopen",
                         "termination_cases", row_id,
                         ref=values["fact_ref"])
            return get(db, "termination_cases", row_id)

        return write(operation)

    # -- spec 6.5: correction intake + hold (same transaction) ------------
    @router.post("/termination-cases/{row_id}/correction-intake", status_code=201)
    def correction_intake(row_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, (
            "correction_event_id", "settlement_ids", "reason",
        ), required=("correction_event_id",))

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            event = get(db, "lifecycle_events",
                        values["correction_event_id"], lock=True)
            if event["supersedes_event_id"] is None:
                invalid("更正受理は更正イベント（supersedes を持つ行）"
                        "でのみ行います")
            root_id = event["root_event_id"]
            contract_id = case["contract_id"] or case["subject_id"]
            targets = [("EVENT_ROOT", root_id), ("CONTRACT", contract_id)]
            settlement_ids = values.get("settlement_ids") or []
            for sid in settlement_ids:
                get(db, "owner_settlements", int(sid))
                targets.append(("SETTLEMENT", int(sid)))
            for target_type, target_id in targets:
                guard = lock_block_guard(db, actor, target_type,
                                         target_id)
                db.execute(
                    """UPDATE block_registry SET is_blocked=1,
                       block_reason='CORRECTION_PENDING', set_by=?,
                       set_at=UTC_TIMESTAMP(6), set_reason=?
                       WHERE tenant_id=? AND id=?""",
                    (actor.user_id, values.get("reason")
                     or "終了事実の更正受理（§6.5）",
                     TENANT_ID, guard["id"]))
            impacts = db.execute(
                """SELECT id, settlement_kind, status FROM
                   owner_settlements WHERE tenant_id=?
                     AND management_contract_id=?""",
                (TENANT_ID, contract_id)).fetchall()
            impact_list = [{
                "kind": "SETTLEMENT", "id": r["id"],
                "settlement_kind": r["settlement_kind"],
                "status": r["status"], "disposition": "CORRECTION_HOLD"}
                for r in impacts]
            for sid in settlement_ids:
                impact_list.append({
                    "kind": "MANUAL_ADJUDICATION_QUEUE",
                    "settlement_id": int(sid),
                    "disposition": "PENDING_ADJUDICATION",
                    "note": "外部支払済期間に触れる効果は人手裁決キュー"
                            "（§6.5／§7.1 (d)）。裁決まで「更正中」表示"})
            audit105(db, actor, "g105.b3.correction_intake",
                     "termination_cases", row_id,
                     ref=f"root:{root_id} targets:{len(targets)}")
            return {"case_id": row_id, "hold_active": True,
                    "targets": [{"target_type": t, "target_id": i}
                                for t, i in targets],
                    "impact_list": impact_list}

        return write(operation)

    @router.post("/termination-cases/{row_id}/correction-release")
    def correction_release(row_id: int, payload: dict,
                           actor=Depends(executive)):
        values = body_of(payload, (
            "domain", "root_event_id", "release_reason_code",
            "settlement_id",
        ), required=("domain", "root_event_id", "release_reason_code"))
        if values["release_reason_code"] not in (
                "NEW_FACT_CONFIRMED", "CORRECTION_REJECTED"):
            invalid("解除は理由別記録が必須です（(i) 新事実確定＋再突合"
                    "完了／(ii) 更正拒否・撤回＋旧事実継続確認）")
        if values["domain"] not in ("EVENT_ROOT", "CONTRACT",
                                    "SETTLEMENT"):
            invalid("domain が正しくありません")

        def operation(db):
            case = get(db, "termination_cases", row_id, lock=True)
            contract_id = case["contract_id"] or case["subject_id"]
            if values["domain"] == "EVENT_ROOT":
                target_id = values["root_event_id"]
            elif values["domain"] == "SETTLEMENT":
                target_id = values.get("settlement_id") or contract_id
            else:
                target_id = contract_id
            guard = lock_block_guard(db, actor, values["domain"],
                                     int(target_id))
            db.execute(
                """UPDATE block_registry SET is_blocked=0, released_by=?,
                   released_at=UTC_TIMESTAMP(6), release_reason_code=?,
                   release_reason=? WHERE tenant_id=? AND id=?""",
                (actor.user_id, values["release_reason_code"],
                 "ドメイン別解除＋派生再計算による復元（§6.5）",
                 TENANT_ID, guard["id"]))
            derived = {}
            if case["legal_end_date"] is not None:
                ok, detail = b3_final_predicate(db, case)
                derived["final_settlement"] = detail if not ok else "OK"
            audit105(db, actor, "g105.b3.correction_release",
                     "termination_cases", row_id,
                     ref=f"domain:{values['domain']}")
            return {"case_id": row_id, "domain": values["domain"],
                    "released": True, "derived_state": derived}

        return write(operation)

    # -- PATCH-03-07: FINAL generation entrance ---------------------------
    @router.post("/settlements/generate-final", status_code=201)
    def generate_final_settlement(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "settlement_id", "end_event_ref", "terms_version_id",
        ), required=("settlement_id", "end_event_ref",
                     "terms_version_id"))

        def operation(db):
            settlement = get(db, "owner_settlements",
                             values["settlement_id"], lock=True)
            assert_not_revoked105(db, "management_contracts",
                                  settlement["management_contract_id"])
            assert_not_blocked(db, actor, "SETTLEMENT", settlement["id"])
            assert_not_blocked(db, actor, "CONTRACT",
                               settlement["management_contract_id"])
            event = get(db, "lifecycle_events", values["end_event_ref"],
                        lock=True)
            if event["event_kind"] != "TERMINATION_EFFECTIVE":
                invalid("end_event_ref は TERMINATION_EFFECTIVE でなけ"
                        "ればなりません（root の無い FINAL は生成不可）")
            head = current_head(db, event["root_event_id"])
            if head is None or int(head["id"]) != int(event["id"]):
                conflict("終了事実が当該時点で有効なチェーン先頭では"
                         "ありません")
            if int(event["subject_id"]) != int(
                    settlement["management_contract_id"]) or \
                    event["subject_type"] != "MANAGEMENT_CONTRACT":
                invalid("終了事実が当該精算の契约に所属していません")
            if int(values["terms_version_id"]) != int(
                    event["terms_version_id"] or 0):
                conflict("terms_version_id が計算に用いた版本と一致し"
                         "ません")
            payload_body = _jload(event["payload"], {}) or {}
            effective = payload_body.get("effective_end_date")
            if not effective:
                invalid("終了事実に effective_end_date がありません")
            if settlement["settlement_kind"] == "FINAL":
                conflict("既に FINAL です（種別更正は PATCH-03-03 経路）")
            update(db, actor, "owner_settlements", settlement, dict(
                settlement_kind="FINAL",
                end_event_id=event["root_event_id"],
                end_event_head_id=event["id"],
                effective_end_date=_pdate(effective,
                                          "effective_end_date"),
                terms_version_id=values["terms_version_id"]))
            audit105(db, actor, "g105.b3.settlements.generate_final",
                     "owner_settlements", settlement["id"],
                     ref=f"root:{event['root_event_id']}")
            return get(db, "owner_settlements", settlement["id"])

        return write(operation)

    # -- PATCH-03-03: kind correction (identity preserved), FINAL
    # two-stage form (F-B3-O1, spec 15): hq_finance DRAFTS the
    # correction record (the settlement row itself is untouched) and
    # an executive other than the drafter CONFIRMS it; the branch
    # effect applies only at confirmation. --------------------------
    hq_finance_only = require_roles("hq_finance")

    def b3_kind_branch(db, settlement, *, period_reopen_authorized):
        if settlement["status"] == "CLOSED" and not \
                period_reopen_authorized:
            return "CLOSED_IDENTITY_ONLY"
        if settlement["settlement_kind"] in ("REGULAR", "FINAL") and \
                settlement["status"] == "FINALIZED":
            other = db.execute(
                """SELECT COUNT(*) AS n FROM owner_settlements
                   WHERE tenant_id=? AND management_contract_id=?
                     AND settlement_month=? AND
                     settlement_kind='FINAL' AND id<>?
                     AND original_settlement_id IS NULL""",
                (TENANT_ID, settlement["management_contract_id"],
                 settlement["settlement_month"],
                 settlement["id"])).fetchone()["n"]
            if other:
                conflict("当月に FINAL が他に存在します"
                         "（同一事務校験）")
            return "B_FINALIZED"
        invalid("種別更正の対象分支ではありません"
                "（REGULAR FINALIZED 済又は CLOSED）")

    @router.post("/settlements/{settlement_id}/kind-correction")
    def draft_settlement_kind_correction(settlement_id: int,
                                         payload: dict,
                                         actor=Depends(hq_finance_only)):
        values = body_of(payload, (
            "new_end_event_id", "basis", "period_reopen_authorized",
        ), required=("new_end_event_id", "basis"))

        def operation(db):
            settlement = get(db, "owner_settlements", settlement_id,
                             lock=True)
            event = get(db, "lifecycle_events",
                        values["new_end_event_id"], lock=True)
            head = current_head(db, event["root_event_id"])
            branch = b3_kind_branch(
                db, settlement,
                period_reopen_authorized=bool(
                    values.get("period_reopen_authorized")))
            open_draft = db.execute(
                """SELECT id FROM identity_correction_records
                   WHERE tenant_id=? AND settlement_id=?
                     AND status='DRAFT'""",
                (TENANT_ID, settlement_id)).fetchone()
            if open_draft is not None:
                conflict("未確定の身份更正起票が既に存在します")
            seq_row = db.execute(
                """SELECT COALESCE(MAX(correction_seq),0)+1 AS seq
                   FROM identity_correction_records WHERE tenant_id=?
                     AND settlement_id=?""",
                (TENANT_ID, settlement_id)).fetchone()
            row_id = insert_append(db, actor,
                                   "identity_correction_records", dict(
                settlement_id=settlement_id,
                correction_seq=int(seq_row["seq"]),
                new_end_event_id=event["id"],
                new_end_event_head_id=(head["id"] if head else None),
                chain_head_event_id=(head["id"] if head else None),
                previous_kind=settlement["settlement_kind"],
                new_kind="FINAL", basis=values["basis"],
                status="DRAFT", approved_by=None,
                created_actor_type="USER"))
            audit105(db, actor,
                     "g105.b3.settlements.kind_correction_draft",
                     "owner_settlements", settlement_id,
                     ref=f"branch:{branch} record:{row_id}")
            return {"settlement_id": settlement_id,
                    "branch_preview": branch,
                    "correction_record_id": row_id,
                    "correction_seq": int(seq_row["seq"]),
                    "status": "DRAFT", "snapshot_rebound": False}

        return write(operation)

    @router.post("/settlements/{settlement_id}/kind-correction/"
                 "{record_id}/confirm")
    def confirm_settlement_kind_correction(settlement_id: int,
                                           record_id: int,
                                           payload: dict,
                                           actor=Depends(executive)):
        body_of(payload, ())

        def operation(db):
            record = get(db, "identity_correction_records", record_id,
                         lock=True)
            if int(record["settlement_id"]) != int(settlement_id):
                raise HTTPException(404, "対象データが見つかりません")
            if record["status"] != "DRAFT":
                conflict("身份更正記録は起票状態ではありません")
            if int(record["created_by"] or 0) == int(actor.user_id):
                reject_audit(
                    actor,
                    "g105.b3.settlements.kind_correction_confirm",
                    "identity_correction_records", record_id,
                    "DRAFTER_CANNOT_CONFIRM")
                raise HTTPException(
                    403, "身份更正記録の確定は起票者以外が行わなければ"
                         "なりません（§15）")
            settlement = get(db, "owner_settlements", settlement_id,
                             lock=True)
            branch = b3_kind_branch(db, settlement,
                                    period_reopen_authorized=False)
            if branch == "B_FINALIZED":
                update(db, actor, "owner_settlements", settlement,
                       dict(settlement_kind="FINAL"))
            update(db, actor, "identity_correction_records", record,
                   dict(status="CONFIRMED", approved_by=actor.user_id,
                        confirmed_by=actor.user_id,
                        confirmed_at=_now()))
            audit105(db, actor,
                     "g105.b3.settlements.kind_correction_confirm",
                     "owner_settlements", settlement_id,
                     ref=f"branch:{branch} record:{record_id}")
            return {"settlement_id": settlement_id, "branch": branch,
                    "correction_record_id": record_id,
                    "correction_seq": int(record["correction_seq"]),
                    "status": "CONFIRMED", "snapshot_rebound": False,
                    "settlement": get(db, "owner_settlements",
                                      settlement_id)}

        return write(operation)

    @router.get("/settlements/{settlement_id}/identity-corrections",
                dependencies=[Depends(g105_read)])
    def list_identity_corrections(settlement_id: int):
        with connect() as db:
            return db.execute(
                """SELECT * FROM identity_correction_records
                   WHERE tenant_id=? AND settlement_id=?
                   ORDER BY correction_seq""",
                (TENANT_ID, settlement_id)).fetchall()

    # -- PATCH-03-05: owner refund executions ------------------------------
    def b3_refund_totals(db, source_payment_id):
        rows = db.execute(
            """SELECT status, amount, paid_amount FROM
               owner_refund_executions WHERE tenant_id=?
                 AND source_payment_id=?""",
            (TENANT_ID, source_payment_id)).fetchall()
        returned = sum(int(r["paid_amount"]) for r in rows)
        open_amount = sum(int(r["amount"]) - int(r["paid_amount"])
                          for r in rows
                          if r["status"] not in ("CONFIRMED",
                                                  "CANCELLED", "REVERSED",
                                                  "PARTIALLY_REVERSED"))
        return returned, open_amount

    @router.post("/owner-refunds", status_code=201)
    def register_owner_refund(payload: dict, actor=Depends(hq)):
        values = body_of(payload, (
            "source_payment_id", "amount", "payee_party_id",
            "refundable_amount", "basis_evidence_ref",
        ), required=("source_payment_id", "amount", "payee_party_id",
                     "refundable_amount"))

        def operation(db):
            payment = get(db, "payments", values["source_payment_id"])
            if payment["management_contract_id"]:
                lock_contract(db, payment["management_contract_id"])
            payment = get(db, "payments", values["source_payment_id"],
                          lock=True)
            payer = payment["payer_party_id"]
            if payer is None or int(values["payee_party_id"]) != int(payer):
                invalid("返還権利人は原入金の実際の支払人と照合できなけ"
                        "ればなりません（PATCH-03-05）")
            if not _is_int(values["amount"]) or values["amount"] <= 0:
                invalid("amount は正の整数です")
            returned, open_amount = b3_refund_totals(
                db, values["source_payment_id"])
            if returned + open_amount + int(values["amount"]) > int(
                    values["refundable_amount"]):
                conflict("既返還額＋未完返還義務＋新規額が可返還額を超え"
                         "ます（PATCH-03-05 上限）")
            seq = db.execute(
                """SELECT COALESCE(MAX(seq),0)+1 AS seq FROM
                   owner_refund_executions WHERE tenant_id=?
                     AND source_payment_id=?""",
                (TENANT_ID, values["source_payment_id"])
            ).fetchone()["seq"]
            key = (f"OWNER_REFUND:{values['source_payment_id']}:{seq}")
            row_id = insert(db, actor, "owner_refund_executions", dict(
                execution_key=key, source_payment_id=payment["id"],
                seq=int(seq), refundable_amount=values[
                    "refundable_amount"],
                amount=values["amount"], paid_amount=0,
                liability_reduced=0, status="REGISTERED",
                payer_party_id=payer,
                payee_party_id=values["payee_party_id"],
                fund_account_id=payment["fund_account_id"],
                basis_evidence_ref=values.get("basis_evidence_ref"),
                created_actor_type="USER"))
            audit105(db, actor, "g105.b3.owner_refunds.register",
                     "owner_refund_executions", row_id, ref=key)
            return get(db, "owner_refund_executions", row_id)

        return write(operation)

    @router.post("/owner-refunds/{row_id}/attempt")
    def attempt_owner_refund(row_id: int, payload: dict,
                             actor=Depends(hq)):
        values = body_of(payload, ("attempt_key", "unpaid_confirmed"),
                         required=("attempt_key",))

        def operation(db):
            execution = get(db, "owner_refund_executions", row_id,
                            lock=True)
            if execution["status"] == "UNKNOWN":
                conflict("UNKNOWN の間は再送しません（結果確定が先行）")
            if execution["status"] not in (
                    "REGISTERED", "FAILED", "PARTIALLY_CONFIRMED"):
                conflict(f"状態 {execution['status']} では試行できません")
            if execution["status"] == "FAILED" and not values.get(
                    "unpaid_confirmed"):
                invalid("再試行は銀行証拠で未出金が確認できた場合に限り"
                        "ます")
            payment = get(db, "payments", execution["source_payment_id"])
            if payment["management_contract_id"]:
                guard = lock_block_guard(
                    db, actor, "CONTRACT",
                    payment["management_contract_id"])
                if guard["is_blocked"]:
                    conflict("更正ホールド中のため房东返還の実行はでき"
                             "ません（PATCH-03-08）")
            update(db, actor, "owner_refund_executions", execution, dict(
                status="INSTRUCTED", attempt_key=values["attempt_key"],
                attempt_count=int(execution["attempt_count"]) + 1))
            audit105(db, actor, "g105.b3.owner_refunds.attempt",
                     "owner_refund_executions", row_id,
                     ref=values["attempt_key"])
            return get(db, "owner_refund_executions", row_id)

        return write(operation)

    @router.post("/owner-refunds/{row_id}/record-result")
    def record_owner_refund_result(row_id: int, payload: dict,
                                   actor=Depends(hq)):
        values = body_of(payload, (
            "outcome", "paid_amount", "bank_evidence_ref",
        ), required=("outcome",))
        if values["outcome"] not in ("CONFIRMED", "FAILED", "UNKNOWN"):
            invalid("outcome が正しくありません")
        if values["outcome"] == "CONFIRMED":
            if not _is_int(values.get("paid_amount")) or \
                    not values.get("bank_evidence_ref"):
                invalid("CONFIRMED は paid_amount と銀行証拠が必須です")
            _check_refs(values, {"bank_evidence_ref": "FILE_ID"})

        def operation(db):
            # An already-occurred bank result is a fact: recorded even
            # while a correction hold is active (PATCH-03-08) -- this
            # entrance intentionally performs NO block check.
            execution = get(db, "owner_refund_executions", row_id,
                            lock=True)
            if execution["status"] not in ("INSTRUCTED", "UNKNOWN"):
                conflict(f"状態 {execution['status']} では結果を記録"
                         "できません")
            if values["outcome"] == "UNKNOWN":
                update(db, actor, "owner_refund_executions", execution,
                       dict(status="UNKNOWN"))
                return get(db, "owner_refund_executions", row_id)
            if values["outcome"] == "FAILED":
                update(db, actor, "owner_refund_executions", execution,
                       dict(status="FAILED"))
                return get(db, "owner_refund_executions", row_id)
            paid = int(values["paid_amount"])
            remaining = int(execution["amount"]) - \
                int(execution["paid_amount"])
            if paid <= 0 or paid > remaining:
                invalid("paid_amount が残額の範囲外です")
            history = json.loads(execution["attempt_evidence_refs"] or
                                 "[]")
            if values["bank_evidence_ref"] in history:
                conflict("銀行証拠は 1 attempt にのみ帰属します"
                         "（同一義務内の再利用も禁止）")
            reused = db.execute(
                """SELECT COUNT(*) AS n FROM owner_refund_executions
                   WHERE tenant_id=? AND bank_evidence_ref=? AND id<>?""",
                (TENANT_ID, values["bank_evidence_ref"], row_id)
            ).fetchone()["n"]
            if reused:
                conflict("銀行証拠は 1 attempt にのみ帰属します"
                         "（使い回し禁止）")
            history.append(values["bank_evidence_ref"])
            new_paid = int(execution["paid_amount"]) + paid
            update(db, actor, "owner_refund_executions", execution, dict(
                status=("CONFIRMED" if new_paid == int(execution["amount"])
                        else "PARTIALLY_CONFIRMED"),
                paid_amount=new_paid, liability_reduced=new_paid,
                bank_evidence_ref=values["bank_evidence_ref"],
                attempt_evidence_refs=json.dumps(history)))
            audit105(db, actor, "g105.b3.owner_refunds.result",
                     "owner_refund_executions", row_id,
                     ref=values["bank_evidence_ref"])
            return get(db, "owner_refund_executions", row_id)

        return write(operation)

    @router.post("/owner-refunds/{row_id}/reverse")
    def reverse_owner_refund(row_id: int, payload: dict,
                             actor=Depends(hq)):
        values = body_of(payload, ("amount", "bank_evidence_ref"),
                         required=("amount", "bank_evidence_ref"))
        _check_refs(values, {"bank_evidence_ref": "FILE_ID"})

        def operation(db):
            execution = get(db, "owner_refund_executions", row_id,
                            lock=True)
            if execution["status"] not in ("CONFIRMED",):
                conflict("組戻しは確定済み返還にのみ行います")
            amount = int(values["amount"])
            if amount <= 0 or amount > int(execution["paid_amount"]):
                invalid("組戻し額が返還済額の範囲外です")
            history = json.loads(execution["attempt_evidence_refs"] or
                                 "[]")
            if values["bank_evidence_ref"] in history:
                conflict("銀行証拠は 1 attempt にのみ帰属します"
                         "（組戻し証拠の再利用も禁止）")
            history.append(values["bank_evidence_ref"])
            new_paid = int(execution["paid_amount"]) - amount
            update(db, actor, "owner_refund_executions", execution, dict(
                status=("REVERSED" if new_paid == 0
                        else "PARTIALLY_REVERSED"),
                paid_amount=new_paid, liability_reduced=new_paid,
                bank_evidence_ref=values["bank_evidence_ref"],
                attempt_evidence_refs=json.dumps(history)))
            audit105(db, actor, "g105.b3.owner_refunds.reverse",
                     "owner_refund_executions", row_id,
                     ref=f"amount:{amount}")
            return get(db, "owner_refund_executions", row_id)

        return write(operation)

    @router.get("/owner-refunds/{row_id}",
                dependencies=[Depends(g105_read)])
    def get_owner_refund(row_id: int):
        with connect() as db:
            return get(db, "owner_refund_executions", row_id)

    # -- PATCH-04-04: handover point for B3-reachable executions ----------
    @router.post("/execution-handover")
    def execution_handover(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "target_type", "target_id", "handover_id",
        ), required=("target_type", "target_id", "handover_id"))

        def operation(db):
            guard = lock_block_guard(db, actor, values["target_type"],
                                     int(values["target_id"]))
            if guard["is_blocked"]:
                conflict("阻断中のため交接は成立しません"
                         "（PATCH-04-04）")
            if values["target_type"] == "REMITTANCE_BATCH":
                batch = get(db, "remittance_batches",
                            int(values["target_id"]), lock=True)
                if batch["execution_handover_id"]:
                    conflict("execution_handover_id は対象ごとに一意"
                             "です（同一身份で再送しません）")
                db.execute(
                    """UPDATE remittance_batches
                       SET execution_handover_id=?
                       WHERE tenant_id=? AND id=?""",
                    (values["handover_id"], TENANT_ID, batch["id"]))
            else:
                existing = db.execute(
                    """SELECT COUNT(*) AS n FROM audit_events
                       WHERE action='g105.b3.execution_handover'
                         AND reason LIKE ?""",
                    (f"%{values['handover_id']}%",)).fetchone()
                if existing and existing["n"]:
                    conflict("execution_handover_id は対象ごとに一意"
                             "です（同一身份で再送しません）")
            audit105(db, actor, "g105.b3.execution_handover",
                     values["target_type"], int(values["target_id"]),
                     ref=values["handover_id"])
            return {"handover_id": values["handover_id"],
                    "target_type": values["target_type"],
                    "target_id": values["target_id"],
                    "handed_over": True}

        return write(operation)



    # ================================================================
    # G1-05 B4: lease lifecycle (spec 8.1/8.2/8.3, 5.4/5.6, 7.5, 10,
    # 11; PATCH-02-01/02-03/02-04/02-05/02-07/02-10, PATCH-03-06)
    # ================================================================
    B4_CREDITOR_SOURCES = (
        "ORIGINAL_LANDLORD", "MANAGEMENT_COMPANY",
        "GUARANTEE_FEE_ORIGINAL", "SUBROGATION_SUCCESSOR")

    def b4_lock_lease(db, lease_id):
        return get(db, "leases", int(lease_id), lock=True)

    def b4_legal_end(db, lease_id):
        """Confirmed legal end date of a lease: the B3 termination
        case legal_end_date (set only by confirmed-effective paths)."""
        row = db.execute(
            """SELECT MAX(legal_end_date) AS d FROM termination_cases
               WHERE tenant_id=? AND subject_type='LEASE'
                 AND subject_id=? AND legal_end_date IS NOT NULL""",
            (TENANT_ID, int(lease_id))).fetchone()
        return row["d"] if row else None

    def b4_open_case(db, lease_id):
        return db.execute(
            """SELECT * FROM termination_cases WHERE tenant_id=?
               AND subject_type='LEASE' AND subject_id=?
               AND case_status <> 'CLOSED'
               ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, int(lease_id))).fetchone()

    def b4_management_contract(db, lease, on_date):
        row = db.execute(
            """SELECT mc.* FROM management_contracts mc
               JOIN management_contract_units u
                 ON u.tenant_id=mc.tenant_id
                AND u.management_contract_id=mc.id
               WHERE mc.tenant_id=? AND u.unit_id=?
                 AND u.valid_from<=?
                 AND (u.valid_to IS NULL OR u.valid_to>?)
               ORDER BY u.valid_from DESC, mc.id DESC LIMIT 1""",
            (TENANT_ID, lease["unit_id"], on_date, on_date)).fetchone()
        if row is None:
            row = db.execute(
                """SELECT mc.* FROM management_contracts mc
                   JOIN management_contract_units u
                     ON u.tenant_id=mc.tenant_id
                    AND u.management_contract_id=mc.id
                   WHERE mc.tenant_id=? AND u.unit_id=?
                   ORDER BY u.valid_from DESC, mc.id DESC LIMIT 1""",
                (TENANT_ID, lease["unit_id"])).fetchone()
        return row

    def b4_primary_party_row(db, lease_id, on_date, role="LESSEE"):
        return db.execute(
            """SELECT * FROM lease_parties WHERE tenant_id=?
               AND lease_id=? AND party_role=? AND is_primary=1
               AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
               ORDER BY valid_from DESC, id DESC LIMIT 1""",
            (TENANT_ID, int(lease_id), role, on_date, on_date)).fetchone()

    B4_CHARGE_TYPE_MASTER = {
        "USAGE_DAMAGES": ("占有使用料", "OWNER"),
        "GUARANTEE_FEE": ("保証料", "COMPANY"),
    }

    def b4_charge_type(db, code):
        row = db.execute(
            """SELECT * FROM charge_types WHERE tenant_id=?
               AND charge_code=? AND status='ACTIVE'""",
            (TENANT_ID, code)).fetchone()
        if row is None and code in B4_CHARGE_TYPE_MASTER:
            # Registration is code-defined master data (PATCH-02-05 /
            # CF-05-10); the schema-level registration runs at
            # migration/startup, but boot order can precede tenant
            # creation, so the consumption entry reconciles it
            # idempotently for the acting tenant.
            name, beneficiary = B4_CHARGE_TYPE_MASTER[code]
            db.execute(
                """INSERT IGNORE INTO charge_types
                   (tenant_id, charge_code, charge_name,
                    beneficiary_type, tax_category, refundable,
                    recurring, settlement_eligible, status,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'EXEMPT', 0, 0, 1, 'ACTIVE',
                           UTC_TIMESTAMP(6), UTC_TIMESTAMP(6))""",
                (TENANT_ID, code, name, beneficiary))
            row = db.execute(
                """SELECT * FROM charge_types WHERE tenant_id=?
                   AND charge_code=? AND status='ACTIVE'""",
                (TENANT_ID, code)).fetchone()
        if row is None:
            invalid(f"費目 {code} が登記されていません")
        return row

    def b4_month_closed(db, month_date):
        rows = db.execute(
            "SELECT status FROM month_closes WHERE period=?",
            (month_date.strftime("%Y-%m"),)).fetchall()
        return any(r["status"] in ("CLOSED", "REOPEN_REQUESTED")
                   for r in rows)

    def b4_snapshot_for(db, lease, creditor_party_id, creditor_source,
                        on_date):
        lp = b4_primary_party_row(db, lease["id"], on_date)
        return dict(
            debtor_party_id=(lp["party_id"] if lp
                             else lease["tenant_party_id"]),
            debtor_lease_party_id=(lp["id"] if lp else None),
            creditor_party_id=creditor_party_id,
            creditor_source=creditor_source)

    def b4_create_charge(db, actor, *, lease, charge_code, amount,
                         service_month, due_date, source_type,
                         source_reference, creditor_party_id,
                         creditor_source, terms_version_id=None,
                         period_from=None, period_to=None):
        """Frozen charges entrance for the B4 fee kinds (renewal fee
        section 5.6, USAGE_DAMAGES PATCH-02-05, GUARANTEE_FEE section
        11): premise validation (fee item, creditor subject, amount
        basis carried by the caller, period), PATCH-02-03
        responsibility snapshot stored as values, idempotent on
        (source_type, source_reference)."""
        existing = db.execute(
            """SELECT * FROM rent_charges WHERE tenant_id=?
               AND source_type=? AND source_reference=?""",
            (TENANT_ID, source_type, source_reference)).fetchone()
        if existing is not None:
            return existing, False
        charge_type = b4_charge_type(db, charge_code)
        contract = b4_management_contract(db, lease, service_month)
        if contract is None:
            invalid("対象期間に有効な管理契約がありません")
        snap = b4_snapshot_for(db, lease, creditor_party_id,
                               creditor_source, service_month)
        month_first = service_month.replace(day=1)
        month_last = month_first.replace(
            day=monthrange(service_month.year, service_month.month)[1])
        key = uuid.uuid4().hex
        values = dict(
            charge_code=f"C-{key}", lease_id=lease["id"],
            management_contract_id=contract["id"],
            charge_type_id=charge_type["id"],
            service_month=month_first,
            service_from=period_from or month_first,
            service_to=period_to or month_last,
            due_date=due_date, amount=amount,
            tax_category=charge_type["tax_category"], tax_amount=0,
            beneficiary_snapshot=json.dumps(dict(
                creditor_party_id=creditor_party_id,
                creditor_source=creditor_source,
                debtor_party_id=snap["debtor_party_id"],
                source="G105_B4"), ensure_ascii=False),
            source_type=source_type, source_reference=source_reference,
            status="UNPAID")
        values.update(snap)
        values["snapshot_terms_version_id"] = terms_version_id
        row_id = insert(db, actor, "rent_charges", values)
        return get(db, "rent_charges", row_id), True

    def b4_register_event(db, actor, *, subject_type, subject_id,
                          event_kind, payload, request_key,
                          fact_date=None):
        row_id = insert(db, actor, "lifecycle_events", dict(
            subject_type=subject_type, subject_id=subject_id,
            event_kind=event_kind, fact_at=None, fact_date=fact_date,
            fact_precision="DATE" if fact_date else "UNKNOWN",
            source="MANUAL", source_ref=f"g105-b4:{request_key}",
            request_key=request_key, agreement_at=None,
            agreement_date=None, agreement_precision=None,
            agreeing_parties=None, agreement_evidence_ref=None,
            final_content_hash=None, terms_version_id=None,
            equivalence_evidence=None,
            payload=json.dumps(payload, ensure_ascii=False),
            evidence_file_id=None, supersedes_event_id=None,
            root_event_id=0, confirmation_status="CONFIRMED",
            confirmed_by=actor.user_id, confirmed_at=_now(),
            confirmation_evidence_ref=None, recorded_by=actor.user_id,
            recorded_actor_type="USER", initiated_by=actor.user_id,
            duplicate_of_event_id=None, created_actor_type="USER"))
        db.execute(
            """UPDATE lifecycle_events SET root_event_id=?
               WHERE tenant_id=? AND id=?""",
            (row_id, TENANT_ID, row_id))
        return get(db, "lifecycle_events", row_id)

    def b4_det_details(det):
        return _jload(det["details"], {}) or {}

    def b4_save_det_details(db, actor, det, details):
        db.execute(
            """UPDATE legal_determinations SET details=?
               WHERE tenant_id=? AND id=?""",
            (json.dumps(details, ensure_ascii=False),
             TENANT_ID, det["id"]))

    # -- spec 8.1 (b): DRAFT -> CANCELLED (PATCH-02-10 (b)) -------------
    @router.post("/leases/{lease_id}/transitions/draft-cancel")
    def b4_draft_cancel(lease_id: int, payload: dict,
                        actor=Depends(manager)):
        values = body_of(payload, ("reason", "evidence_ref"),
                         required=("reason",))
        if values.get("evidence_ref"):
            _check_refs(values, {"evidence_ref": "FILE_ID"})

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            if lease["status"] != "DRAFT":
                conflict("DRAFT の lease のみ取消できます"
                         "（成立済み契約の終了としては扱いません）")
            update(db, actor, "leases", lease, dict(
                status="CANCELLED",
                termination_reason=values["reason"]))
            audit105(db, actor, "g105.b4.lease.draft_cancel",
                     "leases", lease_id, ref=values["reason"],
                     note=values.get("evidence_ref"))
            return {"lease_id": lease_id, "status": "CANCELLED",
                    "reason": values["reason"],
                    "delivered_document_evidence_kept": True}

        return write(operation)

    # -- spec 8.1 (c): TERMINATION_PENDING -> OCCUPIED (PATCH-02-10 (c))
    @router.post("/leases/{lease_id}/transitions/restore-occupied")
    def b4_restore_occupied(lease_id: int, payload: dict,
                            actor=Depends(manager)):
        values = body_of(payload, (
            "cancelled_event_id", "possession_state",
            "possession_evidence_ref"), required=("cancelled_event_id",))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            if lease["status"] != "TERMINATION_PENDING":
                conflict("TERMINATION_PENDING の lease のみ復帰できます")
            if b4_legal_end(db, lease_id) is not None:
                conflict("法律終了が確定した lease に復帰遷移は"
                         "存在しません（新たな合意・新規契約で処理）")
            cancel_event = get(db, "lifecycle_events",
                               int(values["cancelled_event_id"]),
                               lock=True)
            if cancel_event["event_kind"] != "TERMINATION_CANCELLED" \
                    or int(cancel_event["subject_id"]) != lease_id:
                invalid("復帰の前提は当該 lease の "
                        "TERMINATION_CANCELLED 登記です")
            checks = {}
            others = db.execute(
                """SELECT COUNT(*) AS n FROM lifecycle_events
                   WHERE tenant_id=? AND subject_type='LEASE'
                     AND subject_id=? AND event_kind IN
                     ('TERMINATION_AGREED','TERMINATION_EFFECTIVE')
                     AND confirmation_status='CONFIRMED'
                     AND root_event_id <> ?""",
                (TENANT_ID, lease_id,
                 int(cancel_event["root_event_id"]))).fetchone()
            checks["no_other_valid_termination_arrangement"] = \
                not (others and others["n"])
            move_out = db.execute(
                """SELECT COUNT(*) AS n FROM lifecycle_events
                   WHERE tenant_id=? AND subject_type='LEASE'
                     AND subject_id=?
                     AND event_kind='MOVE_OUT_COMPLETED'""",
                (TENANT_ID, lease_id)).fetchone()
            possession_ok = not (move_out and move_out["n"])
            if values.get("possession_state") == "RECOVERED" \
                    and values.get("possession_evidence_ref"):
                possession_ok = True
            checks["possession_not_lost_or_recovered"] = possession_ok
            det = db.execute(
                """SELECT determination_status FROM
                   legal_determinations WHERE tenant_id=?
                   AND subject_type='LEASE' AND subject_id=?
                   AND topic IN ('TERMINATION_EFFECT',
                                 'LANDLORD_TERMINATION_EFFECT')
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, lease_id)).fetchone()
            checks["legal_determinations_not_contested_or_unconfirmed"] \
                = not (det and det["determination_status"] in
                       ("PENDING", "DISPUTED"))
            if not all(checks.values()):
                reject_audit(actor, "g105.b4.lease.restore_occupied",
                             "leases", lease_id,
                             json.dumps(checks, ensure_ascii=False))
                conflict("復帰の再校験を満たしません: "
                         + json.dumps(checks, ensure_ascii=False))
            update(db, actor, "leases", lease, dict(status="OCCUPIED"))
            audit105(db, actor, "g105.b4.lease.restore_occupied",
                     "leases", lease_id,
                     ref=json.dumps(checks, ensure_ascii=False))
            return {"lease_id": lease_id, "status": "OCCUPIED",
                    "revalidation": checks, "recorded": True}

        return write(operation)

    # -- spec 8.1 (d): SIGNED -> ENDED (PATCH-02-10 (d)) ----------------
    @router.post("/leases/{lease_id}/transitions/signed-to-ended")
    def b4_signed_to_ended(lease_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, (
            "possession_state", "possession_evidence_ref"),
            required=("possession_state", "possession_evidence_ref"))
        _check_refs(values, {"possession_evidence_ref": "FILE_ID"})
        if values["possession_state"] not in (
                "KEY_NEVER_DELIVERED", "KEY_RETURNED"):
            invalid("占有未発生の確認は鍵未交付又は返還済み証拠が"
                    "必須です")

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            if lease["status"] != "SIGNED":
                conflict("SIGNED の lease のみ本遷移の対象です"
                         "（占有が発生し未返還の lease は対象外）")
            legal_end = b4_legal_end(db, lease_id)
            det_ok = db.execute(
                """SELECT COUNT(*) AS n FROM legal_determinations
                   WHERE tenant_id=? AND subject_type='LEASE'
                     AND subject_id=?
                     AND determination_status='CONFIRMED_EFFECTIVE'""",
                (TENANT_ID, lease_id)).fetchone()
            if legal_end is None and not (det_ok and det_ok["n"]):
                conflict("法律終了の確定がありません")
            move_in = db.execute(
                """SELECT COUNT(*) AS n FROM lifecycle_events
                   WHERE tenant_id=? AND subject_type='LEASE'
                     AND subject_id=? AND event_kind='MOVE_IN'""",
                (TENANT_ID, lease_id)).fetchone()
            if move_in and move_in["n"] \
                    and values["possession_state"] != "KEY_RETURNED":
                conflict("入居事実がある lease は鍵返還済み証拠でのみ"
                         "本遷移を使えます")
            case = b4_open_case(db, lease_id)
            if case is None:
                conflict("未結義務の処置入口（termination case）が"
                         "必須です。先に case を開いてください")
            update(db, actor, "leases", lease, dict(status="ENDED"))
            audit105(db, actor, "g105.b4.lease.signed_to_ended",
                     "leases", lease_id,
                     ref=values["possession_evidence_ref"])
            return {
                "lease_id": lease_id, "status": "ENDED",
                "legal_end_date": legal_end,
                "fund_disposition": {
                    "unallocated_advances": "SECTION_7_3_PATH",
                    "deposit": "SECTION_9_4_BRANCH_III_DETERMINATION",
                    "open_obligations_case_id": case["case_id"],
                }}

        return write(operation)

    # -- spec 8.2/8.1 (e): recontract handover arrangement + execution -
    @router.post("/leases/{lease_id}/handover-arrangement",
                 status_code=201)
    def b4_handover_arrangement(lease_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(payload, (
            "new_lease_id", "deposit_path", "evidence_ref",
            "refund_obligation_ref", "effective_date"),
            required=("new_lease_id", "deposit_path", "evidence_ref",
                      "effective_date"))
        if values["deposit_path"] not in ("RETURN", "CONVERSION"):
            invalid("敷金処置経路は RETURN / CONVERSION のいずれかです")
        _check_refs(values, {"evidence_ref": "FILE_ID"})

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            prior = db.execute(
                """SELECT detail FROM audit_logs
                   WHERE action='g105.b4.handover_arrangement'
                     AND target_type='leases' AND target_id=?
                   ORDER BY id DESC LIMIT 1""",
                (lease_id,)).fetchone()
            if prior is not None:
                prior_detail = _jload(prior["detail"], {}) or {}
                prior_ref = (prior_detail.get("ref") or {})
                if isinstance(prior_ref, dict) and prior_ref.get(
                        "deposit_path") not in (
                        None, values["deposit_path"]):
                    conflict("引継ぎ安排の経路は、未実行の返還義務を"
                             "取り消さない限り他方へ切り替えられ"
                             "ません（経路 (a)/(b) 排他）")
            record = {
                "old_lease_id": lease_id,
                "new_lease_id": int(values["new_lease_id"]),
                "deposit_path": values["deposit_path"],
                "evidence_ref": values["evidence_ref"],
                "refund_obligation_ref": values.get(
                    "refund_obligation_ref"),
                "refund_execution_eligible": False,
                "effective_date": values["effective_date"],
            }
            audit105(db, actor, "g105.b4.handover_arrangement",
                     "leases", lease_id, ref=record)
            return {"arrangement": record, "recorded": True}

        return write(operation)

    @router.get("/leases/{lease_id}/handover-arrangement",
                dependencies=[Depends(g105_read)])
    def b4_get_handover_arrangement(lease_id: int):
        with connect() as db:
            row = db.execute(
                """SELECT detail FROM audit_logs
                   WHERE action='g105.b4.handover_arrangement'
                     AND target_type='leases' AND target_id=?
                   ORDER BY id DESC LIMIT 1""",
                (lease_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "引継ぎ安排がありません")
            detail = _jload(row["detail"], {}) or {}
            return {"arrangement": detail.get("ref")}

    @router.post("/recontract-handover")
    def b4_recontract_handover(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("old_lease_id", "new_lease_id",
                                   "effective_date"),
                         required=("old_lease_id", "new_lease_id",
                                   "effective_date"))
        eff = _pdate(values["effective_date"], "effective_date")

        def operation(db):
            old_id, new_id = int(values["old_lease_id"]), \
                int(values["new_lease_id"])
            first, second = (old_id, new_id) if old_id < new_id \
                else (new_id, old_id)
            get(db, "leases", first, lock=True)
            get(db, "leases", second, lock=True)
            old = get(db, "leases", old_id, lock=True)
            new = get(db, "leases", new_id, lock=True)
            if old["status"] not in ("OCCUPIED", "TERMINATION_PENDING"):
                conflict("旧 lease が交接可能な状態ではありません")
            if new["status"] != "SIGNED":
                conflict("新 lease は SIGNED でなければなりません")
            legal_end = b4_legal_end(db, old_id)
            if legal_end is None:
                conflict("旧 lease の法律終了が確定していません")
            if legal_end != eff:
                conflict("被覆一意性: 旧被覆の終了日と交接効力日が"
                         "一致しません")
            if new["start_date"] != eff:
                conflict("被覆一意性: 新被覆の開始日に重なり又は"
                         "空档があります")
            arrangement_row = db.execute(
                """SELECT detail FROM audit_logs
                   WHERE action='g105.b4.handover_arrangement'
                     AND target_type='leases' AND target_id=?
                   ORDER BY id DESC LIMIT 1""",
                (old_id,)).fetchone()
            if arrangement_row is None:
                conflict("引継ぎ安排の記録が先行していません"
                         "（手順 (1)）")
            event = b4_register_event(
                db, actor, subject_type="LEASE", subject_id=old_id,
                event_kind="RECONTRACT_HANDOVER",
                payload={"new_lease_id": new_id,
                         "effective_date": str(eff),
                         "deposit_path": (
                             _jload(arrangement_row["detail"], {})
                             or {}).get("ref", {}).get("deposit_path")},
                request_key=f"B4-HANDOVER-{old_id}-{new_id}-{eff}",
                fact_date=eff)
            update(db, actor, "leases", old, dict(status="ENDED"))
            update(db, actor, "leases", new, dict(
                status="OCCUPIED", actual_move_in_date=eff))
            audit105(db, actor, "g105.b4.recontract_handover",
                     "leases", old_id, ref=f"event:{event['id']}")
            return {"handover_event_id": event["id"],
                    "old_lease_status": "ENDED",
                    "new_lease_status": "OCCUPIED",
                    "coverage": {"old_end": str(legal_end),
                                 "new_start": str(new["start_date"]),
                                 "gap_or_overlap": False},
                    "refund_execution_eligible": True}

        return write(operation)

    # -- PATCH-02-05: USAGE_DAMAGES manual entrance ----------------------
    @router.post("/leases/{lease_id}/usage-damages", status_code=201)
    def b4_usage_damages(lease_id: int, payload: dict,
                         actor=Depends(manager)):
        values = body_of(payload, (
            "move_out_date", "basis_kind", "basis_ref",
            "daily_amount", "monthly_amount", "proration_basis",
            "manual_amount", "due_date"),
            required=("move_out_date", "basis_kind", "basis_ref",
                      "due_date"))
        if values["basis_kind"] not in (
                "CLAUSE", "AGREEMENT", "DETERMINED_LIABILITY"):
            invalid("使用損害金の根拠種別が正しくありません")

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            legal_end = b4_legal_end(db, lease_id)
            if legal_end is None:
                invalid("法律終了日が確定していない lease に"
                        "使用損害金は生成できません")
            move_out = _pdate(values["move_out_date"], "move_out_date")
            if move_out <= legal_end:
                invalid("対象期間 (legal_end_date, 明渡し日] が"
                        "空です")
            days = (move_out - legal_end).days
            if values.get("daily_amount") is not None:
                amount = int(values["daily_amount"]) * days
                derivation = {"daily_amount": values["daily_amount"],
                              "days": days, "basis": "DAILY"}
            elif values.get("monthly_amount") is not None \
                    and values.get("proration_basis") in (
                        "ACTUAL_DAYS", "FIXED_30"):
                monthly = int(values["monthly_amount"])
                if values["proration_basis"] == "ACTUAL_DAYS":
                    base = monthrange(legal_end.year,
                                      legal_end.month)[1]
                else:
                    base = 30
                amount = monthly * days // base
                derivation = {"monthly_amount": monthly, "days": days,
                              "basis": values["proration_basis"],
                              "base_days": base}
            elif values.get("manual_amount") is not None:
                amount = int(values["manual_amount"])
                derivation = {"basis": "MANUAL_DETERMINATION",
                              "days": days}
            else:
                invalid("日割基礎が根拠に定められていません。"
                        "系統は勝手に選ばず、人手裁決の金額"
                        "（manual_amount）が必要です")
            overlap = db.execute(
                """SELECT COUNT(*) AS n FROM rent_charges c
                   JOIN charge_types t
                     ON t.tenant_id=c.tenant_id AND t.id=c.charge_type_id
                   WHERE c.tenant_id=? AND c.lease_id=?
                     AND t.charge_code='RENT'
                     AND c.status<>'CANCELLED'
                     AND c.service_to>?""",
                (TENANT_ID, lease_id, legal_end)).fetchone()
            if overlap and overlap["n"]:
                conflict("賃料の生成区間と重なります"
                         "（生成器レベルの互斥）")
            contract = b4_management_contract(db, lease, legal_end)
            if contract is None:
                invalid("有効な管理契約がありません")
            charge, created = b4_create_charge(
                db, actor, lease=lease, charge_code="USAGE_DAMAGES",
                amount=amount, service_month=move_out,
                due_date=_pdate(values["due_date"], "due_date"),
                source_type="G105_USAGE_DAMAGES",
                source_reference=(f"usage-damages:{lease_id}:"
                                  f"{move_out}"),
                creditor_party_id=contract["owner_party_id"],
                creditor_source="ORIGINAL_LANDLORD",
                period_from=legal_end + timedelta(days=1),
                period_to=move_out)
            audit105(db, actor, "g105.b4.usage_damages.create",
                     "rent_charges", charge["id"],
                     ref=json.dumps(derivation, ensure_ascii=False))
            view = dict(charge)
            view["derivation"] = derivation
            view["period"] = {"from_exclusive": str(legal_end),
                              "to_inclusive": str(move_out)}
            view["created"] = created
            return view

        return write(operation)

    # -- spec 8.2 / 5.4: legal_determinations consumption extension -----
    @router.post("/legal-determinations/{row_id}/notices",
                 status_code=201)
    def b4_determination_notice(row_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(payload, (
            "party_side", "notice_kind", "content", "arrival_date",
            "arrival_evidence_ref", "basis_kind"),
            required=("party_side", "notice_kind", "arrival_date",
                      "basis_kind"))
        if values["party_side"] not in ("LANDLORD", "TENANT"):
            invalid("通知主体は LANDLORD / TENANT のいずれかです")
        if values["notice_kind"] not in (
                "REFUSAL", "TERMINATION_OFFER", "NON_RENEWAL",
                "CONDITIONAL_NON_RENEWAL", "CONTINUED_USE",
                "OBJECTION"):
            invalid("通知種別が正しくありません")
        if values["basis_kind"] not in ("ARTICLE26", "OTHER"):
            invalid("根拠種別は ARTICLE26 / OTHER です")
        if values.get("arrival_evidence_ref"):
            _check_refs(values, {"arrival_evidence_ref": "FILE_ID"})

        def operation(db):
            det = get(db, "legal_determinations", row_id, lock=True)
            details = b4_det_details(det)
            notices = details.setdefault("notices", [])
            notice = {
                "party_side": values["party_side"],
                "notice_kind": values["notice_kind"],
                "content": values.get("content"),
                "arrival_date": values["arrival_date"],
                "arrival_evidence_ref": values.get(
                    "arrival_evidence_ref"),
                "basis_kind": values["basis_kind"],
            }
            if values["basis_kind"] == "ARTICLE26" \
                    and det["subject_type"] == "LEASE":
                lease = get(db, "leases", int(det["subject_id"]))
                expiry = lease["scheduled_end_date"]
                if expiry is not None:
                    arrival = _pdate(values["arrival_date"],
                                     "arrival_date")
                    try:
                        window_start = expiry.replace(
                            year=expiry.year - 1)
                    except ValueError:
                        window_start = expiry.replace(
                            year=expiry.year - 1, day=28)
                    month_index = expiry.year * 12 + expiry.month - 1 - 6
                    window_end = date(month_index // 12,
                                      month_index % 12 + 1, 1).replace(
                        day=min(expiry.day, monthrange(
                            month_index // 12,
                            month_index % 12 + 1)[1]))
                    notice["statutory_window"] = {
                        "start": str(window_start),
                        "end": str(window_end),
                        "within": window_start <= arrival <= window_end,
                    }
            notices.append(notice)
            b4_save_det_details(db, actor, det, details)
            audit105(db, actor, "g105.b4.determinations.notice",
                     "legal_determinations", row_id,
                     ref=f"{values['party_side']}:{values['notice_kind']}")
            return {"determination_id": row_id, "notice": notice,
                    "notices": notices}

        return write(operation)

    @router.post("/legal-determinations/{row_id}/branch-checks")
    def b4_determination_branch_checks(row_id: int, payload: dict,
                                       actor=Depends(manager)):
        values = body_of(payload, ("branch_checks",),
                         required=("branch_checks",))
        checks = values["branch_checks"]
        if not isinstance(checks, dict):
            invalid("branch_checks は分支ごとの確認状態です")

        def operation(db):
            det = get(db, "legal_determinations", row_id, lock=True)
            details = b4_det_details(det)
            merged = details.setdefault("branch_checks", {})
            for key in ("i", "ii", "iii", "iv", "v", "vi"):
                if key in checks:
                    entry = checks[key]
                    if not isinstance(entry, dict) \
                            or "confirmed" not in entry:
                        invalid(f"分支 {key} は confirmed を含む"
                                "記録が必要です")
                    merged[key] = {"confirmed": bool(entry["confirmed"]),
                                   "note": entry.get("note")}
            details["branch_checks"] = merged
            b4_save_det_details(db, actor, det, details)
            audit105(db, actor, "g105.b4.determinations.branch_checks",
                     "legal_determinations", row_id)
            return {"determination_id": row_id,
                    "branch_checks": merged,
                    "all_confirmed": all(
                        merged.get(k, {}).get("confirmed")
                        for k in ("i", "ii", "iii", "iv", "v", "vi"))}

        return write(operation)

    @router.post(
        "/legal-determinations/{row_id}/confirm-statutory-renewal")
    def b4_confirm_statutory_renewal(row_id: int, payload: dict,
                                     actor=Depends(manager)):
        values = body_of(payload, ("effective_date", "basis"),
                         required=("effective_date",))

        def operation(db):
            det = get(db, "legal_determinations", row_id, lock=True)
            if det["topic"] != "STATUTORY_RENEWAL":
                invalid("法定更新の確定は STATUTORY_RENEWAL の"
                        "determination でのみ行います")
            if det["determination_status"] == "CONFIRMED_EFFECTIVE":
                return {"determination_id": row_id,
                        "status": "CONFIRMED_EFFECTIVE",
                        "idempotent_replay": True}
            details = b4_det_details(det)
            merged = details.get("branch_checks", {})
            missing = [k for k in ("i", "ii", "iii", "iv", "v", "vi")
                       if not merged.get(k, {}).get("confirmed")]
            if missing:
                conflict("未確認の分支が残る間は法定更新を確定"
                         f"しません（未確認: {', '.join(missing)}）")
            eff = _pdate(values["effective_date"], "effective_date")
            update(db, actor, "legal_determinations", det, dict(
                determination_status="CONFIRMED_EFFECTIVE",
                effective_date=eff, determined_by=actor.user_id,
                basis=values.get("basis") or det["basis"]))
            event = b4_register_event(
                db, actor, subject_type=det["subject_type"],
                subject_id=int(det["subject_id"]),
                event_kind="STATUTORY_RENEWAL_DETERMINED",
                payload={"determination_id": det["determination_id"],
                         "effective_date": str(eff)},
                request_key=f"B4-SRD-{det['determination_id']}",
                fact_date=eff)
            audit105(db, actor,
                     "g105.b4.determinations.statutory_renewal",
                     "legal_determinations", row_id,
                     ref=f"event:{event['id']}")
            return {"determination_id": row_id,
                    "status": "CONFIRMED_EFFECTIVE",
                    "effective_date": str(eff),
                    "determined_event_id": event["id"]}

        return write(operation)

    @router.post("/legal-determinations/{row_id}/confirm-effect")
    def b4_confirm_effect(row_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, ("effective_date", "basis"),
                         required=("effective_date",))

        def operation(db):
            det = get(db, "legal_determinations", row_id, lock=True)
            if det["determination_status"] == "CONFIRMED_EFFECTIVE":
                return {"determination_id": row_id,
                        "status": "CONFIRMED_EFFECTIVE",
                        "idempotent_replay": True}
            eff = _pdate(values["effective_date"], "effective_date")
            update(db, actor, "legal_determinations", det, dict(
                determination_status="CONFIRMED_EFFECTIVE",
                effective_date=eff, determined_by=actor.user_id,
                basis=values.get("basis") or det["basis"]))
            audit105(db, actor, "g105.b4.determinations.confirm_effect",
                     "legal_determinations", row_id)
            return {"determination_id": row_id,
                    "status": "CONFIRMED_EFFECTIVE",
                    "effective_date": str(eff)}

        return write(operation)

    # -- PATCH-02-01: statutory renewal version entrance -----------------
    @router.post("/leases/{lease_id}/statutory-renewal-version",
                 status_code=201)
    def b4_statutory_renewal_version(lease_id: int, payload: dict,
                                     actor=Depends(manager)):
        values = body_of(payload, ("determination_id",),
                         required=("determination_id",))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            det = get(db, "legal_determinations",
                      int(values["determination_id"]), lock=True)
            if det["topic"] != "STATUTORY_RENEWAL" \
                    or det["determination_status"] != \
                    "CONFIRMED_EFFECTIVE" \
                    or det["subject_type"] != "LEASE" \
                    or int(det["subject_id"]) != lease_id:
                conflict("法定更新版本は確定済み STATUTORY_RENEWAL "
                         "determination を材料にのみ生成します")
            det_biz_id = int(det["determination_id"])
            existing = db.execute(
                """SELECT * FROM lease_terms_versions
                   WHERE tenant_id=? AND legal_source_ref=?""",
                (TENANT_ID, det_biz_id)).fetchone()
            if existing is not None:
                view = dict(existing)
                view["idempotent_replay"] = True
                return view
            eff = det["effective_date"]
            if eff is None:
                invalid("確定行に効力発生日がありません")
            versions = db.execute(
                """SELECT * FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND version_status<>'SUPERSEDED'
                   ORDER BY effective_from, terms_version""",
                (TENANT_ID, lease_id)).fetchall()
            predecessor = None
            successor = None
            for v in versions:
                if v["effective_from"] <= eff and (
                        v["effective_to"] is None
                        or v["effective_to"] > eff):
                    predecessor = v
                if v["effective_from"] > eff and successor is None:
                    successor = v
            if predecessor is not None \
                    and predecessor["effective_from"] == eff:
                conflict("効力発生日に既存版本が開始しており"
                         "前駆截断の余地がありません")
            base = predecessor or (versions[-1] if versions else None)
            if base is None:
                invalid("従前版本がないため法定更新版本を"
                        "生成できません")
            snapshot = _jload(base["terms_snapshot"], {}) or {}
            snapshot = dict(snapshot)
            snapshot["period_kind"] = "INDEFINITE"
            snapshot["statutory_renewal"] = True
            snapshot["note"] = ("法定更新: 期間の定めなし。"
                                "賃料等の他条項は従前条件が継続")
            next_no = max(v["terms_version"] for v in versions) + 1
            new_to = successor["effective_from"] if successor else None
            if predecessor is not None:
                update(db, actor, "lease_terms_versions", predecessor,
                       dict(effective_to=eff))
            row_id = insert(db, actor, "lease_terms_versions", dict(
                contract_id=lease_id, terms_version=next_no,
                terms_snapshot=json.dumps(snapshot, ensure_ascii=False),
                effective_from=eff, effective_to=new_to,
                source_amendment_id=None,
                supersedes_version_id=(predecessor["id"]
                                       if predecessor else None),
                version_status="EFFECTIVE", source="STATUTORY_RENEWAL",
                source_kind="STATUTORY_RENEWAL",
                legal_source_ref=det_biz_id, generation_path="NORMAL",
                created_actor_type="USER"))
            # Continuous-coverage verification (left-closed,
            # right-open): after the atomic truncation the intervals
            # must tile without overlap or gap.
            after = db.execute(
                """SELECT * FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND version_status<>'SUPERSEDED'
                   ORDER BY effective_from, terms_version""",
                (TENANT_ID, lease_id)).fetchall()
            cursor = None
            for v in after:
                if cursor is not None and v["effective_from"] != cursor:
                    conflict("版本区間の連続被覆が成立しません"
                             "（挿入全体を中止します）")
                cursor = v["effective_to"]
            audit105(db, actor, "g105.b4.statutory_renewal_version",
                     "lease_terms_versions", row_id,
                     ref=f"determination:{det_biz_id}")
            view = dict(get(db, "lease_terms_versions", row_id))
            view["period_kind"] = "INDEFINITE"
            view["conclusion_renewal_created"] = False
            view["renewal_fee_created"] = False
            return view

        return write(operation)

    # -- spec 8.2: landlord-side entrances (hard gate, unified) ---------
    @router.post("/leases/{lease_id}/landlord-notices", status_code=201)
    def b4_landlord_notice(lease_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, (
            "notice_kind", "arrival_date", "basis_kind", "content",
            "evidence_ref"),
            required=("notice_kind", "arrival_date", "basis_kind"))
        if values.get("evidence_ref"):
            _check_refs(values, {"evidence_ref": "FILE_ID"})

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            arrival = _pdate(values["arrival_date"], "arrival_date")
            expiry = lease["scheduled_end_date"]
            term_days = None
            if expiry is not None:
                term_days = (expiry - lease["start_date"]).days
            evaluation = {"termination_effective_created": False,
                          "gate": "LEGAL_DETERMINATIONS_REQUIRED"}
            if lease["contract_type"] == "FIXED_TERM" \
                    and term_days is not None and term_days >= 365 \
                    and expiry is not None:
                try:
                    window_start = expiry.replace(year=expiry.year - 1)
                except ValueError:
                    window_start = expiry.replace(year=expiry.year - 1,
                                                  day=28)
                month_index = expiry.year * 12 + expiry.month - 1 - 6
                window_end = date(month_index // 12,
                                  month_index % 12 + 1, 1).replace(
                    day=min(expiry.day, monthrange(
                        month_index // 12, month_index % 12 + 1)[1]))
                evaluation["statutory_window"] = {
                    "start": str(window_start), "end": str(window_end)}
                evaluation["notice_obligation"] = True
                if arrival > window_end:
                    evaluation["late_notice"] = True
                    evaluation["legal_effect"] = (
                        "SEPARATE_CONFIRMATION_REQUIRED:"
                        "NOTICE_PLUS_6_MONTHS")
                    evaluation["move_out_claimable_at_expiry"] = False
                else:
                    evaluation["late_notice"] = False
                    evaluation["move_out_claimable_at_expiry"] = None
            elif lease["contract_type"] == "FIXED_TERM":
                evaluation["notice_obligation"] = False
            det_id = insert(db, actor, "legal_determinations", dict(
                determination_id=0, subject_type="LEASE",
                subject_id=lease_id, topic="LANDLORD_TERMINATION_EFFECT",
                determination_status="PENDING", effective_date=None,
                evidence_ref=values.get("evidence_ref"),
                basis=values.get("content"),
                determined_by=None, created_actor_type="USER"))
            db.execute(
                """UPDATE legal_determinations SET determination_id=?
                   WHERE tenant_id=? AND id=?""",
                (det_id, TENANT_ID, det_id))
            det = get(db, "legal_determinations", det_id)
            b4_save_det_details(db, actor, det, {
                "notices": [{
                    "party_side": "LANDLORD",
                    "notice_kind": values["notice_kind"],
                    "arrival_date": str(arrival),
                    "basis_kind": values["basis_kind"],
                    "content": values.get("content")}],
                "evaluation": evaluation})
            audit105(db, actor, "g105.b4.landlord_notice",
                     "legal_determinations", det_id)
            return {"determination_id": det_id,
                    "determination_status": "PENDING",
                    "evaluation": evaluation}

        return write(operation)

    @router.post("/leases/{lease_id}/fixed-term-validity",
                 status_code=201)
    def b4_fixed_term_validity(lease_id: int, payload: dict,
                               actor=Depends(manager)):
        values = body_of(payload, (
            "written_contract_evidence_ref",
            "prior_explanation_evidence_ref", "confirmed"),
            required=("confirmed",))
        for field in ("written_contract_evidence_ref",
                      "prior_explanation_evidence_ref"):
            if values.get(field):
                _check_refs(values, {field: "FILE_ID"})

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            confirmed = bool(values["confirmed"]) \
                and values.get("written_contract_evidence_ref") \
                and values.get("prior_explanation_evidence_ref")
            det_id = insert(db, actor, "legal_determinations", dict(
                determination_id=0, subject_type="LEASE",
                subject_id=lease_id, topic="FIXED_TERM_VALIDITY",
                determination_status=("CONFIRMED_EFFECTIVE" if confirmed
                                      else "PENDING"),
                effective_date=None, evidence_ref=values.get(
                    "written_contract_evidence_ref"),
                basis=None,
                determined_by=(actor.user_id if confirmed else None),
                created_actor_type="USER"))
            db.execute(
                """UPDATE legal_determinations SET determination_id=?
                   WHERE tenant_id=? AND id=?""",
                (det_id, TENANT_ID, det_id))
            det = get(db, "legal_determinations", det_id)
            b4_save_det_details(db, actor, det, {
                "written_contract_evidence_ref": values.get(
                    "written_contract_evidence_ref"),
                "prior_explanation_evidence_ref": values.get(
                    "prior_explanation_evidence_ref"),
                "establishment_confirmed": bool(confirmed)})
            audit105(db, actor, "g105.b4.fixed_term_validity",
                     "legal_determinations", det_id)
            return {"determination_id": det_id,
                    "establishment_confirmed": bool(confirmed),
                    "display": (None if confirmed else
                                "定期借家としての成立未確認")}

        return write(operation)

    @router.post("/leases/{lease_id}/statutory-mid-term-termination",
                 status_code=201)
    def b4_mid_term_termination(lease_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(payload, (
            "reason_category", "floor_area_sqm", "use", "notice_date",
            "has_special_clause"),
            required=("reason_category", "floor_area_sqm", "use",
                      "notice_date"))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            notice = _pdate(values["notice_date"], "notice_date")
            det_id = insert(db, actor, "legal_determinations", dict(
                determination_id=0, subject_type="LEASE",
                subject_id=lease_id, topic="STATUTORY_MID_TERM",
                determination_status="PENDING", effective_date=None,
                evidence_ref=None, basis=values["reason_category"],
                determined_by=None, created_actor_type="USER"))
            db.execute(
                """UPDATE legal_determinations SET determination_id=?
                   WHERE tenant_id=? AND id=?""",
                (det_id, TENANT_ID, det_id))
            det = get(db, "legal_determinations", det_id)
            eligible = (values["use"] == "RESIDENTIAL"
                        and float(values["floor_area_sqm"]) < 200)
            b4_save_det_details(db, actor, det, {
                "reason_category": values["reason_category"],
                "floor_area_sqm": values["floor_area_sqm"],
                "use": values["use"], "notice_date": str(notice),
                "has_special_clause": bool(
                    values.get("has_special_clause")),
                "statutory_route_eligible": eligible,
                "effect": "PENDING_CONFIRMATION",
                "earliest_effective": str(date(
                    notice.year + (notice.month // 12),
                    notice.month % 12 + 1,
                    min(notice.day, monthrange(
                        notice.year + (notice.month // 12),
                        notice.month % 12 + 1)[1])))})
            audit105(db, actor, "g105.b4.mid_term_termination",
                     "legal_determinations", det_id)
            return {"determination_id": det_id,
                    "recorded": True,
                    "record_refused_for_missing_clause": False,
                    "statutory_route_eligible": eligible,
                    "determination_status": "PENDING"}

        return write(operation)

    @router.get("/leases/{lease_id}", dependencies=[Depends(g105_read)])
    def b4_lease_view(lease_id: int):
        with connect() as db:
            lease = get(db, "leases", lease_id)
            view = dict(lease)
            view["legal_end_date"] = b4_legal_end(db, lease_id)
            unconfirmed = False
            if lease["contract_type"] == "FIXED_TERM":
                det = db.execute(
                    """SELECT determination_status FROM
                       legal_determinations WHERE tenant_id=?
                       AND subject_type='LEASE' AND subject_id=?
                       AND topic='FIXED_TERM_VALIDITY'
                       ORDER BY id DESC LIMIT 1""",
                    (TENANT_ID, lease_id)).fetchone()
                unconfirmed = not (
                    det and det["determination_status"]
                    == "CONFIRMED_EFFECTIVE")
            view["fixed_term_establishment_unconfirmed"] = unconfirmed
            if unconfirmed:
                view["fixed_term_display"] = "定期借家としての成立未確認"
            contested = db.execute(
                """SELECT COUNT(*) AS n FROM legal_determinations
                   WHERE tenant_id=? AND subject_type='LEASE'
                     AND subject_id=? AND determination_status='DISPUTED'""",
                (TENANT_ID, lease_id)).fetchone()
            view["contested_tag"] = bool(contested and contested["n"])
            return view

    # -- spec 5.4 (b) + 5.6: renewal agreement + renewal fee task -------
    @router.post("/leases/{lease_id}/renewal-agreement", status_code=201)
    def b4_renewal_agreement(lease_id: int, payload: dict,
                             actor=Depends(manager)):
        values = body_of(payload, (
            "agreement_evidence_ref", "agreement_date",
            "new_term_start", "new_terms_snapshot", "renewal_fee"),
            required=("agreement_evidence_ref", "agreement_date",
                      "new_term_start", "new_terms_snapshot"))
        _check_refs(values, {"agreement_evidence_ref": "FILE_ID"})

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            new_start = _pdate(values["new_term_start"], "new_term_start")
            agree_date = _pdate(values["agreement_date"],
                                "agreement_date")
            event = b4_register_event(
                db, actor, subject_type="LEASE", subject_id=lease_id,
                event_kind="CONCLUSION_RENEWAL",
                payload={"agreement_evidence_ref":
                         values["agreement_evidence_ref"],
                         "new_term_start": str(new_start)},
                request_key=f"B4-RENEW-{lease_id}-{new_start}",
                fact_date=agree_date)
            versions = db.execute(
                """SELECT * FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                   ORDER BY terms_version DESC LIMIT 1""",
                (TENANT_ID, lease_id)).fetchall()
            prev = versions[0] if versions else None
            if prev is not None and prev["effective_to"] is None:
                update(db, actor, "lease_terms_versions", prev,
                       dict(effective_to=new_start))
            seq_row = db.execute(
                """SELECT COALESCE(MAX(amendment_seq),0) AS n
                   FROM lease_amendments WHERE tenant_id=?
                     AND contract_id=?""",
                (TENANT_ID, lease_id)).fetchone()
            amendment_id = insert(db, actor, "lease_amendments", dict(
                contract_id=lease_id,
                amendment_seq=int(seq_row["n"]) + 1,
                change_type="TERM", approval_status="CONFIRMED",
                before_snapshot=(prev["terms_snapshot"] if prev
                                 else "{}"),
                after_snapshot=json.dumps(values["new_terms_snapshot"],
                                          ensure_ascii=False),
                reason="RENEWAL_AGREEMENT",
                confirmed_by=actor.user_id,
                effective_date=new_start,
                created_actor_type="USER"))
            version_id = insert(db, actor, "lease_terms_versions", dict(
                contract_id=lease_id,
                terms_version=(prev["terms_version"] + 1 if prev else 1),
                terms_snapshot=json.dumps(values["new_terms_snapshot"],
                                          ensure_ascii=False),
                effective_from=new_start, effective_to=None,
                source_amendment_id=amendment_id,
                supersedes_version_id=(prev["id"] if prev else None),
                version_status="EFFECTIVE", source="RENEWAL_AGREEMENT",
                source_kind="RENEWAL_AGREEMENT", legal_source_ref=None,
                generation_path="NORMAL", created_actor_type="USER"))
            task = None
            fee = values.get("renewal_fee")
            if fee:
                task = create_task(db, actor, event,
                                   "RENEWAL_FEE_GENERATION")
                details = {"renewal_fee": fee,
                           "new_term_start": str(new_start),
                           "terms_version_id": version_id}
                db.execute(
                    """UPDATE post_event_tasks SET payload_json=?
                       WHERE tenant_id=? AND id=?""",
                    (json.dumps(details, ensure_ascii=False),
                     TENANT_ID, task["id"]))
                task = get(db, "post_event_tasks", task["id"])
            audit105(db, actor, "g105.b4.renewal_agreement",
                     "leases", lease_id, ref=f"event:{event['id']}")
            return {"agreement_event_id": event["id"],
                    "amendment_id": amendment_id,
                    "terms_version_id": version_id,
                    "renewal_fee_task": task}

        return write(operation)

    @router.post("/renewal-fee-tasks/{task_id}/run")
    def b4_run_renewal_fee_task(task_id: int, payload: dict,
                                actor=Depends(manager)):
        body_of(payload, ())

        def operation(db):
            task = get(db, "post_event_tasks", task_id, lock=True)
            if task["task_kind"] != "RENEWAL_FEE_GENERATION":
                invalid("更新料生成タスクではありません")
            if task["status"] == "COMPLETED":
                return {"task_id": task_id, "status": "COMPLETED",
                        "idempotent_replay": True}
            details = _jload(task["payload_json"], {}) or {}
            if not details:
                # Legacy rows written before migration v26 carried the
                # payload in last_error; read them, never write there.
                details = _jload(task["last_error"], {}) or {}
            fee = details.get("renewal_fee") or {}
            event = get(db, "lifecycle_events",
                        int(task["source_event_id"]))
            lease = b4_lock_lease(db, int(event["subject_id"]))
            new_start = _pdate(details.get("new_term_start"),
                               "new_term_start")
            service_month = new_start.replace(day=1)
            if b4_month_closed(db, service_month):
                return {"task_id": task_id, "status": "PENDING",
                        "deferred": "CLOSED_MONTH",
                        "charge_id": None}
            for field in ("amount", "due_date"):
                if fee.get(field) is None:
                    invalid(f"更新料の前提が不足しています（{field}）")
            contract = b4_management_contract(db, lease, new_start)
            if contract is None:
                invalid("有効な管理契約がありません")
            charge, created = b4_create_charge(
                db, actor, lease=lease, charge_code="RENEWAL",
                amount=int(fee["amount"]), service_month=service_month,
                due_date=_pdate(fee["due_date"], "due_date"),
                source_type="RENEWAL_FEE",
                source_reference=(
                    f"renewal-fee:{lease['id']}:{new_start}"),
                creditor_party_id=contract["owner_party_id"],
                creditor_source="ORIGINAL_LANDLORD",
                terms_version_id=details.get("terms_version_id"))
            update(db, actor, "post_event_tasks", task,
                   dict(status="COMPLETED", resolved_at=_now()))
            audit105(db, actor, "g105.b4.renewal_fee.run",
                     "rent_charges", charge["id"],
                     ref=f"task:{task_id}")
            return {"task_id": task_id, "status": "COMPLETED",
                    "charge_id": charge["id"], "created": created,
                    "amount": charge["amount"]}

        return write(operation)

    # -- spec 8.3: management handover checklist (versioned) ------------
    @router.post("/management-contracts/{contract_id}/handover-checklists",
                 status_code=201)
    def b4_handover_checklist(contract_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, (
            "successor_contract_id", "unsettled_funds_responsibility",
            "evidence_locations", "lease_refs",
            "responsibility_cutoff_at"),
            required=("responsibility_cutoff_at",))

        def operation(db):
            contract = get(db, "management_contracts", contract_id,
                           lock=True)
            count = db.execute(
                """SELECT COUNT(*) AS n FROM audit_logs
                   WHERE action='g105.b4.handover_checklist'
                     AND target_type='management_contracts'
                     AND target_id=?""",
                (contract_id,)).fetchone()
            version_no = int(count["n"]) + 1 if count else 1
            record = {
                "contract_id": contract_id, "version": version_no,
                "successor_contract_id": values.get(
                    "successor_contract_id"),
                "unsettled_funds_responsibility": values.get(
                    "unsettled_funds_responsibility"),
                "evidence_locations": values.get("evidence_locations"),
                "lease_refs": values.get("lease_refs"),
                "responsibility_cutoff_at": values[
                    "responsibility_cutoff_at"],
                "obligations_auto_transferred": False,
            }
            audit105(db, actor, "g105.b4.handover_checklist",
                     "management_contracts", contract_id, ref=record)
            return {"checklist": record,
                    "note": "旧管理契約の義務は新契約へ自動移転せず、"
                            "元の責任連鎖で追跡を続けます"}

        return write(operation)

    @router.get("/management-contracts/{contract_id}/handover-checklists",
                dependencies=[Depends(g105_read)])
    def b4_list_handover_checklists(contract_id: int):
        with connect() as db:
            rows = db.execute(
                """SELECT detail FROM audit_logs
                   WHERE action='g105.b4.handover_checklist'
                     AND target_type='management_contracts'
                     AND target_id=? ORDER BY id""",
                (contract_id,)).fetchall()
            out = []
            for row in rows:
                detail = _jload(row["detail"], {}) or {}
                if detail.get("ref"):
                    out.append(detail["ref"])
            return {"checklists": out}

    # -- spec 10: lease_parties ------------------------------------------
    def b4_mirror_recalc(db, actor, lease, on_date):
        primary = b4_primary_party_row(db, lease["id"], on_date)
        guarantor = db.execute(
            """SELECT * FROM lease_parties WHERE tenant_id=?
               AND lease_id=? AND party_role='GUARANTOR'
               AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
               ORDER BY valid_from, id LIMIT 1""",
            (TENANT_ID, lease["id"], on_date, on_date)).fetchone()
        updates = {}
        new_tenant = (primary["party_id"] if primary
                      else lease["tenant_party_id"])
        new_guarantor = (guarantor["party_id"] if guarantor else None)
        if new_tenant != lease["tenant_party_id"]:
            updates["tenant_party_id"] = new_tenant
        if new_guarantor != lease["guarantor_party_id"]:
            updates["guarantor_party_id"] = new_guarantor
        if updates:
            update(db, actor, "leases", lease, updates)
        return {"tenant_party_id": new_tenant,
                "guarantor_party_id": new_guarantor,
                "changed": bool(updates)}

    @router.post("/leases/{lease_id}/parties", status_code=201)
    def b4_register_lease_party(lease_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(payload, (
            "party_id", "party_role", "is_primary", "valid_from",
            "valid_to", "notes", "close_previous_primary"),
            required=("party_id", "party_role", "valid_from"))
        if values["party_role"] not in (
                "LESSEE", "CO_OCCUPANT", "GUARANTOR",
                "EMERGENCY_CONTACT", "CORPORATE_RESIDENT"):
            invalid("party_role が正しくありません")

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            valid_from = _pdate(values["valid_from"], "valid_from")
            valid_to = _pdate(values.get("valid_to"), "valid_to")
            overlap = db.execute(
                """SELECT * FROM lease_parties WHERE tenant_id=?
                   AND lease_id=? AND party_id=? AND party_role=?
                   AND valid_from<? AND (valid_to IS NULL OR valid_to>?)
                   LIMIT 1""",
                (TENANT_ID, lease_id, int(values["party_id"]),
                 values["party_role"],
                 valid_to or date(9999, 12, 31), valid_from)).fetchone()
            if overlap is not None:
                conflict("同一 party・同一 role の期間重叠は禁止です")
            is_primary = 1 if values.get("is_primary") else 0
            if is_primary and values["party_role"] == "LESSEE":
                # Uniqueness is a PERIOD invariant: any primary whose
                # period overlaps the new row's period conflicts, not
                # only the primary current at valid_from (a backdated
                # primary would otherwise overlap the incumbent from
                # the incumbent's start).
                current = db.execute(
                    """SELECT * FROM lease_parties WHERE tenant_id=?
                       AND lease_id=? AND party_role='LESSEE'
                       AND is_primary=1
                       AND valid_from<?
                       AND (valid_to IS NULL OR valid_to>?)
                       ORDER BY valid_from DESC, id DESC LIMIT 1""",
                    (TENANT_ID, lease_id,
                     valid_to or date(9999, 12, 31),
                     valid_from)).fetchone()
                if current is not None and int(
                        current["party_id"]) != int(values["party_id"]):
                    if not values.get("close_previous_primary"):
                        conflict("有効期間内の主借主は正確に 1 名です"
                                 "（空档・重複を作らないため、前任の"
                                 "閉鎖と同一事務で登録してください）")
                    if current["valid_from"] >= valid_from:
                        conflict("前任の主借主期間と重なります")
                    update(db, actor, "lease_parties", current,
                           dict(valid_to=valid_from))
            row_id = insert(db, actor, "lease_parties", dict(
                lease_id=lease_id, party_id=int(values["party_id"]),
                party_role=values["party_role"], is_primary=is_primary,
                valid_from=valid_from, valid_to=valid_to,
                notes=values.get("notes"), created_actor_type="USER"))
            mirrors = b4_mirror_recalc(db, actor, lease, valid_from)
            audit105(db, actor, "g105.b4.lease_parties.register",
                     "lease_parties", row_id)
            return {"party_row": get(db, "lease_parties", row_id),
                    "mirrors": mirrors}

        return write(operation)

    @router.get("/leases/{lease_id}/parties",
                dependencies=[Depends(g105_read)])
    def b4_list_lease_parties(lease_id: int):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM lease_parties WHERE tenant_id=?
                   AND lease_id=? ORDER BY valid_from, id""",
                (TENANT_ID, lease_id)).fetchall()
            return {"parties": rows}

    @router.get("/leases/{lease_id}/parties/first-guarantor",
                dependencies=[Depends(g105_read)])
    def b4_first_guarantor(lease_id: int, on: str = None):
        with connect() as db:
            on_date = _pdate(on, "on") if on else date.today()
            row = db.execute(
                """SELECT * FROM lease_parties WHERE tenant_id=?
                   AND lease_id=? AND party_role='GUARANTOR'
                   AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
                   ORDER BY valid_from, id LIMIT 1""",
                (TENANT_ID, lease_id, on_date, on_date)).fetchone()
            if row is None:
                return {"first_guarantor": None,
                        "no_guarantor_is_normal": True}
            return {"first_guarantor": row,
                    "no_guarantor_is_normal": False}

    @router.post("/leases/{lease_id}/parties/primary-contact")
    def b4_primary_contact_change(lease_id: int, payload: dict,
                                  actor=Depends(manager)):
        values = body_of(payload, ("party_id", "effective_date"),
                         required=("party_id", "effective_date"))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            eff = _pdate(values["effective_date"], "effective_date")
            member = db.execute(
                """SELECT * FROM lease_parties WHERE tenant_id=?
                   AND lease_id=? AND party_id=? AND party_role='LESSEE'
                   AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)
                   LIMIT 1""",
                (TENANT_ID, lease_id, int(values["party_id"]), eff, eff)
            ).fetchone()
            if member is None:
                conflict("契約主体そのものの交代は is_primary 変更では"
                         "行いません（法的事実の記録が必要です）")
            current = b4_primary_party_row(db, lease_id, eff)
            if current is not None and int(current["id"]) != int(
                    member["id"]):
                update(db, actor, "lease_parties", current,
                       dict(is_primary=0))
            if not member["is_primary"]:
                member = get(db, "lease_parties", member["id"])
                update(db, actor, "lease_parties", member,
                       dict(is_primary=1))
            mirrors = b4_mirror_recalc(db, actor, lease, eff)
            audit105(db, actor, "g105.b4.lease_parties.primary_contact",
                     "lease_parties", member["id"])
            return {"primary_party_row": get(db, "lease_parties",
                                             member["id"]),
                    "mirrors": mirrors,
                    "subject_changed": False}

        return write(operation)

    @router.post("/leases/{lease_id}/parties/subject-change")
    def b4_subject_change(lease_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, (
            "new_party_id", "effective_date", "basis_event_id",
            "determination_id"),
            required=("new_party_id", "effective_date"))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            eff = _pdate(values["effective_date"], "effective_date")
            legal_fact = False
            if values.get("basis_event_id"):
                event = get(db, "lifecycle_events",
                            int(values["basis_event_id"]))
                legal_fact = event["event_kind"] in (
                    "SUCCESSION", "CONCLUSION_CHANGE",
                    "CONCLUSION_RENEWAL") \
                    and event["confirmation_status"] == "CONFIRMED"
            if values.get("determination_id"):
                det = get(db, "legal_determinations",
                          int(values["determination_id"]))
                legal_fact = legal_fact or (
                    det["determination_status"] == "CONFIRMED_EFFECTIVE")
            if not legal_fact:
                conflict("主体交代は合意・承継・新規契約の法的事実"
                         "（§2 イベント＋legal_determinations）"
                         "なしには行いません")
            current = b4_primary_party_row(db, lease_id, eff)
            if current is not None:
                update(db, actor, "lease_parties", current,
                       dict(valid_to=eff))
            row_id = insert(db, actor, "lease_parties", dict(
                lease_id=lease_id, party_id=int(values["new_party_id"]),
                party_role="LESSEE", is_primary=1, valid_from=eff,
                valid_to=None, notes="SUBJECT_CHANGE",
                created_actor_type="USER"))
            mirrors = b4_mirror_recalc(db, actor, lease, eff)
            audit105(db, actor, "g105.b4.lease_parties.subject_change",
                     "lease_parties", row_id)
            return {"party_row": get(db, "lease_parties", row_id),
                    "mirrors": mirrors,
                    "historical_charges_unchanged": True}

        return write(operation)

    @router.post("/leases/{lease_id}/parties/reconcile-mirrors")
    def b4_reconcile_mirrors(lease_id: int, payload: dict,
                             actor=Depends(manager)):
        values = body_of(payload, ("on_date",), required=("on_date",))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            on_date = _pdate(values["on_date"], "on_date")
            before = {"tenant_party_id": lease["tenant_party_id"],
                      "guarantor_party_id": lease["guarantor_party_id"]}
            mirrors = b4_mirror_recalc(db, actor, lease, on_date)
            mirrors["before"] = before
            mirrors["repaired"] = mirrors["changed"]
            audit105(db, actor, "g105.b4.lease_parties.reconcile",
                     "leases", lease_id)
            return mirrors

        return write(operation)

    # -- PATCH-02-03: snapshot corrections (append-only references) -----
    @router.get("/charges/{charge_id}/responsibility",
                dependencies=[Depends(g105_read)])
    def b4_charge_responsibility(charge_id: int):
        with connect() as db:
            charge = get(db, "rent_charges", charge_id)
            corrections = _jload(charge["snapshot_corrections"], []) \
                or []
            portions = []
            corrected_total = 0
            for corr in corrections:
                portions.append({
                    "amount_portion": corr.get("amount_portion"),
                    "creditor_party_id": corr.get(
                        "new_creditor_party_id"),
                    "creditor_source": corr.get("new_creditor_source"),
                    "effective_date": corr.get("effective_date"),
                    "basis_fact_ref": corr.get("basis_fact_ref")})
                corrected_total += int(corr.get("amount_portion") or 0)
            remainder = int(charge["amount"]) - corrected_total
            if remainder > 0:
                portions.append({
                    "amount_portion": remainder,
                    "creditor_party_id": charge["creditor_party_id"],
                    "creditor_source": charge["creditor_source"],
                    "effective_date": None, "basis_fact_ref": None})
            return {
                "charge_id": charge_id,
                "snapshot": {
                    "debtor_party_id": charge["debtor_party_id"],
                    "debtor_lease_party_id": charge[
                        "debtor_lease_party_id"],
                    "creditor_party_id": charge["creditor_party_id"],
                    "creditor_source": charge["creditor_source"],
                    "snapshot_terms_version_id": charge[
                        "snapshot_terms_version_id"]},
                "corrections": corrections,
                "current_attribution": portions}

    @router.post("/charges/{charge_id}/snapshot-corrections",
                 status_code=201)
    def b4_snapshot_correction(charge_id: int, payload: dict,
                               actor=Depends(manager)):
        values = body_of(payload, (
            "basis_fact_ref", "effective_date", "new_creditor_party_id",
            "new_creditor_source", "amount_portion"),
            required=("basis_fact_ref", "effective_date",
                      "new_creditor_party_id", "new_creditor_source",
                      "amount_portion"))
        if values["new_creditor_source"] not in B4_CREDITOR_SOURCES:
            invalid("creditor_source は正式値域 4 値のみです"
                    "（OWNER_PARTY は存在しません）")

        def operation(db):
            charge = get(db, "rent_charges", charge_id, lock=True)
            if charge["debtor_party_id"] is None:
                invalid("責任スナップショットを持たない charge には"
                        "更正参照を追記できません")
            corrections = _jload(charge["snapshot_corrections"], []) \
                or []
            total = sum(int(c.get("amount_portion") or 0)
                        for c in corrections)
            if total + int(values["amount_portion"]) > int(
                    charge["amount"]):
                conflict("更正片段の累計が charge 金額を超えます")
            record = {
                "basis_fact_ref": values["basis_fact_ref"],
                "effective_date": values["effective_date"],
                "previous_creditor_party_id": charge[
                    "creditor_party_id"],
                "previous_creditor_source": charge["creditor_source"],
                "new_creditor_party_id": int(
                    values["new_creditor_party_id"]),
                "new_creditor_source": values["new_creditor_source"],
                "amount_portion": int(values["amount_portion"]),
            }
            corrections.append(record)
            db.execute(
                """UPDATE rent_charges SET snapshot_corrections=?
                   WHERE tenant_id=? AND id=?""",
                (json.dumps(corrections, ensure_ascii=False),
                 TENANT_ID, charge_id))
            audit105(db, actor, "g105.b4.snapshot_correction",
                     "rent_charges", charge_id,
                     ref=values["basis_fact_ref"])
            return {"charge_id": charge_id, "correction": record,
                    "snapshot_unchanged": True}

        return write(operation)

    # -- spec 10/11: personal guarantee terms ----------------------------
    @router.post("/personal-guarantee-terms", status_code=201)
    def b4_create_personal_guarantee(payload: dict,
                                     actor=Depends(manager)):
        values = body_of(payload, (
            "lease_id", "guarantor_party_id", "scope", "limit_amount",
            "evidence_ref", "valid_from", "valid_to", "status"),
            required=("lease_id", "guarantor_party_id", "evidence_ref",
                      "valid_from"))
        _check_refs(values, {"evidence_ref": "FILE_ID"})

        def operation(db):
            lease = b4_lock_lease(db, int(values["lease_id"]))
            get(db, "parties", int(values["guarantor_party_id"]))
            row_id = insert(db, actor, "personal_guarantee_terms", dict(
                lease_id=lease["id"],
                guarantor_party_id=int(values["guarantor_party_id"]),
                scope=values.get("scope"),
                limit_amount=values.get("limit_amount"),
                evidence_ref=values["evidence_ref"],
                valid_from=_pdate(values["valid_from"], "valid_from"),
                valid_to=_pdate(values.get("valid_to"), "valid_to"),
                status=values.get("status") or "ACTIVE",
                created_actor_type="USER"))
            audit105(db, actor, "g105.b4.personal_guarantee.create",
                     "personal_guarantee_terms", row_id)
            return get(db, "personal_guarantee_terms", row_id)

        return write(operation)

    @router.get("/personal-guarantee-terms",
                dependencies=[Depends(g105_read)])
    def b4_list_personal_guarantees(lease_id: int = None):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM personal_guarantee_terms
                   WHERE tenant_id=? AND (? IS NULL OR lease_id=?)
                   ORDER BY id""",
                (TENANT_ID, lease_id, lease_id)).fetchall()
            return {"terms": rows}

    @router.get("/leases/{lease_id}/guarantor-effects",
                dependencies=[Depends(g105_read)])
    def b4_guarantor_effects(lease_id: int, on: str = None):
        with connect() as db:
            on_date = _pdate(on, "on") if on else date.today()
            parties = db.execute(
                """SELECT * FROM lease_parties WHERE tenant_id=?
                   AND lease_id=? AND party_role='GUARANTOR'
                   ORDER BY valid_from, id""",
                (TENANT_ID, lease_id)).fetchall()
            out = []
            for row in parties:
                terms = db.execute(
                    """SELECT * FROM personal_guarantee_terms
                       WHERE tenant_id=? AND lease_id=?
                         AND guarantor_party_id=? AND status='ACTIVE'
                         AND valid_from<=?
                         AND (valid_to IS NULL OR valid_to>?)
                       ORDER BY id""",
                    (TENANT_ID, lease_id, row["party_id"], on_date,
                     on_date)).fetchall()
                out.append({
                    "party_id": row["party_id"],
                    "contact_registered": True,
                    "guarantee_effect": bool(terms),
                    "personal_guarantee_terms": terms,
                    "subrogation_claim_eligible": False})
            return {"guarantors": out, "as_of": str(on_date)}

    # -- spec 11: guarantee contracts successor rows ---------------------
    @router.post("/guarantee-contracts/{row_id}/successor",
                 status_code=201)
    def b4_guarantee_successor(row_id: int, payload: dict,
                               actor=Depends(manager)):
        values = body_of(payload, (
            "start_date", "end_date", "old_end_date", "coverage_scope",
            "coverage_limit_amount", "contract_number",
            "guarantee_fee_charge_type_id"),
            required=("start_date", "old_end_date"))

        def operation(db):
            old = get(db, "guarantee_contracts", row_id, lock=True)
            start = _pdate(values["start_date"], "start_date")
            old_end = _pdate(values["old_end_date"], "old_end_date")
            if old_end >= start:
                invalid("旧行の真実の終了日は後継の開始日より前です")
            update(db, actor, "guarantee_contracts", old,
                   dict(end_date=old_end))
            new_id = insert(db, actor, "guarantee_contracts", dict(
                lease_id=old["lease_id"],
                guarantor_party_id=old["guarantor_party_id"],
                contract_number=values.get("contract_number"),
                coverage_scope=(values.get("coverage_scope")
                                or old["coverage_scope"]),
                coverage_limit_amount=values.get(
                    "coverage_limit_amount",
                    old["coverage_limit_amount"]),
                guarantee_fee_charge_type_id=values.get(
                    "guarantee_fee_charge_type_id",
                    old["guarantee_fee_charge_type_id"]),
                start_date=start,
                end_date=_pdate(values.get("end_date"), "end_date"),
                status="ACTIVE", successor_of_id=old["id"],
                created_actor_type="USER"))
            audit105(db, actor, "g105.b4.guarantee.successor",
                     "guarantee_contracts", new_id,
                     ref=f"predecessor:{row_id}")
            return {"predecessor": get(db, "guarantee_contracts",
                                       row_id),
                    "successor": get(db, "guarantee_contracts", new_id)}

        return write(operation)

    @router.get("/guarantee-contracts/state",
                dependencies=[Depends(g105_read)])
    def b4_guarantee_state(lease_id: int):
        with connect() as db:
            lease = get(db, "leases", lease_id)
            today = date.today()
            rows = db.execute(
                """SELECT * FROM guarantee_contracts WHERE tenant_id=?
                   AND lease_id=? ORDER BY start_date, id""",
                (TENANT_ID, lease_id)).fetchall()
            active = [r for r in rows if r["status"] == "ACTIVE"
                      and r["start_date"] <= today
                      and (r["end_date"] is None
                           or r["end_date"] >= today)]
            future = [r for r in rows if r["status"] == "ACTIVE"
                      and r["start_date"] > today]
            expired = [r for r in rows if r["status"] == "ACTIVE"
                       and r["end_date"] is not None
                       and r["end_date"] < today]
            version = db.execute(
                """SELECT terms_snapshot FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND version_status<>'SUPERSEDED'
                     AND effective_from<=?
                     AND (effective_to IS NULL OR effective_to>?)
                   ORDER BY effective_from DESC LIMIT 1""",
                (TENANT_ID, lease_id, today, today)).fetchone()
            snapshot = _jload(
                version["terms_snapshot"], {}) if version else {}
            required = (snapshot or {}).get("guarantee_required")
            if active:
                state = "ACTIVE"
            elif future:
                state = "PENDING_RENEWAL"
            elif expired:
                state = "EXPIRED"
            elif required is False:
                state = "NOT_REQUIRED"
            elif rows:
                state = "EXPIRED"
            else:
                state = "UNKNOWN"
            return {"lease_id": lease_id, "display_state": state,
                    "absence_is_not_anomaly": state in (
                        "NOT_REQUIRED", "UNKNOWN"),
                    "contracts": rows}

    @router.get("/guarantee-contracts/expiring",
                dependencies=[Depends(g105_read)])
    def b4_guarantee_expiring():
        with connect() as db:
            today = date.today()
            horizon = today.replace(day=1) + timedelta(days=62)
            rows = db.execute(
                """SELECT * FROM guarantee_contracts WHERE tenant_id=?
                   AND status='ACTIVE' AND end_date IS NOT NULL
                   AND end_date>=? AND end_date<=? ORDER BY end_date""",
                (TENANT_ID, today, horizon)).fetchall()
            return {"expiring_within_one_month": [
                r for r in rows
                if (r["end_date"] - today).days <= 31]}

    # -- spec 11 + PATCH-03-06: guarantee fee facts -----------------------
    def b4_normalize_notice_ref(raw):
        return re.sub(r"\s+", "", str(raw)).upper()

    @router.post("/guarantee-fee-facts", status_code=201)
    def b4_create_fee_fact(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "guarantee_contract_id", "fee_kind", "amount",
            "basis_evidence_ref", "fee_notice", "fee_notice_ref",
            "period_ref", "obligor_party_id", "creditor_party_id",
            "collector_party_id"),
            required=("guarantee_contract_id", "fee_kind", "amount",
                      "basis_evidence_ref", "fee_notice_ref",
                      "period_ref", "obligor_party_id"))
        _check_refs(values, {"basis_evidence_ref": "FILE_ID"})
        if values.get("fee_notice"):
            _check_refs(values, {"fee_notice": "FILE_ID"})
        if values["fee_kind"] not in ("INITIAL", "RENEWAL"):
            invalid("fee_kind は INITIAL / RENEWAL です")

        def operation(db):
            contract = get(db, "guarantee_contracts",
                           int(values["guarantee_contract_id"]),
                           lock=True)
            normalized = b4_normalize_notice_ref(
                values["fee_notice_ref"])
            key = (f"guarantee-fee:{normalized}:{values['fee_kind']}"
                   f":{values['period_ref']}")
            existing = db.execute(
                """SELECT * FROM guarantee_fee_facts WHERE tenant_id=?
                   AND idempotency_key=?""",
                (TENANT_ID, key)).fetchone()
            if existing is not None:
                view = dict(existing)
                view["idempotent_replay"] = True
                return view
            creditor = values.get("creditor_party_id") or \
                contract["guarantor_party_id"]
            row_id = insert(db, actor, "guarantee_fee_facts", dict(
                guarantee_contract_id=contract["id"],
                fee_kind=values["fee_kind"],
                amount=int(values["amount"]),
                basis_evidence_ref=values["basis_evidence_ref"],
                fee_notice=values.get("fee_notice"),
                fee_notice_ref=normalized,
                period_ref=values["period_ref"],
                obligor_party_id=int(values["obligor_party_id"]),
                creditor_party_id=int(creditor),
                collector_party_id=values.get("collector_party_id"),
                status="CONFIRMED", evidence_status="PENDING",
                confirmed_by=None, charge_id=None,
                idempotency_key=key, created_actor_type="USER"))
            audit105(db, actor, "g105.b4.guarantee_fee_fact.create",
                     "guarantee_fee_facts", row_id, ref=key)
            return get(db, "guarantee_fee_facts", row_id)

        return write(operation)

    def b4_generate_fee_charge(db, actor, fact):
        lease_row = db.execute(
            """SELECT lease_id FROM guarantee_contracts
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, fact["guarantee_contract_id"])).fetchone()
        lease = b4_lock_lease(db, int(lease_row["lease_id"]))
        period_ref = str(fact["period_ref"])
        try:
            service_month = date.fromisoformat(period_ref[:10])
        except ValueError:
            try:
                # A bare YYYY-MM period reference denotes that month.
                service_month = date.fromisoformat(period_ref + "-01")
            except ValueError:
                invalid("period_ref から対象月を特定できません")
        service_month = service_month.replace(day=1)
        if b4_month_closed(db, service_month):
            record_reconciliation(
                db, actor, f"GUARANTEE_FEE_CHARGE:{fact['id']}",
                f"guarantee_fee_fact:{fact['id']}",
                "GUARANTEE_FEE_CHARGE_DEFERRED",
                "CLOSED month: charge generation carried to the "
                "next open month via post_event_tasks",
                fact_ref=f"fee-fact:{fact['id']}")
            task_row = db.execute(
                """SELECT * FROM post_event_tasks WHERE tenant_id=?
                   AND source_event_id=? AND task_kind=
                   'GUARANTEE_FEE_CHARGE'""",
                (TENANT_ID, fact["id"])).fetchone()
            if task_row is None:
                insert(db, actor, "post_event_tasks", dict(
                    source_event_id=fact["id"],
                    task_kind="GUARANTEE_FEE_CHARGE", status="PENDING",
                    attempt_count=0, created_actor_type="USER"))
            return None
        due = service_month.replace(
            day=min(lease["payment_due_day"],
                    monthrange(service_month.year,
                               service_month.month)[1]))
        charge, _created = b4_create_charge(
            db, actor, lease=lease, charge_code="GUARANTEE_FEE",
            amount=int(fact["amount"]), service_month=service_month,
            due_date=due, source_type="GUARANTEE_FEE",
            source_reference=fact["idempotency_key"],
            creditor_party_id=int(fact["creditor_party_id"]),
            creditor_source="GUARANTEE_FEE_ORIGINAL")
        update(db, actor, "guarantee_fee_facts", fact,
               dict(charge_id=charge["id"]))
        return charge

    @router.post("/guarantee-fee-facts/{row_id}/confirm")
    def b4_confirm_fee_fact(row_id: int, payload: dict,
                            actor=Depends(hq)):
        body_of(payload, ())

        def operation(db):
            fact = get(db, "guarantee_fee_facts", row_id, lock=True)
            if fact["evidence_status"] == "CONFIRMED":
                view = dict(fact)
                view["idempotent_replay"] = True
                return view
            if fact["created_by"] is not None and int(
                    fact["created_by"]) == int(actor.user_id):
                conflict("料金事実の確認は起票者と別の hq_finance が"
                         "行います")
            if fact["status"] != "CONFIRMED":
                conflict("取消・訂正済みの料金事実は確認できません")
            update(db, actor, "guarantee_fee_facts", fact, dict(
                evidence_status="CONFIRMED",
                confirmed_by=actor.user_id))
            fact = get(db, "guarantee_fee_facts", row_id)
            charge = b4_generate_fee_charge(db, actor, fact)
            audit105(db, actor, "g105.b4.guarantee_fee_fact.confirm",
                     "guarantee_fee_facts", row_id)
            view = dict(get(db, "guarantee_fee_facts", row_id))
            view["charge_id"] = (charge["id"] if charge
                                 else view["charge_id"])
            view["charge_deferred_to_post_event_task"] = charge is None
            return view

        return write(operation)

    @router.post("/guarantee-fee-facts/{row_id}/charge-task/run")
    def b4_run_fee_charge_task(row_id: int, payload: dict,
                               actor=Depends(manager)):
        body_of(payload, ())

        def operation(db):
            fact = get(db, "guarantee_fee_facts", row_id, lock=True)
            if fact["evidence_status"] != "CONFIRMED":
                conflict("証拠確認済みの料金事実のみ charge を"
                         "生成します")
            if fact["charge_id"] is not None:
                return {"fact_id": row_id,
                        "charge_id": fact["charge_id"],
                        "idempotent_replay": True}
            charge = b4_generate_fee_charge(db, actor, fact)
            if charge is None:
                return {"fact_id": row_id, "charge_id": None,
                        "deferred": "CLOSED_MONTH"}
            task_row = db.execute(
                """SELECT * FROM post_event_tasks WHERE tenant_id=?
                   AND source_event_id=? AND task_kind=
                   'GUARANTEE_FEE_CHARGE'""",
                (TENANT_ID, row_id)).fetchone()
            if task_row is not None:
                update(db, actor, "post_event_tasks", task_row,
                       dict(status="COMPLETED", resolved_at=_now()))
            return {"fact_id": row_id, "charge_id": charge["id"]}

        return write(operation)

    @router.post("/guarantee-fee-facts/{row_id}/cancel")
    def b4_cancel_fee_fact(row_id: int, payload: dict,
                           actor=Depends(executive)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            fact = get(db, "guarantee_fee_facts", row_id, lock=True)
            if fact["status"] != "CONFIRMED":
                conflict("既に取消・訂正済みです")
            update(db, actor, "guarantee_fee_facts", fact,
                   dict(status="CANCELLED"))
            charge_corrected = False
            if fact["charge_id"] is not None:
                charge = get(db, "rent_charges",
                             int(fact["charge_id"]), lock=True)
                if charge["status"] != "CANCELLED":
                    update(db, actor, "rent_charges", charge, dict(
                        status="CANCELLED",
                        cancellation_reason=(
                            f"guarantee fee fact cancelled: "
                            f"{values['reason']}")))
                    charge_corrected = True
            obligation = db.execute(
                """SELECT * FROM guarantee_fee_remittance_obligations
                   WHERE tenant_id=? AND fee_fact_id=?""",
                (TENANT_ID, row_id)).fetchone()
            correction = None
            if obligation is not None:
                bal = b4_collection_balance(db, obligation["id"])
                if bal["remitted_out"] > 0:
                    correction = b4_append_collection(
                        db, actor, fact_id=row_id,
                        obligation_id=obligation["id"],
                        entry_kind="REVERSAL", amount=0,
                        signed_amount=0,
                        basis_ref=(f"RECORD_REF:guarantee-correction:"
                                   f"fact:{row_id}"),
                        evidence_ref=None)
                    update(db, actor,
                           "guarantee_fee_remittance_obligations",
                           obligation, dict(status="CORRECTION"))
                elif bal["L"] > 0:
                    correction = {"refund_path_amount": bal["L"],
                                  "route": "COLLECTION_TO_OBLIGOR"}
            audit105(db, actor, "g105.b4.guarantee_fee_fact.cancel",
                     "guarantee_fee_facts", row_id,
                     ref=values["reason"])
            return {"fact_id": row_id, "status": "CANCELLED",
                    "charge_corrected": charge_corrected,
                    "remittance_correction": correction}

        return write(operation)

    @router.get("/guarantee-fee-facts/{row_id}",
                dependencies=[Depends(g105_read)])
    def b4_get_fee_fact(row_id: int):
        with connect() as db:
            return get(db, "guarantee_fee_facts", row_id)

    # -- PATCH-03-06: collections + remittance obligations --------------
    def b4_append_collection(db, actor, *, fact_id, obligation_id,
                             entry_kind, amount, signed_amount,
                             basis_ref=None, evidence_ref=None):
        row_id = insert(db, actor, "collection_detail", dict(
            fee_fact_id=fact_id, obligation_id=obligation_id,
            entry_kind=entry_kind, amount=amount,
            signed_amount=signed_amount, evidence_ref=evidence_ref,
            basis_ref=basis_ref, created_actor_type="USER"))
        return get(db, "collection_detail", row_id)

    def b4_collection_balance(db, obligation_id):
        row = db.execute(
            """SELECT COALESCE(SUM(signed_amount),0) AS ledger_l,
                      COALESCE(SUM(CASE WHEN entry_kind=
                          'REMITTANCE_OUT' THEN amount ELSE 0 END),0)
                          AS remitted_out
               FROM collection_detail
               WHERE tenant_id=? AND obligation_id=?""",
            (TENANT_ID, obligation_id)).fetchone()
        obligation = get(db, "guarantee_fee_remittance_obligations",
                         obligation_id)
        # Second method: L from the obligation counters --
        # collected - remitted - fee (only once converted) - refunded.
        counter_l = (int(obligation["collected_amount"])
                     - int(obligation["remitted_amount"])
                     - (int(obligation["fee_amount"])
                        if obligation["fee_converted"] else 0)
                     - int(obligation["refunded_amount"]))
        ledger_l = int(row["ledger_l"])
        return {"L": ledger_l, "L_by_counters": counter_l,
                "conservation_agrees": ledger_l == counter_l,
                "remitted_out": int(row["remitted_out"]),
                "H": int(obligation["instructed_amount"]),
                "executable": max(
                    0, ledger_l - int(obligation["instructed_amount"]))}

    @router.post("/guarantee-fee-facts/{row_id}/collections",
                 status_code=201)
    def b4_add_collection(row_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, ("amount", "evidence_ref"),
                         required=("amount", "evidence_ref"))
        _check_refs(values, {"evidence_ref": "FILE_ID"})

        def operation(db):
            fact = get(db, "guarantee_fee_facts", row_id, lock=True)
            if fact["evidence_status"] != "CONFIRMED":
                conflict("証拠確認済みの料金事実でのみ代收します")
            obligation = db.execute(
                """SELECT * FROM guarantee_fee_remittance_obligations
                   WHERE tenant_id=? AND fee_fact_id=? FOR UPDATE""",
                (TENANT_ID, row_id)).fetchone()
            if obligation is None:
                ob_id = insert(
                    db, actor, "guarantee_fee_remittance_obligations",
                    dict(obligation_key=fact["idempotency_key"],
                         fee_fact_id=row_id,
                         creditor_party_id=fact["creditor_party_id"],
                         collected_amount=0, fee_amount=0,
                         fee_converted=0, remitted_amount=0,
                         refunded_amount=0, instructed_amount=0,
                         status="OPEN", created_actor_type="USER"))
                obligation = get(
                    db, "guarantee_fee_remittance_obligations", ob_id)
            entry = b4_append_collection(
                db, actor, fact_id=row_id,
                obligation_id=obligation["id"], entry_kind="RECEIPT",
                amount=int(values["amount"]),
                signed_amount=int(values["amount"]),
                evidence_ref=values["evidence_ref"])
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation, dict(
                       collected_amount=int(obligation[
                           "collected_amount"]) + int(values["amount"])))
            audit105(db, actor, "g105.b4.collection.receipt",
                     "collection_detail", entry["id"])
            balance = b4_collection_balance(db, obligation["id"])
            return {"collection": entry,
                    "obligation_id": obligation["id"],
                    "balance": balance}

        return write(operation)

    @router.get("/guarantee-fee-remittance-obligations/{row_id}/balance",
                dependencies=[Depends(g105_read)])
    def b4_obligation_balance(row_id: int):
        with connect() as db:
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id)
            balance = b4_collection_balance(db, row_id)
            return {"obligation": obligation, "balance": balance}

    @router.post(
        "/guarantee-fee-remittance-obligations/{row_id}/fee-conversion")
    def b4_fee_conversion(row_id: int, payload: dict,
                          actor=Depends(hq)):
        values = body_of(payload, ("fee_amount",),
                         required=("fee_amount",))

        def operation(db):
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id,
                lock=True)
            if obligation["fee_converted"]:
                conflict("取扱手数料の変換は料金事実ごとに 1 回"
                         "のみです")
            fact = get(db, "guarantee_fee_facts",
                       int(obligation["fee_fact_id"]), lock=True)
            lease_row = db.execute(
                """SELECT lease_id FROM guarantee_contracts
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, fact["guarantee_contract_id"])).fetchone()
            b4_lock_lease(db, int(lease_row["lease_id"]))
            bal = b4_collection_balance(db, row_id)
            if int(values["fee_amount"]) > bal["L"]:
                conflict("手数料変換額が代收残高を超えます")
            entry = b4_append_collection(
                db, actor, fact_id=int(obligation["fee_fact_id"]),
                obligation_id=row_id, entry_kind="FEE_CONVERSION",
                amount=int(values["fee_amount"]),
                signed_amount=-int(values["fee_amount"]))
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation, dict(
                       fee_amount=int(values["fee_amount"]),
                       fee_converted=1))
            audit105(db, actor, "g105.b4.collection.fee_conversion",
                     "collection_detail", entry["id"])
            return {"obligation_id": row_id,
                    "fee_amount": int(values["fee_amount"]),
                    "balance": b4_collection_balance(db, row_id)}

        return write(operation)

    @router.post(
        "/guarantee-fee-remittance-obligations/{row_id}/instructions",
        status_code=201)
    def b4_remittance_instruction(row_id: int, payload: dict,
                                  actor=Depends(hq)):
        values = body_of(payload, ("amount",), required=("amount",))

        def operation(db):
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id)
            fact = get(db, "guarantee_fee_facts",
                       int(obligation["fee_fact_id"]))
            lease_row = db.execute(
                """SELECT lease_id FROM guarantee_contracts
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, fact["guarantee_contract_id"])).fetchone()
            # PATCH-03-09 order: parent lease row first, then the
            # obligation row, then the guard/detail re-reads.
            lease = b4_lock_lease(db, int(lease_row["lease_id"]))
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id,
                lock=True)
            fact = get(db, "guarantee_fee_facts",
                       int(obligation["fee_fact_id"]), lock=True)
            # PATCH-03-08 gate at the submission point: the lease's
            # management CONTRACT guard row is locked and the block
            # state re-verified before the instruction is created.
            # (leases carry no contract_id column; the management
            # contract is resolved through the unit assignment.)
            mc = b4_management_contract(db, lease, date.today())
            if mc is None:
                invalid("有効な管理契約がありません")
            guard = lock_block_guard(db, actor, "CONTRACT",
                                     int(mc["id"]))
            if guard["is_blocked"]:
                conflict("阻断中のため匯付指示を発行できません"
                         "（PATCH-03-08）")
            if obligation["instruction_status"] in (
                    "INSTRUCTED", "UNKNOWN"):
                conflict("未結の匯付指示があります")
            bal = b4_collection_balance(db, row_id)
            if int(values["amount"]) > bal["executable"]:
                conflict("可執行残高 max(0, L-H) を超える指示は"
                         "発行できません")
            attempt_key = (f"GF-REMIT:{obligation['obligation_key']}"
                           f":{obligation['attempt_count'] + 1}")
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation, dict(
                       instructed_amount=int(values["amount"]),
                       instruction_status="INSTRUCTED",
                       instruction_created_by=actor.user_id,
                       instruction_approved_by=None,
                       attempt_key=attempt_key,
                       attempt_count=int(obligation["attempt_count"]) + 1,
                       status="INSTRUCTED"))
            audit105(db, actor, "g105.b4.remittance.instruction",
                     "guarantee_fee_remittance_obligations", row_id,
                     ref=attempt_key)
            return {"obligation_id": row_id,
                    "instruction_status": "INSTRUCTED",
                    "amount": int(values["amount"]),
                    "attempt_key": attempt_key,
                    "balance": b4_collection_balance(db, row_id)}

        return write(operation)

    @router.post(
        "/guarantee-fee-remittance-obligations/{row_id}"
        "/instructions/approve")
    def b4_remittance_approve(row_id: int, payload: dict,
                              actor=Depends(executive)):
        body_of(payload, ())

        def operation(db):
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id,
                lock=True)
            if obligation["instruction_status"] != "INSTRUCTED":
                conflict("承認できる匯付指示がありません")
            if obligation["instruction_created_by"] is not None \
                    and int(obligation["instruction_created_by"]) == int(
                        actor.user_id):
                conflict("匯付の承認は起票者と別の executive が"
                         "行います")
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation,
                   dict(instruction_approved_by=actor.user_id))
            audit105(db, actor, "g105.b4.remittance.approve",
                     "guarantee_fee_remittance_obligations", row_id)
            return {"obligation_id": row_id, "approved": True}

        return write(operation)

    @router.post(
        "/guarantee-fee-remittance-obligations/{row_id}"
        "/instructions/record-result")
    def b4_remittance_result(row_id: int, payload: dict,
                             actor=Depends(hq)):
        values = body_of(payload, ("outcome", "bank_evidence_ref"),
                         required=("outcome",))
        if values["outcome"] not in ("OUT_CONFIRMED", "UNKNOWN",
                                     "NOT_SENT"):
            invalid("結果種別が正しくありません")
        if values.get("bank_evidence_ref"):
            _check_refs(values, {"bank_evidence_ref": "FILE_ID"})

        def operation(db):
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id,
                lock=True)
            if obligation["instruction_status"] == "UNKNOWN":
                conflict("UNKNOWN の間は再送せず、結果確認が先行"
                         "します（resolve-unknown を使用）")
            if obligation["instruction_status"] != "INSTRUCTED":
                conflict("結果を記録できる匯付指示がありません")
            if obligation["instruction_approved_by"] is None:
                conflict("承認済みの指示でのみ結果を記録します")
            amount = int(obligation["instructed_amount"])
            fact_id = int(obligation["fee_fact_id"])
            if values["outcome"] == "OUT_CONFIRMED":
                # Attempt, real OUT and liability decrease are bound
                # in this single transaction (PATCH-03-06).
                entry = b4_append_collection(
                    db, actor, fact_id=fact_id, obligation_id=row_id,
                    entry_kind="REMITTANCE_OUT", amount=amount,
                    signed_amount=-amount,
                    evidence_ref=values.get("bank_evidence_ref"))
                remitted = int(obligation["remitted_amount"]) + amount
                collected = int(obligation["collected_amount"])
                fee = int(obligation["fee_amount"]) if obligation[
                    "fee_converted"] else 0
                refunded = int(obligation["refunded_amount"])
                remaining = collected - remitted - fee - refunded
                update(db, actor,
                       "guarantee_fee_remittance_obligations",
                       obligation, dict(
                           remitted_amount=remitted,
                           instructed_amount=0,
                           instruction_status=None,
                           bank_evidence_ref=values.get(
                               "bank_evidence_ref"),
                           execution_handover_id=(
                               f"GF-HOV:{obligation['attempt_key']}"),
                           status=("REMITTED" if remaining == 0
                                   else "PARTIALLY_REMITTED")))
                audit105(db, actor, "g105.b4.remittance.result_out",
                         "collection_detail", entry["id"])
                return {"obligation_id": row_id,
                        "outcome": "OUT_CONFIRMED",
                        "remitted_amount": remitted,
                        "balance": b4_collection_balance(db, row_id)}
            if values["outcome"] == "UNKNOWN":
                update(db, actor,
                       "guarantee_fee_remittance_obligations",
                       obligation, dict(instruction_status="UNKNOWN",
                                        status="UNKNOWN"))
                audit105(db, actor, "g105.b4.remittance.result_unknown",
                         "guarantee_fee_remittance_obligations",
                         row_id)
                return {"obligation_id": row_id, "outcome": "UNKNOWN",
                        "balance": b4_collection_balance(db, row_id)}
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation, dict(instructed_amount=0,
                                    instruction_status=None,
                                    attempt_key=None, status="OPEN"))
            audit105(db, actor, "g105.b4.remittance.result_not_sent",
                     "guarantee_fee_remittance_obligations", row_id)
            return {"obligation_id": row_id, "outcome": "NOT_SENT",
                    "balance": b4_collection_balance(db, row_id)}

        return write(operation)

    @router.post(
        "/guarantee-fee-remittance-obligations/{row_id}"
        "/instructions/resolve-unknown")
    def b4_remittance_resolve_unknown(row_id: int, payload: dict,
                                      actor=Depends(hq)):
        values = body_of(payload, ("outcome", "bank_evidence_ref"),
                         required=("outcome", "bank_evidence_ref"))
        if values["outcome"] not in ("OUT_CONFIRMED", "NOT_SENT"):
            invalid("UNKNOWN の解消は OUT 確定又は未出金確定のみです")
        _check_refs(values, {"bank_evidence_ref": "FILE_ID"})

        def operation(db):
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id,
                lock=True)
            if obligation["instruction_status"] != "UNKNOWN":
                conflict("UNKNOWN 状態の指示がありません")
            amount = int(obligation["instructed_amount"])
            if values["outcome"] == "OUT_CONFIRMED":
                b4_append_collection(
                    db, actor, fact_id=int(obligation["fee_fact_id"]),
                    obligation_id=row_id, entry_kind="REMITTANCE_OUT",
                    amount=amount, signed_amount=-amount,
                    evidence_ref=values["bank_evidence_ref"])
                remitted = int(obligation["remitted_amount"]) + amount
                collected = int(obligation["collected_amount"])
                fee = int(obligation["fee_amount"]) if obligation[
                    "fee_converted"] else 0
                refunded = int(obligation["refunded_amount"])
                remaining = collected - remitted - fee - refunded
                update(db, actor,
                       "guarantee_fee_remittance_obligations",
                       obligation, dict(
                           remitted_amount=remitted,
                           instructed_amount=0,
                           instruction_status=None,
                           bank_evidence_ref=values[
                               "bank_evidence_ref"],
                           execution_handover_id=(
                               f"GF-HOV:{obligation['attempt_key']}"),
                           status=("REMITTED" if remaining == 0
                                   else "PARTIALLY_REMITTED")))
                return {"obligation_id": row_id,
                        "outcome": "OUT_CONFIRMED",
                        "balance": b4_collection_balance(db, row_id)}
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation, dict(instructed_amount=0,
                                    instruction_status=None,
                                    attempt_key=None, status="OPEN"))
            return {"obligation_id": row_id, "outcome": "NOT_SENT",
                    "balance": b4_collection_balance(db, row_id)}

        return write(operation)

    @router.post(
        "/guarantee-fee-remittance-obligations/{row_id}/refunds",
        status_code=201)
    def b4_collection_refund(row_id: int, payload: dict,
                             actor=Depends(hq)):
        values = body_of(payload, ("amount", "basis_ref"),
                         required=("amount", "basis_ref"))
        _check_refs(values, {"basis_ref": "RECORD_REF"})

        def operation(db):
            obligation = get(
                db, "guarantee_fee_remittance_obligations", row_id,
                lock=True)
            bal = b4_collection_balance(db, row_id)
            if int(values["amount"]) > bal["executable"]:
                conflict("返還額が可執行残高を超えます")
            entry = b4_append_collection(
                db, actor, fact_id=int(obligation["fee_fact_id"]),
                obligation_id=row_id, entry_kind="REFUND",
                amount=int(values["amount"]),
                signed_amount=-int(values["amount"]),
                basis_ref=values["basis_ref"])
            update(db, actor, "guarantee_fee_remittance_obligations",
                   obligation, dict(refunded_amount=int(
                       obligation["refunded_amount"])
                       + int(values["amount"])))
            audit105(db, actor, "g105.b4.collection.refund",
                     "collection_detail", entry["id"])
            return {"refund": entry,
                    "balance": b4_collection_balance(db, row_id)}

        return write(operation)

    # -- spec 7.5 + PATCH-02-07: version hold and reopening --------------
    @router.post("/leases/{lease_id}/version-hold", status_code=201)
    def b4_version_hold(lease_id: int, payload: dict,
                        actor=Depends(manager)):
        values = body_of(payload, ("agreement_event_id",),
                         required=("agreement_event_id",))

        def operation(db):
            lease = b4_lock_lease(db, lease_id)
            event = get(db, "lifecycle_events",
                        int(values["agreement_event_id"]), lock=True)
            if int(event["subject_id"]) != lease_id \
                    or event["subject_type"] != "LEASE":
                invalid("合意事実は当該 lease のイベントです")
            if event["event_kind"] not in AGREEMENT_KINDS:
                invalid("版本保留の対象は合意事実です")
            link_status = materialize(db, actor, event)
            task = create_task(db, actor, event, "TERMS_VERSION_HOLD")
            blocked_items = [
                {"kind": "CHARGE_GENERATION",
                 "scope": "held period charges for this lease"},
                {"kind": "SETTLEMENT_INCLUSION",
                 "scope": "held period settlement inclusion"},
            ]
            record_reconciliation(
                db, actor, f"VERSION_HOLD:{event['id']}",
                f"lease:{lease_id}", "VERSION_HOLD",
                json.dumps({"blocked_items": blocked_items,
                            "legal_duties_tracked_from_fact": True},
                           ensure_ascii=False),
                fact_ref=f"lifecycle_event:{event['id']}")
            audit105(db, actor, "g105.b4.version_hold",
                     "lifecycle_events", event["id"],
                     ref=f"link:{link_status}")
            return {"agreement_event_id": event["id"],
                    "terms_version_id": None,
                    "link_status": link_status,
                    "legal_duties_tracked_immediately": True,
                    "blocked_items": blocked_items,
                    "task_id": task["id"]}

        return write(operation)

    @router.get("/leases/{lease_id}/version-hold",
                dependencies=[Depends(g105_read)])
    def b4_get_version_hold(lease_id: int):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM reconciliation_records
                   WHERE tenant_id=? AND subject_ref=?
                     AND duty_kind='VERSION_HOLD' ORDER BY id""",
                (TENANT_ID, f"lease:{lease_id}")).fetchall()
            return {"holds": rows}

    @router.post("/version-hold/{event_id}/reopen-generate",
                 status_code=201)
    def b4_reopen_generate(event_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, (
            "reopening_authorization", "terms_snapshot",
            "effective_date"),
            required=("reopening_authorization", "terms_snapshot",
                      "effective_date"))
        auth = values["reopening_authorization"]
        if not isinstance(auth, dict) or not all(
                auth.get(k) for k in ("target_period", "basis",
                                      "approver_id")):
            conflict("期間再開は原凍結の再開授権（対象期間・根拠・"
                     "承認者）でのみ行います")

        def operation(db):
            event = get(db, "lifecycle_events", event_id, lock=True)
            lease = b4_lock_lease(db, int(event["subject_id"]))
            eff = _pdate(values["effective_date"], "effective_date")
            existing = db.execute(
                """SELECT * FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND generation_path='RETROACTIVE'
                     AND reopening_authorization_ref=?""",
                (TENANT_ID, lease["id"],
                 f"auth:{auth['approver_id']}:{auth['target_period']}")
            ).fetchone()
            if existing is not None:
                view = dict(existing)
                view["idempotent_replay"] = True
                return view
            versions = db.execute(
                """SELECT * FROM lease_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                   ORDER BY terms_version DESC LIMIT 1""",
                (TENANT_ID, lease["id"])).fetchall()
            prev = versions[0] if versions else None
            row_id = insert(db, actor, "lease_terms_versions", dict(
                contract_id=lease["id"],
                terms_version=(prev["terms_version"] + 1 if prev
                               else 1),
                terms_snapshot=json.dumps(values["terms_snapshot"],
                                          ensure_ascii=False),
                effective_from=eff, effective_to=None,
                source_amendment_id=None,
                supersedes_version_id=(prev["id"] if prev else None),
                version_status="EFFECTIVE", source="RETROACTIVE",
                source_kind="RETROACTIVE_REOPENING",
                legal_source_ref=None, generation_path="RETROACTIVE",
                reopening_authorization_ref=(
                    f"auth:{auth['approver_id']}:"
                    f"{auth['target_period']}"),
                created_actor_type="USER"))
            # Link completion: append a LINKED row; the UNMATCHED row
            # and the materialisation-time source snapshot are never
            # rewritten (PATCH-02-07).
            mapping = db.execute(
                """SELECT * FROM conclusion_current_mappings
                   WHERE tenant_id=? AND lifecycle_root_id=?""",
                (TENANT_ID, int(event["root_event_id"]))).fetchone()
            if mapping is not None:
                append_link(db, actor, event,
                            int(mapping["conclusion_event_id"]),
                            "LINKED",
                            f"retroactive version {row_id} generated "
                            "under reopening authorization")
            recon = db.execute(
                """SELECT * FROM reconciliation_records
                   WHERE tenant_id=? AND recon_key=?""",
                (TENANT_ID, f"VERSION_HOLD:{event_id}")).fetchone()
            if recon is not None:
                db.execute(
                    """UPDATE reconciliation_records
                       SET status='RESOLVED', resolved_at=
                           UTC_TIMESTAMP(6),
                           resolution='retroactive version generated'
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, recon["id"]))
            audit105(db, actor, "g105.b4.version_hold.reopen",
                     "lease_terms_versions", row_id,
                     ref=f"event:{event_id}")
            return get(db, "lease_terms_versions", row_id)

        return write(operation)

    # ================================================================
    # G1-05 B5: move-out / deposit settlement (spec 9.1-9.7, 15;
    # PATCH-02-02 / 03-01 / 03-09 / 03-10 / 04-02)
    # ================================================================
    hq_finance = require_roles("hq_finance")
    finance_or_exec = require_roles("hq_finance", "executive")
    b5_read = require_roles("executive", "hq_finance", "manager",
                            "owner")

    def b5_canon(obj):
        return json.dumps(obj, ensure_ascii=False, sort_keys=True)

    def b5_hash(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def b5_update(db, actor, table, row, values):
        """update() + local version tracking: several B5 flows update
        the same row more than once inside one transaction, and the
        shared update() guard keys on the in-memory version."""
        update(db, actor, table, row, values)
        row.update(values)
        row["version"] = int(row["version"]) + 1

    # -- money derivations (single normative formulas) ----------------
    def b5_applied(db, deposit_id=None, kind=None, target_id=None):
        """Active deposit_applications total (originals that carry a
        reversal row are excluded on both sides)."""
        sql = ("""SELECT COALESCE(SUM(amount),0) AS s
                  FROM deposit_applications da
                  WHERE da.tenant_id=? AND da.reversal_of_id IS NULL
                    AND NOT EXISTS (SELECT 1 FROM deposit_applications r
                                    WHERE r.tenant_id=da.tenant_id
                                      AND r.reversal_of_id=da.id)""")
        params = [TENANT_ID]
        if deposit_id is not None:
            sql += " AND da.deposit_id=?"
            params.append(int(deposit_id))
        if kind is not None:
            sql += " AND da.applied_to_kind=? AND da.applied_to_id=?"
            params += [kind, int(target_id)]
        row = db.execute(sql, params).fetchone()
        return int(row["s"])

    def b5_deposit_balance(db, deposit):
        """Effective deposit balance B: received minus money already
        out (refunded / transferred) minus active applications."""
        return (int(deposit["received_amount"])
                - int(deposit["refunded_amount"])
                - int(deposit["transferred_amount"])
                - b5_applied(db, deposit_id=deposit["id"]))

    def b5_charge_unpaid(db, charge):
        paid = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s
               FROM payment_allocations pa
               WHERE pa.tenant_id=? AND pa.charge_id=?
                 AND pa.reversal_of_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM payment_allocations r
                                 WHERE r.tenant_id=pa.tenant_id
                                   AND r.reversal_of_id=pa.id)""",
            (TENANT_ID, charge["id"])).fetchone()["s"]
        return (int(charge["amount"]) - int(paid)
                - b5_applied(db, kind="CHARGE",
                             target_id=charge["id"]))

    def b5_liability_unpaid(db, liability):
        done = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s
               FROM liability_fulfillments lf
               WHERE lf.tenant_id=? AND lf.liability_id=?
                 AND lf.reversal_of_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM liability_fulfillments r
                                 WHERE r.tenant_id=lf.tenant_id
                                   AND r.reversal_of_id=lf.id)""",
            (TENANT_ID, liability["id"])).fetchone()["s"]
        return (int(liability["amount"]) - int(done)
                - b5_applied(db, kind="EXPENSE_LIABILITY",
                             target_id=liability["id"]))

    def b5_target(db, kind, target_id):
        table = "rent_charges" if kind == "CHARGE" \
            else "expense_liabilities"
        return get(db, table, int(target_id))

    def b5_target_unpaid(db, kind, row):
        return b5_charge_unpaid(db, row) if kind == "CHARGE" \
            else b5_liability_unpaid(db, row)

    def b5_occupancy(db, kind, target_id, exclude_part_id=None):
        sql = ("""SELECT COALESCE(SUM(applied_amount),0) AS s
                  FROM deposit_settlement_lines
                  WHERE tenant_id=? AND target_kind=? AND target_id=?
                    AND occupancy_active=1""")
        params = [TENANT_ID, kind, int(target_id)]
        if exclude_part_id is not None:
            sql += " AND part_id<>?"
            params.append(int(exclude_part_id))
        return int(db.execute(sql, params).fetchone()["s"])

    def b5_outstanding_h(db, settlement_id, exclude_refund_id=None):
        sql = ("""SELECT COALESCE(SUM(amount - settled_amount),0) AS s
                  FROM deposit_refunds WHERE tenant_id=?
                    AND settlement_id=? AND status<>'CANCELLED'""")
        params = [TENANT_ID, int(settlement_id)]
        if exclude_refund_id is not None:
            sql += " AND id<>?"
            params.append(int(exclude_refund_id))
        return int(db.execute(sql, params).fetchone()["s"])

    def b5_reserve_r(db, settlement_id):
        row = db.execute(
            """SELECT COALESCE(SUM(reserved_amount),0) AS s
               FROM deposit_settlement_disputes WHERE tenant_id=?
                 AND settlement_id=? AND status='OPEN'
                 AND reserve_basis_ref IS NOT NULL""",
            (TENANT_ID, int(settlement_id))).fetchone()
        return int(row["s"])

    def b5_lock_fund_accounts(db):
        db.execute(
            """SELECT id FROM fund_accounts WHERE tenant_id=?
               ORDER BY id FOR UPDATE""", (TENANT_ID,)).fetchall()
        db.execute(
            """SELECT id FROM fund_account_holds WHERE tenant_id=?
               ORDER BY id FOR UPDATE""", (TENANT_ID,)).fetchall()

    def b5_lock_targets(db, lines):
        """PATCH-03-09 order positions: charges ascending, then
        expense_liabilities ascending (rows locked, values re-read
        under the lock at the commit point)."""
        charges = sorted({int(l["target_id"]) for l in lines
                          if l["target_kind"] == "CHARGE"})
        liabilities = sorted({int(l["target_id"]) for l in lines
                              if l["target_kind"]
                              == "EXPENSE_LIABILITY"})
        for cid in charges:
            get(db, "rent_charges", cid, lock=True)
        for lid in liabilities:
            get(db, "expense_liabilities", lid, lock=True)

    def b5_assert_no_correction_hold(db, actor, contract_id,
                                     settlement_id):
        """Acceptance 14.6-3 (a)/(b): at the real commit points the
        consumer gate locks the permanent guard rows (PATCH-02-06 /
        03-08 / 04-04) and re-validates the block state under the
        lock -- a correction hold (section 6.5, B3) therefore bars
        settlement confirmation and refund execution here."""
        if contract_id:
            guard = lock_block_guard(db, actor, "CONTRACT",
                                     int(contract_id))
            if guard["is_blocked"]:
                conflict("更正ホールド中です（CONTRACT:"
                         f"{contract_id} reason="
                         f"{guard['block_reason']}）")
        if settlement_id:
            guard = lock_block_guard(db, actor, "SETTLEMENT",
                                     int(settlement_id))
            if guard["is_blocked"]:
                conflict("消費闸门で阻断中です（SETTLEMENT:"
                         f"{settlement_id} reason="
                         f"{guard['block_reason']}）")

    def b5_premise_event(db, lease_id):
        for kind in ("MOVE_OUT_COMPLETED", "TERMINATION_EFFECTIVE"):
            row = db.execute(
                """SELECT * FROM lifecycle_events WHERE tenant_id=?
                   AND subject_type='LEASE' AND subject_id=?
                   AND event_kind=? AND confirmation_status='CONFIRMED'
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, int(lease_id), kind)).fetchone()
            if row is not None:
                return row
        return db.execute(
            """SELECT * FROM lifecycle_events WHERE tenant_id=?
               AND subject_type='LEASE' AND subject_id=?
               AND confirmation_status='CONFIRMED'
               ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, int(lease_id))).fetchone()

    def b5_validate_premise(db, part, lease):
        if part["part_kind"] == "EARLY_RETURN":
            if not part["basis_ref"]:
                invalid("EARLY_RETURN は根拠となる合意・法律事実の"
                        "記録が必須です")
            return
        if b4_legal_end(db, lease["id"]) is None:
            conflict("最終精算の前提: 法律終了が確定していません")
        premise = part["premise_kind"]
        if premise == "MOVE_OUT":
            row = db.execute(
                """SELECT id FROM lifecycle_events WHERE tenant_id=?
                   AND subject_type='LEASE' AND subject_id=?
                   AND event_kind='MOVE_OUT_COMPLETED'
                   AND confirmation_status='CONFIRMED' LIMIT 1""",
                (TENANT_ID, lease["id"])).fetchone()
            if row is None:
                conflict("最終精算の前提 (i): MOVE_OUT_COMPLETED "
                         "事実がありません（立会の実施だけでは"
                         "確定できません）")
        elif premise == "RECONTRACT":
            row = db.execute(
                """SELECT id FROM audit_logs
                   WHERE action='g105.b4.handover_arrangement'
                     AND target_type='leases' AND target_id=?
                   LIMIT 1""", (lease["id"],)).fetchone()
            if row is None:
                conflict("最終精算の前提 (ii): 引継ぎ安排の記録が"
                         "ありません")
        elif premise == "NEVER_OCCUPIED":
            if not part["basis_ref"]:
                invalid("前提 (iii): 占有が発生しなかったことの"
                        "確認記録（鍵未交付／返還証拠）が必須です")
        else:
            invalid("premise_kind が正しくありません")

    def b5_line_check(db, settlement, lease, line, exclude_part_id):
        kind = line["target_kind"]
        if kind not in ("CHARGE", "EXPENSE_LIABILITY"):
            invalid("target_kind が正しくありません")
        row = b5_target(db, kind, line["target_id"])
        applied = int(line["applied_amount"])
        if applied < 0:
            invalid("applied_amount は 0 以上です")
        if kind == "CHARGE":
            if int(row["lease_id"]) != int(lease["id"]):
                invalid("対象 charge が当該 lease のものでは"
                        "ありません")
            if row["status"] == "CANCELLED":
                invalid("取消済みの charge は控除対象外です")
            if row["debtor_party_id"] is not None and \
                    int(row["debtor_party_id"]) != \
                    int(lease["tenant_party_id"]):
                invalid("控除適格性: 当該借主に対する債務では"
                        "ありません")
            if str(row["due_date"]) > str(
                    datetime.utcnow().date()):
                invalid("控除適格性: 支払期限が到来していません")
            if row["source_liability_id"] is not None:
                pass  # converted charge IS the normative debt
        else:
            if int(row["cost_bearer_party_id"] or 0) != \
                    int(lease["tenant_party_id"]):
                invalid("控除適格性: 当該借主の負担ではありません")
            if row["converted_charge_id"] is not None:
                conflict("規範債務は変換先 charge です。liability は"
                         "参照専用であり控除対象にできません"
                         "（PATCH-02-02）")
            det = db.execute(
                """SELECT attribution_status FROM
                   restoration_determinations WHERE tenant_id=?
                   AND expense_item_id=? ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, row["expense_item_id"])).fetchone()
            if det is not None and \
                    det["attribution_status"] == "UNDETERMINED":
                conflict("帰責未確定の責任は敷金控除の対象に"
                         "なりません（§9.6）")
        dispute = db.execute(
            """SELECT id FROM deposit_settlement_disputes
               WHERE tenant_id=? AND target_kind=? AND target_id=?
                 AND status='OPEN' LIMIT 1""",
            (TENANT_ID, kind, int(line["target_id"]))).fetchone()
        if dispute is not None:
            conflict("異議が OPEN の項目は確定対象から外れます"
                     "（§9.5）")
        unpaid = b5_target_unpaid(db, kind, row)
        occupied = b5_occupancy(db, kind, int(line["target_id"]),
                                exclude_part_id)
        if applied > unpaid - occupied:
            conflict("対象債務の有効未清償額（占用控除後）を"
                     "超える控除はできません。試算をやり直して"
                     "ください")
        return row, unpaid

    def b5_part_view(db, part):
        view = dict(part)
        rev = db.execute(
            """SELECT COALESCE(MAX(revision_seq),0) AS s FROM
               deposit_settlement_part_revisions WHERE tenant_id=?
               AND part_id=?""", (TENANT_ID, part["id"])).fetchone()
        view["effective_revision_seq"] = int(rev["s"])
        return view

    def b5_settlement_view(db, settlement):
        view = dict(settlement)
        deposit = get(db, "deposits", settlement["deposit_id"])
        view["balance_b"] = b5_deposit_balance(db, deposit)
        view["outstanding_h"] = b5_outstanding_h(db, settlement["id"])
        view["reserve_r"] = b5_reserve_r(db, settlement["id"])
        parts = db.execute(
            """SELECT * FROM deposit_settlement_parts
               WHERE tenant_id=? AND settlement_id=? ORDER BY
               settlement_part_seq""",
            (TENANT_ID, settlement["id"])).fetchall()
        view["parts"] = [b5_part_view(db, p) for p in parts]
        view["refunds"] = db.execute(
            """SELECT * FROM deposit_refunds WHERE tenant_id=?
               AND settlement_id=? ORDER BY id""",
            (TENANT_ID, settlement["id"])).fetchall()
        view["open_items"] = db.execute(
            """SELECT * FROM open_items WHERE tenant_id=?
               AND settlement_id=? ORDER BY id""",
            (TENANT_ID, settlement["id"])).fetchall()
        return view

    def b5_recompute_settlement_status(db, actor, settlement, lease,
                                       deposit):
        remaining = 0
        for charge in db.execute(
                """SELECT * FROM rent_charges WHERE tenant_id=?
                   AND lease_id=? AND status<>'CANCELLED'""",
                (TENANT_ID, lease["id"])).fetchall():
            remaining += max(0, b5_charge_unpaid(db, charge))
        for liability in db.execute(
                """SELECT el.* FROM expense_liabilities el
                   WHERE el.tenant_id=? AND el.cost_bearer_party_id=?
                     AND el.converted_charge_id IS NULL""",
                (TENANT_ID, lease["tenant_party_id"])).fetchall():
            remaining += max(0, b5_liability_unpaid(db, liability))
        balance = b5_deposit_balance(db, deposit)
        if int(deposit["agreed_amount"]) == 0 and remaining == 0 \
                and balance == 0:
            status, shortfall = "ZERO_COMPLETED", 0
        elif remaining > balance:
            status, shortfall = "SHORTFALL_DETERMINED", \
                remaining - balance
        else:
            status, shortfall = "CONFIRMED", 0
        if settlement["status"] != status or \
                int(settlement["shortfall_amount"] or 0) != shortfall:
            b5_update(db, actor, "deposit_settlements", settlement,
                      dict(status=status,
                           shortfall_amount=shortfall))
        return status, shortfall

    def b5_apply_part_lines(db, actor, settlement, part, lease,
                            deposit, lines, revision_seq):
        """Creates the lines + deposit_applications of one confirmed
        revision inside the caller's transaction."""
        created = []
        for line in lines:
            row, unpaid = b5_line_check(
                db, settlement, lease, line, part["id"])
            app_id = None
            if int(line["applied_amount"]) > 0:
                path = "OWNER_HELD" if settlement["custodian_type"] \
                    == "OWNER" else "COMPANY_HELD"
                app_id = insert(db, actor, "deposit_applications", dict(
                    deposit_id=deposit["id"], application_path=path,
                    applied_to_kind=line["target_kind"],
                    applied_to_id=int(line["target_id"]),
                    amount=int(line["applied_amount"]),
                    settlement_ref=settlement["id"],
                    accounting_month=str(
                        datetime.utcnow().date())[:7] + "-01",
                    idempotency_key=(
                        f"b5-app:{part['id']}:{revision_seq}:"
                        f"{line['target_kind']}:{line['target_id']}")))
            line_id = insert(db, actor, "deposit_settlement_lines",
                             dict(
                    settlement_id=settlement["id"],
                    part_id=part["id"], revision_seq=revision_seq,
                    target_kind=line["target_kind"],
                    target_id=int(line["target_id"]),
                    target_version_ref=f"v{row['version']}",
                    original_unpaid_amount=unpaid,
                    applied_amount=int(line["applied_amount"]),
                    remaining_amount=unpaid
                    - int(line["applied_amount"]),
                    application_id=app_id, occupancy_active=1))
            created.append(line_id)
        return created

    def b5_confirm_core(db, actor, part, lines, authorized, meter,
                        open_items_payload, external_evidence_ref):
        settlement = get(db, "deposit_settlements",
                         part["settlement_id"], lock=True)
        lease = get(db, "leases", settlement["lease_id"], lock=True)
        b5_lock_fund_accounts(db)
        deposit = get(db, "deposits", settlement["deposit_id"],
                      lock=True)
        b5_lock_targets(db, lines)
        settlement = get(db, "deposit_settlements",
                         settlement["id"], lock=True)
        part = get(db, "deposit_settlement_parts", part["id"],
                   lock=True)
        b5_assert_no_correction_hold(
            db, actor, settlement["management_contract_id"],
            settlement["id"])
        b5_validate_premise(db, part, lease)
        if settlement["custodian_type"] == "OWNER" and lines and \
                not external_evidence_ref:
            conflict("OWNER_HELD の控除は房东側の実際の控除証拠"
                     "（外部控除の確認記録）が必須です（LC-50）")
        if meter not in ("FINAL_BILLED", "EXCLUDED",
                         "NOT_APPLICABLE"):
            invalid("final_meter_status が正しくありません")
        if meter == "EXCLUDED" and not open_items_payload:
            invalid("未確定の変動費を控除対象外とする場合は "
                    "open_items の実体保存が必須です（§9.3）")
        suspect = None
        d_total = 0
        for line in lines:
            b5_line_check(db, settlement, lease, line, part["id"])
            d_total += int(line["applied_amount"])
        balance_b = b5_deposit_balance(db, deposit)
        hold_h = b5_outstanding_h(db, settlement["id"])
        reserve_r = b5_reserve_r(db, settlement["id"])
        q = min(balance_b - d_total - hold_h - reserve_r,
                int(authorized))
        if q < 0:
            conflict("Q が負になります。対账異常として確定を"
                     "拒否します（ゼロへの切り捨てで隠しません）")
        line_ids = b5_apply_part_lines(
            db, actor, settlement, part, lease, deposit, lines, 0)
        open_item_ids = []
        for item in open_items_payload or []:
            open_item_ids.append(insert(db, actor, "open_items", dict(
                settlement_id=settlement["id"],
                item_kind=item.get("item_kind", "FINAL_METER"),
                description=item["description"],
                period_from=item.get("period_from"),
                period_to=item.get("period_to"),
                authorized_by=actor.user_id,
                planned_route=item.get("planned_route"),
                status="OPEN")))
        snapshot = {
            "settlement_id": settlement["id"], "part_id": part["id"],
            "revision_seq": 0, "amount_b": balance_b,
            "amount_d": d_total, "amount_h": hold_h,
            "amount_r": reserve_r, "amount_a": int(authorized),
            "amount_q": q, "line_ids": line_ids,
            "auto_link_evidence": False,
        }
        snap_hash = b5_hash(b5_canon(snapshot))
        snapshot["snapshot_hash"] = snap_hash
        b5_update(db, actor, "deposit_settlement_parts", part, dict(
            status="CONFIRMED", amount_b=balance_b, amount_d=d_total,
            amount_h=hold_h, amount_r=reserve_r,
            amount_a=int(authorized), amount_q=q,
            confirmed_snapshot=b5_canon(snapshot),
            snapshot_hash=snap_hash, confirmed_by=actor.user_id))
        refund_id = None
        if q > 0:
            party = db.execute(
                """SELECT * FROM parties WHERE tenant_id=? AND id=?""",
                (TENANT_ID, lease["tenant_party_id"])).fetchone()
            payee_snapshot = {
                "rights_holder_party_id": int(
                    lease["tenant_party_id"]),
                "rights_holder_name": (party or {}).get(
                    "display_name") if party else None,
                "fixed_at_confirmation": True,
                "auto_link_evidence": False,
            }
            refund_id = insert(db, actor, "deposit_refunds", dict(
                settlement_id=settlement["id"], part_id=part["id"],
                revision_seq=0, deposit_id=deposit["id"], amount=q,
                settled_amount=0,
                rights_holder_party_id=int(
                    lease["tenant_party_id"]),
                payee_snapshot=b5_canon(payee_snapshot),
                status="OPEN",
                custodian_type=settlement["custodian_type"]))
            db.execute(
                """UPDATE deposit_refunds SET source_identity=?
                   WHERE tenant_id=? AND id=?""",
                (f"DEPOSIT_REFUND:{refund_id}", TENANT_ID, refund_id))
            b5_update(db, actor, "deposit_settlements", settlement,
                   dict(refund_obligation_ref=(
                       f"DEPOSIT_REFUND:{refund_id}")))
            event = b5_premise_event(db, lease["id"])
            if event is not None:
                try:
                    insert(db, actor, "post_event_tasks", dict(
                        source_event_id=event["id"],
                        task_kind="DEPOSIT_REFUND_TRACKING",
                        status="PENDING"))
                except IntegrityError:
                    insert(db, actor, "post_event_tasks", dict(
                        source_event_id=event["id"],
                        task_kind=(f"DEPOSIT_REFUND_TRACKING:"
                                   f"{part['id']}"),
                        status="PENDING"))
        b5_update(db, actor, "deposit_settlements", settlement, dict(
            confirmed_snapshot=b5_canon(snapshot),
            package_hash=snap_hash))
        status_now, _shortfall = b5_recompute_settlement_status(
            db, actor, settlement, lease, deposit)
        audit105(db, actor, "g105.b5.settlement_part.confirm",
                 "deposit_settlement_parts", part["id"],
                 ref=f"Q:{q} D:{d_total} B:{balance_b}")
        return {"part_id": part["id"], "settlement_id":
                settlement["id"], "amount_b": balance_b,
                "amount_d": d_total, "amount_h": hold_h,
                "amount_r": reserve_r, "amount_a": int(authorized),
                "amount_q": q, "refund_id": refund_id,
                "open_item_ids": open_item_ids,
                "settlement_status": status_now,
                "snapshot_hash": snap_hash}

    # -- 9.1 three-layer verification ---------------------------------
    @router.get("/deposits/{deposit_id}/three-layer",
                dependencies=[Depends(b5_read)])
    def b5_three_layer(deposit_id: int):
        with connect() as db:
            deposit = get(db, "deposits", deposit_id)
            lease = get(db, "leases", deposit["lease_id"])
            ledger = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s FROM
                   fund_ledger_entries WHERE tenant_id=?
                   AND fund_category='DEPOSIT' AND source_id=?""",
                (TENANT_ID, deposit_id)).fetchone()["s"]
            received = int(deposit["received_amount"])
            agreed = int(deposit["agreed_amount"])
            state = "FULL" if agreed and received >= agreed else \
                "PARTIAL" if received > 0 else "NONE"
            return {
                "agreed": {"amount": agreed,
                           "custodian_type":
                           deposit["custodian_type"],
                           "lease_deposit_amount":
                           int(lease["deposit_amount"])},
                "plan": {"amount": agreed,
                         "received_amount": received},
                "received": {"amount": received, "state": state,
                             "ledger_amount": int(ledger),
                             "note": "未到账・分割受入も正常な状態"
                             "として記録する（§9.1）"},
            }

    def b5_evidence_file_ids(evidence_ref):
        if evidence_ref is None:
            return []
        text = str(evidence_ref).strip()
        candidates = []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                candidates = parsed
        if not candidates:
            candidates = [text]
        ids = []
        for item in candidates:
            token = str(item).strip()
            if token.startswith("stored_file:"):
                token = token[len("stored_file:"):]
            if token.isdigit():
                ids.append(int(token))
        return ids

    def b5_link_evidence_files(db, actor, lease_id, evidence_ref):
        """F-B5-4: the inspection evidence files are registered in
        the shared file_links ledger (entity LEASE / role EVIDENCE)
        alongside the direct evidence_ref kept on the record. Only
        files that exist in stored_files are linked."""
        linked = []
        for file_id in b5_evidence_file_ids(evidence_ref):
            exists = db.execute(
                """SELECT id FROM stored_files WHERE tenant_id=?
                   AND id=?""",
                (TENANT_ID, file_id)).fetchone()
            if exists is None:
                continue
            db.execute(
                """INSERT IGNORE INTO file_links
                   (tenant_id, file_id, entity_type, entity_id,
                    link_role, linked_by, created_by)
                   VALUES (?, ?, 'LEASE', ?, 'EVIDENCE', ?, ?)""",
                (TENANT_ID, file_id, lease_id, actor.user_id,
                 actor.user_id))
            linked.append(file_id)
        return linked

    # -- 9.2 move-out inspections --------------------------------------
    @router.post("/move-out-inspections", status_code=201)
    def b5_create_inspection(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "lease_id", "termination_case_id", "scheduled_at",
            "evidence_ref"),
            required=("lease_id", "termination_case_id",
                      "scheduled_at"))

        def operation(db):
            get(db, "leases", int(values["lease_id"]))
            row_id = insert(db, actor, "move_out_inspections", dict(
                lease_id=int(values["lease_id"]),
                termination_case_id=int(
                    values["termination_case_id"]),
                scheduled_at=_pdt(values["scheduled_at"],
                                  "scheduled_at"),
                evidence_ref=values.get("evidence_ref"),
                status="PLANNED"))
            linked = b5_link_evidence_files(
                db, actor, int(values["lease_id"]),
                values.get("evidence_ref"))
            audit105(db, actor, "g105.b5.inspection.create",
                     "move_out_inspections", row_id)
            return {"id": row_id, "status": "PLANNED",
                    "evidence_file_links": linked}

        return write(operation)

    @router.post("/move-out-inspections/{row_id}/conduct")
    def b5_conduct_inspection(row_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, (
            "conducted_at", "attendees", "checklist_result",
            "key_return", "tenant_confirmation", "unavailable_reason",
            "conductor_user_id", "evidence_ref"),
            required=("conducted_at", "attendees", "checklist_result",
                      "key_return", "tenant_confirmation",
                      "conductor_user_id"))
        if int(values["conductor_user_id"]) != actor.user_id:
            raise HTTPException(
                403, "立会の実施記録は実施者本人が行います（§15）")
        if values["tenant_confirmation"] not in ("PRESENT",
                                                 "UNAVAILABLE"):
            invalid("tenant_confirmation が正しくありません")
        if values["tenant_confirmation"] == "UNAVAILABLE" and \
                not values.get("unavailable_reason"):
            invalid("UNAVAILABLE の場合は理由（不在・拒否・連絡不能"
                    "等）が必須です")

        def operation(db):
            row = get(db, "move_out_inspections", row_id, lock=True)
            if row["status"] != "PLANNED":
                conflict("PLANNED の立会のみ実施できます")
            record = {
                "conducted_at": str(_pdt(values["conducted_at"],
                                         "conducted_at")),
                "attendees": values["attendees"],
                "checklist_result": values["checklist_result"],
                "key_return": values["key_return"],
                "tenant_confirmation":
                values["tenant_confirmation"],
                "unavailable_reason": values.get(
                    "unavailable_reason"),
            }
            b5_update(db, actor, "move_out_inspections", row, dict(
                conducted_at=record["conducted_at"],
                attendees=b5_canon(values["attendees"]),
                checklist_result=b5_canon(
                    values["checklist_result"]),
                key_return=values["key_return"],
                tenant_confirmation=values["tenant_confirmation"],
                unavailable_reason=values.get("unavailable_reason"),
                evidence_ref=values.get("evidence_ref"),
                record_hash=b5_hash(b5_canon(record)),
                status="CONDUCTED"))
            linked = b5_link_evidence_files(
                db, actor, int(row["lease_id"]),
                values.get("evidence_ref"))
            audit105(db, actor, "g105.b5.inspection.conduct",
                     "move_out_inspections", row_id,
                     ref="UNAVAILABLE は明渡しの証拠にしない"
                     if values["tenant_confirmation"] == "UNAVAILABLE"
                     else "PRESENT")
            return {"id": row_id, "status": "CONDUCTED",
                    "evidence_file_links": linked}

        return write(operation)

    @router.post("/move-out-inspections/{row_id}/revise",
                 status_code=201)
    def b5_revise_inspection(row_id: int, payload: dict,
                             actor=Depends(manager)):
        values = body_of(payload, ("reason", "changed_fields",
                                   "evidence_ref"),
                         required=("changed_fields",))

        def operation(db):
            row = get(db, "move_out_inspections", row_id, lock=True)
            if row["status"] == "PLANNED":
                conflict("CONDUCTED 以後の記録のみ revision で"
                         "更正します")
            last = db.execute(
                """SELECT * FROM move_out_inspection_revisions
                   WHERE tenant_id=? AND inspection_id=?
                   ORDER BY revision_seq DESC LIMIT 1""",
                (TENANT_ID, row_id)).fetchone()
            seq = (int(last["revision_seq"]) + 1) if last else 1
            prev_hash = last["revision_hash"] if last \
                else row["record_hash"]
            changed = values["changed_fields"]
            rev_hash = b5_hash(
                (prev_hash or "") + b5_canon(changed) + f":{seq}")
            rev_id = insert_append(
                db, actor, "move_out_inspection_revisions", dict(
                    inspection_id=row_id, revision_seq=seq,
                    reason=values.get("reason"),
                    evidence_ref=values.get("evidence_ref"),
                    changed_fields=b5_canon(changed),
                    prev_revision_hash=prev_hash,
                    revision_hash=rev_hash))
            audit105(db, actor, "g105.b5.inspection.revise",
                     "move_out_inspections", row_id,
                     ref=f"seq:{seq}")
            return {"id": rev_id, "revision_seq": seq}

        return write(operation)

    @router.get("/move-out-inspections/{row_id}/current",
                dependencies=[Depends(b5_read)])
    def b5_inspection_current(row_id: int):
        with connect() as db:
            row = get(db, "move_out_inspections", row_id)
            current = {
                "conducted_at": str(row["conducted_at"]),
                "attendees": _jload(row["attendees"]),
                "checklist_result": _jload(row["checklist_result"]),
                "key_return": row["key_return"],
                "tenant_confirmation": row["tenant_confirmation"],
                "unavailable_reason": row["unavailable_reason"],
            }
            revs = db.execute(
                """SELECT * FROM move_out_inspection_revisions
                   WHERE tenant_id=? AND inspection_id=?
                   ORDER BY revision_seq""",
                (TENANT_ID, row_id)).fetchall()
            prev_hash = row["record_hash"]
            for expect_seq, rev in enumerate(revs, start=1):
                changed = _jload(rev["changed_fields"], {}) or {}
                expect_hash = b5_hash(
                    (prev_hash or "") + b5_canon(changed)
                    + f":{expect_seq}")
                if int(rev["revision_seq"]) != expect_seq or \
                        rev["prev_revision_hash"] != prev_hash or \
                        rev["revision_hash"] != expect_hash:
                    raise HTTPException(
                        409, "revision チェーンが壊れています。"
                        "現在値として採用しません（異常）")
                for key, val in changed.items():
                    current[key] = val
                prev_hash = rev["revision_hash"]
            return {"id": row_id, "status": row["status"],
                    "current": current,
                    "revision_count": len(revs)}

    @router.post("/move-out-inspections/{row_id}/close")
    def b5_close_inspection(row_id: int, payload: dict,
                            actor=Depends(manager)):
        values = body_of(payload, ("reason_reconfirmed", "dispute_id"))

        def operation(db):
            row = get(db, "move_out_inspections", row_id, lock=True)
            if row["status"] != "CONDUCTED":
                conflict("CONDUCTED の立会のみ閉鎖できます")
            basis = None
            if row["tenant_confirmation"] == "UNAVAILABLE":
                if values.get("reason_reconfirmed"):
                    basis = "REASON_RECONFIRMED"
                elif values.get("dispute_id"):
                    dispute = get(db, "deposit_settlement_disputes",
                                  int(values["dispute_id"]))
                    if dispute["status"] != "OPEN":
                        conflict("係属中の異議参照が必要です")
                    basis = "DISPUTE_PENDING"
                else:
                    conflict("UNAVAILABLE のまま閉じるには理由の"
                             "再確認又は係属中の異議参照が必須です"
                             "（未確定のまま閉じない）")
            b5_update(db, actor, "move_out_inspections", row, dict(
                status="CLOSED", close_basis=basis,
                dispute_id=values.get("dispute_id")))
            audit105(db, actor, "g105.b5.inspection.close",
                     "move_out_inspections", row_id, ref=basis or "")
            return {"id": row_id, "status": "CLOSED"}

        return write(operation)

    # -- normative debt view (PATCH-02-02 judgement surface) ----------
    @router.get("/leases/{lease_id}/settlement-debts",
                dependencies=[Depends(b5_read)])
    def b5_settlement_debts(lease_id: int, suspect_charge_id:
                            int = None, suspect_liability_id:
                            int = None):
        with connect() as db:
            lease = get(db, "leases", lease_id)
            debts = []
            for charge in db.execute(
                    """SELECT * FROM rent_charges WHERE tenant_id=?
                       AND lease_id=? AND status<>'CANCELLED'
                       ORDER BY id""",
                    (TENANT_ID, lease_id)).fetchall():
                debts.append({
                    "target_kind": "CHARGE", "target_id": charge["id"],
                    "amount": int(charge["amount"]),
                    "unpaid": b5_charge_unpaid(db, charge),
                    "normative": True,
                    "converted_from_liability":
                    charge["source_liability_id"]})
            for liability in db.execute(
                    """SELECT el.* FROM expense_liabilities el
                       WHERE el.tenant_id=?
                         AND el.cost_bearer_party_id=? ORDER BY el.id""",
                    (TENANT_ID, lease["tenant_party_id"])).fetchall():
                debts.append({
                    "target_kind": "EXPENSE_LIABILITY",
                    "target_id": liability["id"],
                    "amount": int(liability["amount"]),
                    "unpaid": b5_liability_unpaid(db, liability),
                    "normative":
                    liability["converted_charge_id"] is None,
                    "converted_charge_id":
                    liability["converted_charge_id"]})
            out = {"lease_id": lease_id, "debts": debts}
            if suspect_charge_id and suspect_liability_id:
                charge = get(db, "rent_charges", suspect_charge_id)
                liability = get(db, "expense_liabilities",
                                suspect_liability_id)
                established = (
                    charge["source_liability_id"] is not None
                    and int(charge["source_liability_id"])
                    == int(suspect_liability_id)
                    and liability["converted_charge_id"] is not None
                    and int(liability["converted_charge_id"])
                    == int(suspect_charge_id))
                out["suspected_pair_status"] = "CONVERTED" if \
                    established else "CONFIRMATION_QUEUE"
            return out

    # -- settlements / parts -------------------------------------------
    @router.post("/deposit-settlements", status_code=201)
    def b5_create_settlement(payload: dict, actor=Depends(hq_finance)):
        values = body_of(payload, ("deposit_id", "idempotency_key"),
                         required=("deposit_id", "idempotency_key"))

        def operation(db):
            existing = db.execute(
                """SELECT * FROM deposit_settlements WHERE tenant_id=?
                   AND idempotency_key=?""",
                (TENANT_ID, values["idempotency_key"])).fetchone()
            if existing is not None:
                if int(existing["deposit_id"]) != \
                        int(values["deposit_id"]):
                    conflict("冪等キーが別の deposit で使われて"
                             "います")
                return {"id": existing["id"], "replayed": True}
            deposit = get(db, "deposits", int(values["deposit_id"]))
            row_id = insert(db, actor, "deposit_settlements", dict(
                deposit_id=deposit["id"], lease_id=deposit["lease_id"],
                management_contract_id=
                deposit["management_contract_id"],
                custodian_type=deposit["custodian_type"],
                status="DRAFT",
                idempotency_key=values["idempotency_key"]))
            audit105(db, actor, "g105.b5.settlement.create",
                     "deposit_settlements", row_id)
            return {"id": row_id, "status": "DRAFT"}

        return write(operation)

    @router.get("/deposit-settlements/{row_id}",
                dependencies=[Depends(b5_read)])
    def b5_get_settlement(row_id: int):
        with connect() as db:
            settlement = get(db, "deposit_settlements", row_id)
            return b5_settlement_view(db, settlement)

    @router.post("/deposit-settlements/{row_id}/parts",
                 status_code=201)
    def b5_draft_part(row_id: int, payload: dict,
                      actor=Depends(hq_finance)):
        values = body_of(payload, (
            "part_kind", "premise_kind", "basis_ref",
            "idempotency_key"),
            required=("part_kind", "premise_kind", "idempotency_key"))
        if values["part_kind"] not in ("STANDARD", "EARLY_RETURN"):
            invalid("part_kind が正しくありません")

        def operation(db):
            settlement = get(db, "deposit_settlements", row_id,
                             lock=True)
            existing = db.execute(
                """SELECT * FROM deposit_settlement_parts
                   WHERE tenant_id=? AND idempotency_key=?""",
                (TENANT_ID, values["idempotency_key"])).fetchone()
            if existing is not None:
                return {"id": existing["id"], "replayed": True}
            seq = db.execute(
                """SELECT COALESCE(MAX(settlement_part_seq),0)+1
                   AS s FROM deposit_settlement_parts
                   WHERE tenant_id=? AND settlement_id=?""",
                (TENANT_ID, row_id)).fetchone()["s"]
            part_id = insert(db, actor, "deposit_settlement_parts",
                             dict(
                    settlement_id=row_id,
                    settlement_part_seq=int(seq),
                    part_kind=values["part_kind"],
                    premise_kind=values["premise_kind"],
                    basis_ref=values.get("basis_ref"),
                    status="DRAFT",
                    idempotency_key=values["idempotency_key"],
                    drafted_by=actor.user_id))
            audit105(db, actor, "g105.b5.part.draft",
                     "deposit_settlement_parts", part_id)
            return {"id": part_id, "settlement_part_seq": int(seq)}

        return write(operation)

    @router.post("/deposit-settlement-parts/{part_id}/trial")
    def b5_trial_part(part_id: int, payload: dict,
                      actor=Depends(require_roles(
                          "manager", "hq_finance", "executive"))):
        values = body_of(payload, ("lines",), required=("lines",))
        with connect() as db:
            part = get(db, "deposit_settlement_parts", part_id)
            settlement = get(db, "deposit_settlements",
                             part["settlement_id"])
            lease = get(db, "leases", settlement["lease_id"])
            deposit = get(db, "deposits", settlement["deposit_id"])
            lines = []
            for line in values["lines"]:
                row = b5_target(db, line["target_kind"],
                                line["target_id"])
                lines.append({
                    "target_kind": line["target_kind"],
                    "target_id": int(line["target_id"]),
                    "original_unpaid_amount": b5_target_unpaid(
                        db, line["target_kind"], row),
                    "occupied_amount": b5_occupancy(
                        db, line["target_kind"],
                        int(line["target_id"]), part_id),
                    "applied_amount": int(line["applied_amount"]),
                    "trial_only": True})
            return {"part_id": part_id, "lines": lines,
                    "amount_b": b5_deposit_balance(db, deposit),
                    "amount_h": b5_outstanding_h(
                        db, settlement["id"]),
                    "amount_r": b5_reserve_r(db, settlement["id"]),
                    "marked": "試算"}

    @router.post("/deposit-settlement-parts/{part_id}/confirm")
    def b5_confirm_part(part_id: int, payload: dict,
                        actor=Depends(executive)):
        values = body_of(payload, (
            "lines", "authorized_amount", "final_meter_status",
            "open_items", "external_evidence_ref",
            "suspect_liability_id"),
            required=("lines", "authorized_amount",
                      "final_meter_status"))

        def operation(db):
            part = get(db, "deposit_settlement_parts", part_id)
            if part["status"] == "CONFIRMED":
                snap = _jload(part["confirmed_snapshot"], {}) or {}
                req = snap.get("request") or {}
                same = (req.get("authorized_amount")
                        == values["authorized_amount"]
                        and req.get("lines") == values["lines"])
                if not same:
                    conflict("確定済み part の再確定は revision で"
                             "行います（内容の異なる再送は冪等再生"
                             "ではありません）")
                refund = db.execute(
                    """SELECT id FROM deposit_refunds WHERE tenant_id=?
                       AND part_id=? AND revision_seq=?""",
                    (TENANT_ID, part_id,
                     snap.get("revision_seq", 0))).fetchone()
                return {"part_id": part_id,
                        "amount_b": snap.get("amount_b"),
                        "amount_d": snap.get("amount_d"),
                        "amount_h": snap.get("amount_h"),
                        "amount_r": snap.get("amount_r"),
                        "amount_a": snap.get("amount_a"),
                        "amount_q": snap.get("amount_q"),
                        "refund_id": refund["id"] if refund else None,
                        "replayed": True}
            if part["drafted_by"] is not None and \
                    int(part["drafted_by"]) == actor.user_id:
                raise HTTPException(
                    403, "確定は起票者以外の executive が行います"
                    "（§15）")
            if values.get("suspect_liability_id"):
                for line in values["lines"]:
                    if line["target_kind"] != "CHARGE":
                        continue
                    charge = get(db, "rent_charges",
                                 int(line["target_id"]))
                    liability = get(db, "expense_liabilities",
                                    int(values[
                                        "suspect_liability_id"]))
                    if charge["source_liability_id"] is None and \
                            liability[
                                "converted_charge_id"] is None:
                        conflict("変換関係がどちらの字段にも記録"
                                 "されておらず同一性だけが疑われる"
                                 "ため、確定を止めて確認キューへ"
                                 "回します（LC-49）")
            result = b5_confirm_core(
                db, actor, part, values["lines"],
                values["authorized_amount"],
                values["final_meter_status"], values.get("open_items"),
                values.get("external_evidence_ref"))
            part_now = get(db, "deposit_settlement_parts", part_id)
            snap = _jload(part_now["confirmed_snapshot"], {}) or {}
            snap["request"] = {
                "lines": values["lines"],
                "authorized_amount": values["authorized_amount"]}
            db.execute(
                """UPDATE deposit_settlement_parts
                   SET confirmed_snapshot=? WHERE tenant_id=? AND id=?""",
                (b5_canon(snap), TENANT_ID, part_id))
            return result

        return write(operation)

    @router.post("/deposit-settlement-parts/{part_id}/revise")
    def b5_revise_part(part_id: int, payload: dict,
                       actor=Depends(executive)):
        values = body_of(payload, (
            "lines", "authorized_amount", "reason", "evidence_ref"),
            required=("lines", "authorized_amount", "reason"))

        def operation(db):
            part = get(db, "deposit_settlement_parts", part_id,
                       lock=True)
            if part["status"] != "CONFIRMED":
                conflict("確定済み part のみ revision できます")
            settlement = get(db, "deposit_settlements",
                             part["settlement_id"], lock=True)
            lease = get(db, "leases", settlement["lease_id"],
                        lock=True)
            b5_lock_fund_accounts(db)
            deposit = get(db, "deposits", settlement["deposit_id"],
                          lock=True)
            b5_lock_targets(db, values["lines"])
            part = get(db, "deposit_settlement_parts", part_id,
                       lock=True)
            refund = db.execute(
                """SELECT * FROM deposit_refunds WHERE tenant_id=?
                   AND part_id=? ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, part_id)).fetchone()
            if refund is not None and refund["status"] in (
                    "INSTRUCTED", "UNKNOWN"):
                conflict("返還義務が INSTRUCTED／UNKNOWN の間は"
                         "占用を更正で先行解放しません（§9.5 (v)）")
            old_lines = db.execute(
                """SELECT * FROM deposit_settlement_lines
                   WHERE tenant_id=? AND part_id=? AND
                   occupancy_active=1""",
                (TENANT_ID, part_id)).fetchall()
            for old in old_lines:
                if old["application_id"]:
                    insert(db, actor, "deposit_applications", dict(
                        deposit_id=deposit["id"],
                        application_path="COMPANY_HELD",
                        applied_to_kind=old["target_kind"],
                        applied_to_id=old["target_id"],
                        amount=int(old["applied_amount"]),
                        settlement_ref=settlement["id"],
                        reversal_of_id=int(old["application_id"]),
                        idempotency_key=(
                            f"b5-app-rev:{old['application_id']}")))
                db.execute(
                    """UPDATE deposit_settlement_lines
                       SET occupancy_active=0 WHERE tenant_id=?
                         AND id=?""", (TENANT_ID, old["id"]))
            last_rev = db.execute(
                """SELECT COALESCE(MAX(revision_seq),0) AS s FROM
                   deposit_settlement_part_revisions
                   WHERE tenant_id=? AND part_id=?""",
                (TENANT_ID, part_id)).fetchone()["s"]
            new_seq = int(last_rev) + 1
            d_total = 0
            for line in values["lines"]:
                b5_line_check(db, settlement, lease, line, part_id)
                d_total += int(line["applied_amount"])
            # The revision recomputes THIS part's obligation from
            # the balance attributable to it: money already settled
            # under the part's own refund obligation is added back
            # (the over-settled difference is exactly what a
            # recovery claim then pursues, section 9.5).
            balance_b = b5_deposit_balance(db, deposit) + (
                int(refund["settled_amount"]) if refund else 0)
            hold_h = b5_outstanding_h(
                db, settlement["id"],
                exclude_refund_id=refund["id"] if refund else None)
            reserve_r = b5_reserve_r(db, settlement["id"])
            q = min(balance_b - d_total - hold_h - reserve_r,
                    int(values["authorized_amount"]))
            if q < 0:
                conflict("Q が負になります。対账異常として更正を"
                         "拒否します")
            b5_apply_part_lines(db, actor, settlement, part, lease,
                                deposit, values["lines"], new_seq)
            snapshot = {
                "settlement_id": settlement["id"],
                "part_id": part_id, "revision_seq": new_seq,
                "amount_b": balance_b, "amount_d": d_total,
                "amount_h": hold_h, "amount_r": reserve_r,
                "amount_a": int(values["authorized_amount"]),
                "amount_q": q, "auto_link_evidence": False,
                "request": {"lines": values["lines"],
                            "authorized_amount":
                            values["authorized_amount"]},
            }
            snap_hash = b5_hash(b5_canon(snapshot))
            snapshot["snapshot_hash"] = snap_hash
            insert_append(db, actor,
                          "deposit_settlement_part_revisions", dict(
                    part_id=part_id, revision_seq=new_seq,
                    reason=values["reason"],
                    evidence_ref=values.get("evidence_ref"),
                    prev_revision_hash=part["snapshot_hash"],
                    revision_hash=snap_hash, amount_b=balance_b,
                    amount_d=d_total, amount_h=hold_h,
                    amount_r=reserve_r,
                    amount_a=int(values["authorized_amount"]),
                    amount_q=q,
                    lines_snapshot=b5_canon(values["lines"])))
            b5_update(db, actor, "deposit_settlement_parts", part, dict(
                amount_b=balance_b, amount_d=d_total, amount_h=hold_h,
                amount_r=reserve_r,
                amount_a=int(values["authorized_amount"]),
                amount_q=q, confirmed_snapshot=b5_canon(snapshot),
                snapshot_hash=snap_hash))
            if refund is not None:
                new_amount = max(q, int(refund["settled_amount"]))
                db.execute(
                    """UPDATE deposit_refunds SET amount=?,
                       revision_seq=? WHERE tenant_id=? AND id=?""",
                    (new_amount, new_seq, TENANT_ID, refund["id"]))
            b5_recompute_settlement_status(db, actor, settlement,
                                           lease, deposit)
            audit105(db, actor, "g105.b5.part.revise",
                     "deposit_settlement_parts", part_id,
                     ref=f"rev:{new_seq} Q:{q}")
            return {"part_id": part_id, "revision_seq": new_seq,
                    "amount_b": balance_b, "amount_d": d_total,
                    "amount_h": hold_h, "amount_r": reserve_r,
                    "amount_q": q, "snapshot_hash": snap_hash}

        return write(operation)

    # -- shortfall state machine ----------------------------------------
    @router.post("/deposit-settlements/{row_id}/shortfall-present")
    def b5_shortfall_present(row_id: int, payload: dict,
                             actor=Depends(manager)):
        def operation(db):
            settlement = get(db, "deposit_settlements", row_id,
                             lock=True)
            if settlement["status"] != "SHORTFALL_DETERMINED":
                conflict("SHORTFALL_DETERMINED の精算のみ提示"
                         "できます")
            b5_update(db, actor, "deposit_settlements", settlement,
                   dict(status="SHORTFALL_PRESENTED"))
            audit105(db, actor, "g105.b5.shortfall.present",
                     "deposit_settlements", row_id,
                     ref=f"amount:{settlement['shortfall_amount']}")
            return {"id": row_id, "status": "SHORTFALL_PRESENTED"}

        return write(operation)

    @router.post("/deposit-settlements/{row_id}/shortfall-transfer")
    def b5_shortfall_transfer(row_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, ("target_ref",),
                         required=("target_ref",))

        def operation(db):
            settlement = get(db, "deposit_settlements", row_id,
                             lock=True)
            if settlement["status"] not in (
                    "SHORTFALL_DETERMINED", "SHORTFALL_PRESENTED"):
                conflict("不足確定済みの精算のみ移管できます")
            case = db.execute(
                """SELECT * FROM termination_cases WHERE tenant_id=?
                   AND subject_type='LEASE' AND subject_id=?
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, settlement["lease_id"])).fetchone()
            if case is None:
                conflict("移管記録には termination case が必要です")
            transfer_id = insert(db, actor, "responsibility_transfers",
                                 dict(
                    transfer_id=0, case_id=int(case["case_id"]),
                    item_key="DEPOSIT_SHORTFALL",
                    transfer_kind="DEPOSIT_SHORTFALL_COLLECTION",
                    target_ref=values["target_ref"],
                    amount=int(settlement["shortfall_amount"]),
                    status="PENDING_ACCEPTANCE"))
            db.execute(
                """UPDATE responsibility_transfers SET transfer_id=?
                   WHERE tenant_id=? AND id=?""",
                (transfer_id, TENANT_ID, transfer_id))
            b5_update(db, actor, "deposit_settlements", settlement,
                   dict(status="SHORTFALL_TRACKING"))
            audit105(db, actor, "g105.b5.shortfall.transfer",
                     "deposit_settlements", row_id,
                     ref=f"transfer:{transfer_id}")
            return {"id": row_id, "status": "SHORTFALL_TRACKING",
                    "transfer_id": transfer_id}

        return write(operation)

    @router.post("/deposit-settlements/{row_id}/shortfall-resolve")
    def b5_shortfall_resolve(row_id: int, payload: dict,
                             actor=Depends(executive)):
        def operation(db):
            settlement = get(db, "deposit_settlements", row_id,
                             lock=True)
            if settlement["status"] not in (
                    "SHORTFALL_DETERMINED", "SHORTFALL_PRESENTED",
                    "SHORTFALL_TRACKING"):
                conflict("不足状態の精算のみ解消できます")
            b5_update(db, actor, "deposit_settlements", settlement,
                   dict(status="SHORTFALL_RESOLVED",
                        shortfall_amount=0))
            audit105(db, actor, "g105.b5.shortfall.resolve",
                     "deposit_settlements", row_id)
            return {"id": row_id, "status": "SHORTFALL_RESOLVED"}

        return write(operation)

    # -- 9.3 open items ---------------------------------------------------
    @router.post("/open-items/{row_id}/complete")
    def b5_complete_open_item(row_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, (
            "completion_basis", "final_charge_id", "completion_ref",
            "target_ref"),
            required=("completion_basis",))
        if values["completion_basis"] not in (
                "RECOVERED", "NOT_REQUIRED", "TRANSFERRED"):
            invalid("完了謂述は (i) 回収完了 (ii) 正式に不要 "
                    "(iii) 責任移転 のいずれかです")

        def operation(db):
            item = get(db, "open_items", row_id, lock=True)
            if item["status"] == "COMPLETED":
                conflict("完了済みの open_item です")
            if values["completion_basis"] == "RECOVERED":
                if not values.get("final_charge_id"):
                    conflict("完了謂述 (i): 最終請求の生成と回収"
                             "完了（消込済み）が必要です。"
                             "「請求済み」は完了ではありません")
                charge = get(db, "rent_charges",
                             int(values["final_charge_id"]),
                             lock=True)
                if b5_charge_unpaid(db, charge) != 0:
                    conflict("完了謂述 (i): 最終請求の回収が"
                             "完了していません")
            elif values["completion_basis"] == "NOT_REQUIRED":
                if not values.get("completion_ref"):
                    invalid("完了謂述 (ii): 正式に不要と確定した"
                            "根拠記録が必須です")
            else:
                if not values.get("target_ref"):
                    invalid("完了謂述 (iii): 責任移転記録の移管先"
                            "参照が必須です")
                settlement = get(db, "deposit_settlements",
                                 item["settlement_id"])
                case = db.execute(
                    """SELECT * FROM termination_cases
                       WHERE tenant_id=? AND subject_type='LEASE'
                         AND subject_id=? ORDER BY id DESC LIMIT 1""",
                    (TENANT_ID, settlement["lease_id"])).fetchone()
                if case is not None:
                    tid = insert(db, actor,
                                 "responsibility_transfers", dict(
                            transfer_id=0,
                            case_id=int(case["case_id"]),
                            item_key="OPEN_ITEM",
                            transfer_kind=(
                                "RESIDUAL_RECEIVABLE_COLLECTION"),
                            target_ref=values["target_ref"],
                            status="PENDING_ACCEPTANCE"))
                    db.execute(
                        """UPDATE responsibility_transfers
                           SET transfer_id=? WHERE tenant_id=?
                             AND id=?""",
                        (tid, TENANT_ID, tid))
            b5_update(db, actor, "open_items", item, dict(
                status="COMPLETED",
                completion_basis=values["completion_basis"],
                completion_ref=values.get("completion_ref")
                or values.get("target_ref"),
                final_charge_id=values.get("final_charge_id")))
            audit105(db, actor, "g105.b5.open_item.complete",
                     "open_items", row_id,
                     ref=values["completion_basis"])
            return {"id": row_id, "status": "COMPLETED"}

        return write(operation)

    @router.get("/deposit-settlements/{row_id}/meter-closure",
                dependencies=[Depends(b5_read)])
    def b5_meter_closure(row_id: int):
        with connect() as db:
            settlement = get(db, "deposit_settlements", row_id)
            items = db.execute(
                """SELECT status FROM open_items WHERE tenant_id=?
                   AND settlement_id=?""",
                (TENANT_ID, row_id)).fetchall()
            complete = all(i["status"] == "COMPLETED" for i in items)
            return {"settlement_id": row_id,
                    "meter_complete": complete,
                    "open_item_count": len(items),
                    "completed_count": sum(
                        1 for i in items
                        if i["status"] == "COMPLETED"),
                    "note": "§6.4 敷金精算項目の判定材料"
                    "（判定面は B3 実装を消費）"}

    # -- 9.5 disputes ------------------------------------------------------
    @router.post("/deposit-settlement-disputes", status_code=201)
    def b5_create_dispute(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "settlement_id", "settlement_line_id", "target_kind",
            "target_id", "content", "disputed_amount", "agreed_amount",
            "reserved_amount", "reserve_basis_ref", "evidence_ref"),
            required=("target_kind", "target_id", "content",
                      "disputed_amount"))

        def operation(db):
            row = b5_target(db, values["target_kind"],
                            values["target_id"])
            total_item = int(row["amount"])
            existing = db.execute(
                """SELECT COALESCE(SUM(disputed_amount +
                   agreed_amount),0) AS s FROM
                   deposit_settlement_disputes WHERE tenant_id=?
                   AND target_kind=? AND target_id=?
                   AND status IN ('OPEN','AGREED')""",
                (TENANT_ID, values["target_kind"],
                 int(values["target_id"]))).fetchone()["s"]
            # Section 9.5 four-amount model: the item amount is
            # split into agreed + disputed; the reserve is the
            # hold-back OF the disputed slice (it feeds R in the Q
            # formula), not a third additive slice.
            split = (int(values["disputed_amount"])
                     + int(values.get("agreed_amount") or 0))
            if int(existing) + split > total_item:
                invalid("合意済金額＋争点金額は項目金額を分割する"
                        "関係にあり、合計は項目金額を超えません")
            if int(values.get("reserved_amount") or 0) \
                    > int(values["disputed_amount"]):
                invalid("保留額は争点金額の内数であり、争点金額を"
                        "超えません")
            row_id = insert(db, actor, "deposit_settlement_disputes",
                            dict(
                    settlement_id=values.get("settlement_id"),
                    settlement_line_id=values.get(
                        "settlement_line_id"),
                    target_kind=values["target_kind"],
                    target_id=int(values["target_id"]),
                    content=values["content"],
                    disputed_amount=int(values["disputed_amount"]),
                    agreed_amount=int(
                        values.get("agreed_amount") or 0),
                    reserved_amount=int(
                        values.get("reserved_amount") or 0),
                    reserve_basis_ref=values.get("reserve_basis_ref"),
                    evidence_ref=values.get("evidence_ref"),
                    status="OPEN",
                    disputed_at=datetime.utcnow()))
            audit105(db, actor, "g105.b5.dispute.create",
                     "deposit_settlement_disputes", row_id)
            return {"id": row_id, "status": "OPEN",
                    "settlement_line_id":
                    values.get("settlement_line_id")}

        return write(operation)

    @router.post("/deposit-settlement-disputes/{row_id}/resolve")
    def b5_resolve_dispute(row_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, ("resolution_ref",),
                         required=("resolution_ref",))

        def operation(db):
            row = get(db, "deposit_settlement_disputes", row_id,
                      lock=True)
            if row["status"] == "RESOLVED":
                conflict("解決済みの異議です")
            b5_update(db, actor, "deposit_settlement_disputes", row,
                   dict(status="RESOLVED",
                        resolution_ref=values["resolution_ref"]))
            audit105(db, actor, "g105.b5.dispute.resolve",
                     "deposit_settlement_disputes", row_id,
                     ref=values["resolution_ref"])
            return {"id": row_id, "status": "RESOLVED"}

        return write(operation)

    @router.post("/deposit-settlement-disputes/{row_id}/escalate")
    def b5_escalate_dispute(row_id: int, payload: dict,
                            actor=Depends(manager)):
        def operation(db):
            row = get(db, "deposit_settlement_disputes", row_id,
                      lock=True)
            if row["status"] != "OPEN":
                conflict("OPEN の異議のみ升级できます")
            b5_update(db, actor, "deposit_settlement_disputes", row,
                   dict(status="ESCALATED"))
            return {"id": row_id, "status": "ESCALATED"}

        return write(operation)

    # -- PATCH-04-02 document qualification --------------------------------
    @router.get("/deposit-settlement-parts/{part_id}/"
                "document-qualification",
                dependencies=[Depends(b5_read)])
    def b5_document_qualification(part_id: int, revision_seq:
                                  int = None):
        with connect() as db:
            part = get(db, "deposit_settlement_parts", part_id)
            view = b5_part_view(db, part)
            effective = view["effective_revision_seq"]
            disputed = db.execute(
                """SELECT COALESCE(SUM(d.reserved_amount),0) AS s
                   FROM deposit_settlement_disputes d
                   JOIN deposit_settlement_lines l
                     ON l.tenant_id=d.tenant_id
                    AND l.target_kind=d.target_kind
                    AND l.target_id=d.target_id
                   WHERE d.tenant_id=? AND l.part_id=?
                     AND d.status='OPEN'""",
                (TENANT_ID, part_id)).fetchone()["s"]
            eligible = part["status"] == "CONFIRMED"
            reason = None
            if not eligible:
                reason = "PART_NOT_CONFIRMED"
            elif revision_seq is not None and \
                    int(revision_seq) != effective:
                eligible, reason = False, "REVISION_SUPERSEDED"
            return {
                "eligible": eligible, "reason": reason,
                "business_root_key": (
                    f"DEPOSIT-SETTLE:{part['settlement_id']}:{part_id}"),
                "source_fact_ref": {
                    "settlement_part_id": part_id,
                    "revision_seq": effective,
                    "snapshot_hash": part["snapshot_hash"]},
                "disputed_amount": int(disputed),
                "note": "確定と返還実績は別の事実であり、実際の"
                "返還前に支払完了とは表示しない"}

    @router.post("/deposit-settlements/{row_id}/attach-document")
    def b5_attach_document(row_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, (
            "part_id", "revision_seq", "snapshot_hash",
            "document_instance_id"),
            required=("part_id", "revision_seq", "snapshot_hash",
                      "document_instance_id"))

        def operation(db):
            settlement = get(db, "deposit_settlements", row_id,
                             lock=True)
            part = get(db, "deposit_settlement_parts",
                       int(values["part_id"]), lock=True)
            view = b5_part_view(db, part)
            if part["status"] != "CONFIRMED" or \
                    int(values["revision_seq"]) != \
                    view["effective_revision_seq"] or \
                    values["snapshot_hash"] != part["snapshot_hash"]:
                conflict("精算書の発行資格は具体的な part＋有効な "
                         "revision＋不可変スナップショットに绑定"
                         "します（PATCH-04-02）")
            b5_update(db, actor, "deposit_settlements", settlement, dict(
                document_instance_id=int(
                    values["document_instance_id"]),
                package_hash=values["snapshot_hash"]))
            audit105(db, actor, "g105.b5.settlement.attach_document",
                     "deposit_settlements", row_id,
                     ref=f"part:{part['id']}")
            return {"id": row_id,
                    "document_instance_id":
                    int(values["document_instance_id"])}

        return write(operation)

    # -- 9.6 restoration determinations -------------------------------------
    @router.post("/restoration-determinations", status_code=201)
    def b5_create_restoration(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "expense_item_id", "area", "cause_kind", "years_used",
            "repair_scope", "basis", "evidence_ref",
            "move_in_evidence_ref"),
            required=("expense_item_id", "cause_kind"))
        if values["cause_kind"] not in ("WEAR", "NEGLIGENCE",
                                        "OTHER"):
            invalid("損傷の原因区分が正しくありません")

        def operation(db):
            get(db, "expense_items", int(values["expense_item_id"]))
            attribution = "DETERMINED" if values.get(
                "move_in_evidence_ref") else "UNDETERMINED"
            row_id = insert(db, actor, "restoration_determinations",
                            dict(
                    expense_item_id=int(values["expense_item_id"]),
                    area=values.get("area"),
                    cause_kind=values["cause_kind"],
                    years_used=values.get("years_used"),
                    repair_scope=values.get("repair_scope"),
                    basis=values.get("basis"),
                    evidence_ref=values.get("evidence_ref"),
                    move_in_evidence_ref=values.get(
                        "move_in_evidence_ref"),
                    attribution_status=attribution,
                    determined_by=actor.user_id,
                    determined_at=datetime.utcnow()))
            audit105(db, actor, "g105.b5.restoration.create",
                     "restoration_determinations", row_id,
                     ref=attribution)
            return {"id": row_id, "attribution_status": attribution}

        return write(operation)

    @router.get("/expense-items/{item_id}/restoration-determination",
                dependencies=[Depends(b5_read)])
    def b5_get_restoration(item_id: int):
        with connect() as db:
            row = db.execute(
                """SELECT * FROM restoration_determinations
                   WHERE tenant_id=? AND expense_item_id=?
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, item_id)).fetchone()
            if row is None:
                raise HTTPException(404, "負担確定記録がありません")
            return row

    # -- PATCH-03-01 refund execution ---------------------------------------
    @router.get("/deposit-refunds/{row_id}",
                dependencies=[Depends(b5_read)])
    def b5_get_refund(row_id: int):
        with connect() as db:
            row = get(db, "deposit_refunds", row_id)
            view = dict(row)
            view["outstanding_amount"] = int(row["amount"]) \
                - int(row["settled_amount"])
            view["attempts"] = db.execute(
                """SELECT * FROM deposit_refund_attempts
                   WHERE tenant_id=? AND deposit_refund_id=?
                   ORDER BY attempt_seq""",
                (TENANT_ID, row_id)).fetchall()
            return view

    @router.post("/deposit-refunds/{row_id}/instruct")
    def b5_instruct_refund(row_id: int, payload: dict,
                           actor=Depends(hq_finance)):
        def operation(db):
            row = get(db, "deposit_refunds", row_id, lock=True)
            if row["status"] not in ("OPEN", "PARTIALLY_SETTLED"):
                conflict("起票できる状態の返還義務ではありません")
            b5_update(db, actor, "deposit_refunds", row,
                   dict(drafted_by=actor.user_id))
            audit105(db, actor, "g105.b5.refund.instruct",
                     "deposit_refunds", row_id)
            return {"id": row_id, "drafted_by": actor.user_id}

        return write(operation)

    def b5_handover_blocked(db, lease_id):
        arrangement = db.execute(
            """SELECT id FROM audit_logs
               WHERE action='g105.b4.handover_arrangement'
                 AND target_type='leases' AND target_id=? LIMIT 1""",
            (lease_id,)).fetchone()
        if arrangement is None:
            return False
        event = db.execute(
            """SELECT id FROM lifecycle_events WHERE tenant_id=?
               AND subject_type='LEASE' AND subject_id=?
               AND event_kind='RECONTRACT_HANDOVER'
               AND confirmation_status='CONFIRMED' LIMIT 1""",
            (TENANT_ID, lease_id)).fetchone()
        return event is None

    @router.post("/deposit-refunds/{row_id}/execute")
    def b5_execute_refund(row_id: int, payload: dict,
                          actor=Depends(executive)):
        values = body_of(payload, ("external_evidence_ref",
                                   "legal_basis_ref"))

        def operation(db):
            row = get(db, "deposit_refunds", row_id, lock=True)
            settlement = get(db, "deposit_settlements",
                             row["settlement_id"], lock=True)
            lease = get(db, "leases", settlement["lease_id"],
                        lock=True)
            b5_lock_fund_accounts(db)
            deposit = get(db, "deposits", row["deposit_id"],
                          lock=True)
            row = get(db, "deposit_refunds", row_id, lock=True)
            if row["drafted_by"] is None:
                conflict("返還実行は起票（hq_finance）が先行します")
            if int(row["drafted_by"]) == actor.user_id:
                raise HTTPException(
                    403, "承認は起票者以外の executive が行います"
                    "（§15）")
            if row["status"] not in ("OPEN", "PARTIALLY_SETTLED"):
                conflict("実行できる状態の返還義務ではありません")
            b5_assert_no_correction_hold(
                db, actor, settlement["management_contract_id"],
                settlement["id"])
            if b5_handover_blocked(db, lease["id"]):
                conflict("交接前の返還義務は実行資格を持ちません"
                         "（§8.2／PATCH-03-01）")
            outstanding = int(row["amount"]) - int(
                row["settled_amount"])
            seq = db.execute(
                """SELECT COALESCE(MAX(attempt_seq),0)+1 AS s FROM
                   deposit_refund_attempts WHERE tenant_id=?
                   AND deposit_refund_id=?""",
                (TENANT_ID, row_id)).fetchone()["s"]
            if row["custodian_type"] == "OWNER":
                if not values.get("external_evidence_ref"):
                    invalid("OWNER 保管の返還は外部事実の確認記録"
                            "が必須です（実出口は作りません）")
                attempt_id = insert_append(
                    db, actor, "deposit_refund_attempts", dict(
                        deposit_refund_id=row_id,
                        attempt_seq=int(seq),
                        executor_attempt_ref=(
                            f"DEPOSIT_REFUND:{row_id}:A{seq}"),
                        submitted_at=datetime.utcnow(),
                        channel="EXTERNAL_CONFIRMATION",
                        status="CONFIRMED", amount=outstanding,
                        bank_evidence_ref=values[
                            "external_evidence_ref"]))
                b5_update(db, actor, "deposit_refunds", row, dict(
                    status="EXTERNAL_CONFIRMED",
                    settled_amount=int(row["amount"]),
                    approved_by=actor.user_id))
                audit105(db, actor, "g105.b5.refund.execute_external",
                         "deposit_refunds", row_id)
                return {"id": row_id, "attempt_id": attempt_id,
                        "source_identity":
                        f"DEPOSIT_REFUND:{row_id}",
                        "external_confirmation": True}
            if row["custodian_type"] == "OTHER" and \
                    not values.get("legal_basis_ref"):
                invalid("OTHER 保管の返還は独立した合法処置の根拠"
                        "記録が必須です")
            hold_total = b5_outstanding_h(db, settlement["id"])
            balance = b5_deposit_balance(db, deposit)
            if hold_total > balance:
                conflict("資金資格は特定 deposit の未占用残額に"
                         "限定されます（自義務の占用は実行を"
                         "妨げません）")
            attempt_id = insert_append(
                db, actor, "deposit_refund_attempts", dict(
                    deposit_refund_id=row_id, attempt_seq=int(seq),
                    executor_attempt_ref=(
                        f"DEPOSIT_REFUND:{row_id}:A{seq}"),
                    submitted_at=datetime.utcnow(), channel="BANK",
                    status="SUBMITTED", amount=outstanding))
            b5_update(db, actor, "deposit_refunds", row, dict(
                status="INSTRUCTED", approved_by=actor.user_id))
            audit105(db, actor, "g105.b5.refund.execute",
                     "deposit_refunds", row_id,
                     ref=f"attempt:{seq}")
            return {"id": row_id, "attempt_id": attempt_id,
                    "source_identity": f"DEPOSIT_REFUND:{row_id}",
                    "status": "INSTRUCTED"}

        return write(operation)

    @router.post("/deposit-refund-attempts/{attempt_id}/result")
    def b5_refund_attempt_result(attempt_id: int, payload: dict,
                                 actor=Depends(finance_or_exec)):
        values = body_of(payload, (
            "result", "amount", "bank_evidence_ref",
            "not_debited_evidence_ref"),
            required=("result",))
        if values["result"] not in ("CONFIRMED", "FAILED",
                                     "UNKNOWN", "RETURNED"):
            invalid("result が正しくありません")

        def operation(db):
            # Positive control (acceptance 14.6-3): registering a
            # bank result that has actually occurred is NEVER
            # blocked by a hold or a consumer gate.
            attempt = get(db, "deposit_refund_attempts", attempt_id,
                          lock=True)
            refund = get(db, "deposit_refunds",
                         attempt["deposit_refund_id"], lock=True)
            settlement = get(db, "deposit_settlements",
                             refund["settlement_id"], lock=True)
            deposit = get(db, "deposits", refund["deposit_id"],
                          lock=True)
            result = values["result"]
            amount = int(values.get("amount") or 0)
            if result == "CONFIRMED":
                if not values.get("bank_evidence_ref"):
                    invalid("銀行証拠参照が必須です")
                clash = db.execute(
                    """SELECT id FROM deposit_refund_attempts
                       WHERE tenant_id=? AND bank_evidence_ref=?
                         AND id<>?""",
                    (TENANT_ID, values["bank_evidence_ref"],
                     attempt_id)).fetchone()
                if clash is not None:
                    conflict("銀行証拠は 1 件の attempt にのみ"
                             "帰属させます（使い回し禁止）")
                if amount <= 0 or amount > int(attempt["amount"]):
                    invalid("確定額は試行額の範囲内です")
                db.execute(
                    """UPDATE deposit_refund_attempts SET status=
                       'CONFIRMED', bank_evidence_ref=? WHERE
                       tenant_id=? AND id=?""",
                    (values["bank_evidence_ref"], TENANT_ID,
                     attempt_id))
                if refund["custodian_type"] == "MANAGER":
                    db.execute(
                        """UPDATE deposits SET refunded_amount=
                           refunded_amount+? WHERE tenant_id=?
                             AND id=?""",
                        (amount, TENANT_ID, deposit["id"]))
                settled = int(refund["settled_amount"]) + amount
                new_status = "CONFIRMED" if settled >= int(
                    refund["amount"]) else "PARTIALLY_SETTLED"
                b5_update(db, actor, "deposit_refunds", refund, dict(
                    status=new_status, settled_amount=settled,
                    bank_evidence_ref=values["bank_evidence_ref"]))
                if new_status == "CONFIRMED":
                    b5_update(db, actor, "deposit_settlements",
                           settlement,
                           dict(actual_completed_at=datetime
                                .utcnow()))
                audit105(db, actor, "g105.b5.refund.result_confirmed",
                         "deposit_refund_attempts", attempt_id,
                         ref=f"amount:{amount}")
                return {"attempt_id": attempt_id,
                        "refund_status": new_status,
                        "settled_amount": settled}
            if result == "RETURNED":
                if not values.get("bank_evidence_ref"):
                    invalid("組戻しは銀行証拠が必須です")
                if int(refund["settled_amount"]) < amount \
                        or amount <= 0:
                    invalid("戻入額は清償済額の範囲内です")
                rev_id = insert(db, actor, "reversal_records", dict(
                    reversal_id=0, reversal_of=attempt_id,
                    reversal_kind="DEPOSIT_REFUND_RETURN",
                    amount=amount,
                    bank_evidence_ref=values["bank_evidence_ref"],
                    basis_ref=f"DEPOSIT_REFUND:{refund['id']}",
                    idempotency_key=(
                        f"b5-return:{attempt_id}:"
                        f"{values['bank_evidence_ref']}")))
                db.execute(
                    """UPDATE reversal_records SET reversal_id=?
                       WHERE tenant_id=? AND id=?""",
                    (rev_id, TENANT_ID, rev_id))
                if refund["custodian_type"] == "MANAGER":
                    db.execute(
                        """UPDATE deposits SET refunded_amount=
                           refunded_amount-? WHERE tenant_id=?
                             AND id=?""",
                        (amount, TENANT_ID, deposit["id"]))
                settled = int(refund["settled_amount"]) - amount
                b5_update(db, actor, "deposit_refunds", refund, dict(
                    status="PARTIALLY_SETTLED",
                    settled_amount=settled))
                audit105(db, actor, "g105.b5.refund.result_returned",
                         "deposit_refund_attempts", attempt_id,
                         ref=f"reversal:{rev_id}")
                return {"attempt_id": attempt_id,
                        "reversal_record_id": rev_id,
                        "settled_amount": settled}
            if result == "FAILED":
                if not values.get("not_debited_evidence_ref"):
                    invalid("FAILED の確定には未出金の銀行証拠確認"
                            "が必須です")
                db.execute(
                    """UPDATE deposit_refund_attempts SET status=
                       'FAILED', not_debited_evidence_ref=? WHERE
                       tenant_id=? AND id=?""",
                    (values["not_debited_evidence_ref"], TENANT_ID,
                     attempt_id))
                b5_update(db, actor, "deposit_refunds", refund,
                       dict(status="OPEN"))
                audit105(db, actor, "g105.b5.refund.result_failed",
                         "deposit_refund_attempts", attempt_id)
                return {"attempt_id": attempt_id,
                        "refund_status": "OPEN"}
            db.execute(
                """UPDATE deposit_refund_attempts SET status=
                   'UNKNOWN' WHERE tenant_id=? AND id=?""",
                (TENANT_ID, attempt_id))
            b5_update(db, actor, "deposit_refunds", refund,
                   dict(status="UNKNOWN"))
            audit105(db, actor, "g105.b5.refund.result_unknown",
                     "deposit_refund_attempts", attempt_id)
            return {"attempt_id": attempt_id,
                    "refund_status": "UNKNOWN"}

        return write(operation)

    @router.post("/deposit-refunds/{row_id}/resubmit")
    def b5_resubmit_refund(row_id: int, payload: dict,
                           actor=Depends(executive)):
        values = body_of(payload, (
            "not_debited_evidence_ref", "executive_decision_ref"),
            required=("not_debited_evidence_ref",))

        def operation(db):
            row = get(db, "deposit_refunds", row_id, lock=True)
            if row["status"] == "UNKNOWN":
                conflict("UNKNOWN の間は再送信しません。結果が"
                         "確定してから再提出します")
            if row["status"] != "OPEN":
                conflict("再提出できる状態ではありません")
            last = db.execute(
                """SELECT * FROM deposit_refund_attempts
                   WHERE tenant_id=? AND deposit_refund_id=?
                   ORDER BY attempt_seq DESC LIMIT 1""",
                (TENANT_ID, row_id)).fetchone()
            if last is None or last["status"] != "FAILED" or \
                    not last["not_debited_evidence_ref"]:
                conflict("再試行は銀行証拠により未出金が確認"
                         "できた場合に限ります")
            if int(row["resubmit_count"]) >= 3 and \
                    not values.get("executive_decision_ref"):
                conflict("再提出上限 3 回に到達しました。"
                         "executive の裁決記録が必要です")
            seq = int(last["attempt_seq"]) + 1
            outstanding = int(row["amount"]) - int(
                row["settled_amount"])
            attempt_id = insert_append(
                db, actor, "deposit_refund_attempts", dict(
                    deposit_refund_id=row_id, attempt_seq=seq,
                    executor_attempt_ref=(
                        f"DEPOSIT_REFUND:{row_id}:A{seq}"),
                    submitted_at=datetime.utcnow(), channel="BANK",
                    status="SUBMITTED", amount=outstanding,
                    not_debited_evidence_ref=values[
                        "not_debited_evidence_ref"]))
            b5_update(db, actor, "deposit_refunds", row, dict(
                status="INSTRUCTED",
                resubmit_count=int(row["resubmit_count"]) + 1))
            audit105(db, actor, "g105.b5.refund.resubmit",
                     "deposit_refunds", row_id, ref=f"seq:{seq}")
            return {"id": row_id, "attempt_id": attempt_id,
                    "attempt_seq": seq}

        return write(operation)

    @router.post("/deposit-refunds/{row_id}/convert")
    def b5_convert_refund(row_id: int, payload: dict,
                          actor=Depends(executive)):
        values = body_of(payload, ("new_deposit_id",),
                         required=("new_deposit_id",))

        def operation(db):
            row = get(db, "deposit_refunds", row_id, lock=True)
            settlement = get(db, "deposit_settlements",
                             row["settlement_id"], lock=True)
            lease = get(db, "leases", settlement["lease_id"],
                        lock=True)
            b5_lock_fund_accounts(db)
            old_deposit = get(db, "deposits", row["deposit_id"],
                              lock=True)
            new_deposit = get(db, "deposits",
                              int(values["new_deposit_id"]), lock=True)
            row = get(db, "deposit_refunds", row_id, lock=True)
            arrangement = db.execute(
                """SELECT detail FROM audit_logs
                   WHERE action='g105.b4.handover_arrangement'
                     AND target_type='leases' AND target_id=?
                   ORDER BY id DESC LIMIT 1""",
                (lease["id"],)).fetchone()
            detail = (_jload(arrangement["detail"], {})
                      if arrangement else {}) or {}
            ref = detail.get("ref") or {}
            if ref.get("deposit_path") != "CONVERSION":
                conflict("変換は引継ぎ安排で経路 (b) が記録された"
                         "場合にのみ成立します（§9.7）")
            # Acceptance 14.6-3 (b): conversion settles the old
            # obligation fragment -- same consumer gate as the
            # refund-execution and recovery-consumption points.
            b5_assert_no_correction_hold(
                db, actor, settlement["management_contract_id"],
                settlement["id"])
            if row["status"] != "OPEN" or \
                    int(row["settled_amount"]) != 0:
                conflict("変換の対象は未清償の残額片段のみです"
                         "（実行状態・清償済み片段は変換不可）")
            if old_deposit["custodian_type"] != "MANAGER" or \
                    new_deposit["custodian_type"] != "MANAGER":
                conflict("変換は同一保管主体（MANAGER→MANAGER）"
                         "の場合にのみ成立します")
            amount = int(row["amount"])
            group_id = f"CG:{lease['id']}:{new_deposit['lease_id']}"
            try:
                db.execute(
                    """UPDATE deposit_refunds SET
                       conversion_group_id=?, settled_amount=?,
                       status='CONFIRMED' WHERE tenant_id=? AND id=?""",
                    (group_id, amount, TENANT_ID, row_id))
            except IntegrityError:
                conflict("同一引継ぎ安排からは conversion_group "
                         "は 1 件のみです")
            db.execute(
                """UPDATE deposits SET transferred_amount=
                   transferred_amount+? WHERE tenant_id=? AND id=?""",
                (amount, TENANT_ID, old_deposit["id"]))
            db.execute(
                """UPDATE deposits SET received_amount=
                   received_amount+? WHERE tenant_id=? AND id=?""",
                (amount, TENANT_ID, new_deposit["id"]))
            account = db.execute(
                """SELECT id FROM fund_accounts WHERE tenant_id=?
                   ORDER BY id LIMIT 1""", (TENANT_ID,)).fetchone()
            if account is not None:
                for direction, dep in (("OUT", old_deposit),
                                       ("IN", new_deposit)):
                    insert(db, actor, "fund_ledger_entries", dict(
                        entry_code=(f"B5-CG-{row_id}-{direction}"),
                        transaction_group_id=group_id,
                        fund_account_id=int(account["id"]),
                        management_contract_id=
                        dep["management_contract_id"],
                        fund_category="DEPOSIT",
                        entry_type="CONVERSION",
                        direction=direction, amount=amount,
                        posting_date=datetime.utcnow().date(),
                        accounting_month=str(
                            datetime.utcnow().date())[:7] + "-01",
                        source_type="DEPOSIT_CONVERSION",
                        source_id=row_id))
            audit105(db, actor, "g105.b5.refund.convert",
                     "deposit_refunds", row_id, ref=group_id)
            return {"id": row_id, "conversion_group_id": group_id,
                    "amount": amount,
                    "old_decrease": amount, "offset_amount": amount,
                    "new_increase": amount}

        return write(operation)

    # -- 9.5 recovery claims + PATCH-03-10 -----------------------------------
    def b5_claim_view(db, claim):
        view = dict(claim)
        view["remaining_amount"] = int(claim["amount"]) \
            - int(claim["recovered_amount"]) \
            - int(claim["offset_amount"])
        last_off = db.execute(
            """SELECT id FROM reversal_records WHERE tenant_id=?
               AND reversal_kind='RECOVERY_OFFSET'
               AND basis_ref LIKE ? ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, f"claim:{claim['id']}:%")).fetchone()
        view["last_offset_record_id"] = last_off["id"] \
            if last_off else None
        return view

    @router.post("/recovery-claims", status_code=201)
    def b5_generate_claim(payload: dict,
                          actor=Depends(service_only)):
        values = body_of(payload, (
            "part_id", "revision_seq", "basis_kind", "basis_id",
            "amount", "debtor_party_id", "source_fund_category"),
            required=("part_id", "revision_seq", "basis_kind",
                      "basis_id", "amount", "debtor_party_id",
                      "source_fund_category"))
        if values["basis_kind"] not in ("AGREEMENT_EVENT",
                                        "LEGAL_DETERMINATION"):
            invalid("回収債権の生成根拠は新しい合意事実又は "
                    "CONFIRMED の legal_determinations のみです")

        def operation(db):
            part = get(db, "deposit_settlement_parts",
                       int(values["part_id"]))
            if part["status"] != "CONFIRMED":
                conflict("確定済み part の更正事務からのみ生成"
                         "します")
            if values["basis_kind"] == "AGREEMENT_EVENT":
                basis = get(db, "lifecycle_events",
                            int(values["basis_id"]))
                if basis["event_kind"] != "RECOVERY_CLAIM_BASIS" \
                        or basis[
                            "confirmation_status"] != "CONFIRMED":
                    conflict("根拠の合意事実が CONFIRMED では"
                             "ありません")
            else:
                basis = get(db, "legal_determinations",
                            int(values["basis_id"]))
                if basis["determination_status"] != "CONFIRMED":
                    conflict("根拠の legal_determinations が "
                             "CONFIRMED ではありません")
            idem = (f"{values['part_id']}:{values['revision_seq']}:"
                    f"{values['basis_kind']}:{values['basis_id']}")
            try:
                claim_id = insert(db, actor, "recovery_claims", dict(
                    settlement_part_id=int(values["part_id"]),
                    part_revision_seq=int(values["revision_seq"]),
                    basis_kind=values["basis_kind"],
                    basis_ref=(f"{values['basis_kind']}:"
                               f"{values['basis_id']}"),
                    debtor_party_id=int(values["debtor_party_id"]),
                    debtor_snapshot=b5_canon({
                        "party_id": int(values["debtor_party_id"]),
                        "fixed_at_generation": True}),
                    amount=int(values["amount"]), recovered_amount=0,
                    offset_amount=0,
                    source_fund_category=values[
                        "source_fund_category"],
                    status="OPEN", idempotency_key=idem))
            except IntegrityError:
                conflict("同一の（対象精算 revision＋根拠記録）"
                         "からは回収債権を二重に生成しません")
            db.execute(
                """UPDATE recovery_claims SET claim_id=?
                   WHERE tenant_id=? AND id=?""",
                (claim_id, TENANT_ID, claim_id))
            audit105(db, actor, "g105.b5.recovery.generate",
                     "recovery_claims", claim_id, ref=idem)
            return {"id": claim_id, "claim_id": claim_id,
                    "idempotency_key": idem}

        return write(operation)

    @router.get("/recovery-claims/{row_id}",
                dependencies=[Depends(b5_read)])
    def b5_get_claim(row_id: int):
        with connect() as db:
            claim = get(db, "recovery_claims", row_id)
            return b5_claim_view(db, claim)

    @router.post("/recovery-claims/{row_id}/apply-payment")
    def b5_apply_payment(row_id: int, payload: dict,
                         actor=Depends(hq_finance)):
        values = body_of(payload, (
            "payment_id", "amount", "attribution_fund_account_id"),
            required=("payment_id", "amount",
                      "attribution_fund_account_id"))

        def operation(db):
            claim = get(db, "recovery_claims", row_id, lock=True)
            settlement_part = get(db, "deposit_settlement_parts",
                                  claim["settlement_part_id"])
            settlement = get(db, "deposit_settlements",
                             settlement_part["settlement_id"])
            lease = get(db, "leases", settlement["lease_id"],
                        lock=True)
            b5_assert_no_correction_hold(
                db, actor, settlement["management_contract_id"],
                settlement["id"])
            account = get(db, "fund_accounts",
                          int(values["attribution_fund_account_id"]),
                          lock=True)
            payment = get(db, "payments", int(values["payment_id"]),
                          lock=True)
            if claim["status"] != "OPEN":
                conflict("OPEN の回収債権のみ消込できます")
            if payment["payer_party_id"] is None or int(
                    payment["payer_party_id"]) != int(
                    claim["debtor_party_id"]):
                conflict("消込の三者対応が取れません（入金の"
                         "支払者と債権の債務主体スナップショット"
                         "が一致しません）")
            if int(payment["fund_account_id"]) != int(account["id"]):
                conflict("消込の三者対応が取れません（入金口座と"
                         "帰属資金口座が一致しません）")
            amount = int(values["amount"])
            remaining = int(claim["amount"]) - int(
                claim["recovered_amount"]) - int(
                claim["offset_amount"])
            if amount <= 0 or amount > remaining:
                conflict("消込累計は有効債権額を超えません")
            seq = db.execute(
                """SELECT COUNT(*) AS n FROM reversal_records
                   WHERE tenant_id=? AND
                   reversal_kind='RECOVERY_APPLICATION'
                   AND reversal_of=?""",
                (TENANT_ID, row_id)).fetchone()["n"]
            rec_id = insert(db, actor, "reversal_records", dict(
                reversal_id=0, reversal_of=row_id,
                reversal_kind="RECOVERY_APPLICATION", amount=amount,
                basis_ref=f"payment:{payment['id']}",
                idempotency_key=(
                    f"b5-rcapp:{row_id}:{payment['id']}:{seq}")))
            db.execute(
                """UPDATE reversal_records SET reversal_id=?
                   WHERE tenant_id=? AND id=?""",
                (rec_id, TENANT_ID, rec_id))
            recovered = int(claim["recovered_amount"]) + amount
            new_status = "SETTLED" if recovered + int(
                claim["offset_amount"]) >= int(
                claim["amount"]) else "OPEN"
            b5_update(db, actor, "recovery_claims", claim, dict(
                recovered_amount=recovered, status=new_status))
            audit105(db, actor, "g105.b5.recovery.apply_payment",
                     "recovery_claims", row_id,
                     ref=f"payment:{payment['id']}")
            return {"id": row_id, "recovered_amount": recovered,
                    "remaining_amount": int(claim["amount"])
                    - recovered - int(claim["offset_amount"]),
                    "status": new_status,
                    "record_id": rec_id,
                    "source_fund_category":
                    claim["source_fund_category"]}

        return write(operation)

    @router.post("/recovery-claims/{row_id}/offset")
    def b5_offset_claim(row_id: int, payload: dict,
                        actor=Depends(executive)):
        values = body_of(payload, (
            "liability_refund_id", "amount", "legal_basis_ref",
            "drafted_by"),
            required=("liability_refund_id", "amount",
                      "legal_basis_ref", "drafted_by"))
        if int(values["drafted_by"]) == actor.user_id:
            raise HTTPException(
                403, "相殺の承認は起票者以外の executive が行い"
                "ます（§15）")

        def operation(db):
            claim = get(db, "recovery_claims", row_id, lock=True)
            refund = get(db, "deposit_refunds",
                         int(values["liability_refund_id"]),
                         lock=True)
            if claim["status"] != "OPEN":
                conflict("OPEN の回収債権のみ相殺できます")
            # Acceptance 14.6-3 (b): the offset is a recovery
            # consumption commit point too -- the consumer gate
            # locks the guard rows of the liability-side settlement
            # and re-validates under the lock before any amount is
            # settled on either side.
            liability_settlement = get(
                db, "deposit_settlements", refund["settlement_id"],
                lock=True)
            b5_assert_no_correction_hold(
                db, actor,
                liability_settlement["management_contract_id"],
                liability_settlement["id"])
            if int(refund["rights_holder_party_id"] or 0) != int(
                    claim["debtor_party_id"]):
                conflict("相殺は同一当事者に対して当社が負う金額"
                         "との間でのみ行います")
            c_remain = int(claim["amount"]) - int(
                claim["recovered_amount"]) - int(
                claim["offset_amount"])
            l_remain = int(refund["amount"]) - int(
                refund["settled_amount"])
            h_existing = 0
            for rec in db.execute(
                    """SELECT * FROM reversal_records
                       WHERE tenant_id=? AND
                       reversal_kind='RECOVERY_OFFSET'
                       AND reversal_of=?""",
                    (TENANT_ID, refund["id"])).fetchall():
                reversed_amt = db.execute(
                    """SELECT COALESCE(SUM(amount),0) AS s FROM
                       reversal_records WHERE tenant_id=? AND
                       reversal_kind='RECOVERY_REVERSAL'
                       AND reversal_of=?""",
                    (TENANT_ID, rec["id"])).fetchone()["s"]
                h_existing += int(rec["amount"]) - int(reversed_amt)
            cap = min(c_remain, l_remain - h_existing)
            amount = min(int(values["amount"]), cap)
            if amount <= 0:
                conflict("相殺上限 S ≤ min(C, L−H) が 0 以下です")
            seq = db.execute(
                """SELECT COUNT(*) AS n FROM reversal_records
                   WHERE tenant_id=? AND
                   reversal_kind='RECOVERY_OFFSET' AND reversal_of=?""",
                (TENANT_ID, refund["id"])).fetchone()["n"]
            rec_id = insert(db, actor, "reversal_records", dict(
                reversal_id=0, reversal_of=int(refund["id"]),
                reversal_kind="RECOVERY_OFFSET", amount=amount,
                basis_ref=f"claim:{row_id}:{values['legal_basis_ref']}",
                idempotency_key=(
                    f"b5-rcoff:{row_id}:{refund['id']}:{seq}")))
            db.execute(
                """UPDATE reversal_records SET reversal_id=?
                   WHERE tenant_id=? AND id=?""",
                (rec_id, TENANT_ID, rec_id))
            offset_total = int(claim["offset_amount"]) + amount
            new_status = "SETTLED" if offset_total + int(
                claim["recovered_amount"]) >= int(
                claim["amount"]) else "OPEN"
            b5_update(db, actor, "recovery_claims", claim, dict(
                offset_amount=offset_total, status=new_status))
            settled = int(refund["settled_amount"]) + amount
            b5_update(db, actor, "deposit_refunds", refund, dict(
                settled_amount=settled,
                status="CONFIRMED" if settled >= int(
                    refund["amount"]) else "PARTIALLY_SETTLED"))
            audit105(db, actor, "g105.b5.recovery.offset",
                     "recovery_claims", row_id,
                     ref=f"S:{amount} cap:{cap}")
            return {"id": row_id, "offset_amount": amount,
                    "offset_total": offset_total,
                    "remaining_amount": int(claim["amount"])
                    - int(claim["recovered_amount"]) - offset_total,
                    "cap": cap, "record_id": rec_id}

        return write(operation)

    @router.post("/recovery-claims/{row_id}/reverse")
    def b5_reverse_claim(row_id: int, payload: dict,
                         actor=Depends(executive)):
        values = body_of(payload, ("record_id", "amount"),
                         required=("record_id", "amount"))

        def operation(db):
            claim = get(db, "recovery_claims", row_id, lock=True)
            record = get(db, "reversal_records",
                         int(values["record_id"]), lock=True)
            already = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s FROM
                   reversal_records WHERE tenant_id=? AND
                   reversal_kind='RECOVERY_REVERSAL'
                   AND reversal_of=?""",
                (TENANT_ID, record["id"])).fetchone()["s"]
            amount = int(values["amount"])
            if amount <= 0 or amount > int(record["amount"]) \
                    - int(already):
                conflict("逆向額は原実行額から既逆向額を差し引い"
                         "た残額を超えません")
            rev_id = insert(db, actor, "reversal_records", dict(
                reversal_id=0, reversal_of=int(record["id"]),
                reversal_kind="RECOVERY_REVERSAL", amount=amount,
                basis_ref=f"claim:{row_id}",
                idempotency_key=(
                    f"b5-rcrev:{record['id']}:{int(already)}")))
            db.execute(
                """UPDATE reversal_records SET reversal_id=?
                   WHERE tenant_id=? AND id=?""",
                (rev_id, TENANT_ID, rev_id))
            recovered = int(claim["recovered_amount"])
            offset = int(claim["offset_amount"])
            if record["reversal_kind"] == "RECOVERY_APPLICATION":
                recovered -= amount
                b5_update(db, actor, "recovery_claims", claim, dict(
                    recovered_amount=recovered, status="OPEN"))
            elif record["reversal_kind"] == "RECOVERY_OFFSET":
                offset -= amount
                b5_update(db, actor, "recovery_claims", claim, dict(
                    offset_amount=offset, status="OPEN"))
                refund = get(db, "deposit_refunds",
                             int(record["reversal_of"]), lock=True)
                settled = int(refund["settled_amount"]) - amount
                b5_update(db, actor, "deposit_refunds", refund, dict(
                    settled_amount=settled,
                    status="PARTIALLY_SETTLED" if settled > 0
                    else "OPEN"))
            else:
                invalid("逆向対象の記録種別が正しくありません")
            audit105(db, actor, "g105.b5.recovery.reverse",
                     "recovery_claims", row_id,
                     ref=f"record:{record['id']}")
            return {"id": row_id,
                    "remaining_amount": int(claim["amount"])
                    - recovered - offset}

        return write(operation)

    @router.post("/recovery-claims/{row_id}/writeoff")
    def b5_writeoff_claim(row_id: int, payload: dict,
                          actor=Depends(executive)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            claim = get(db, "recovery_claims", row_id, lock=True)
            if claim["status"] != "OPEN":
                conflict("OPEN の回収債権のみ WRITTEN_OFF できます")
            b5_update(db, actor, "recovery_claims", claim, dict(
                status="WRITTEN_OFF",
                writeoff_reason=values["reason"]))
            audit105(db, actor, "g105.b5.recovery.writeoff",
                     "recovery_claims", row_id)
            return {"id": row_id, "status": "WRITTEN_OFF"}

        return write(operation)



    # =====================================================================
    # G1-05 B6: dunning (spec 12), periodic inspections (13.1), fire
    # insurance (13.2), vacancy listings (13.3), work-order production
    # reinforcement + PATCH-02-09 mirror (13.4), criterion consumption
    # (14.2 / PATCH-04-08), the section 15 permission integration
    # (incl. the F-B5-5 / F-B5-6 refinements) and the document-type
    # enablement (PATCH-04-01 / 04-03 / 04-06, section 18.3 matrix).
    # =====================================================================
    b6_read = require_roles("executive", "hq_finance", "manager")
    b6_finance = require_roles("hq_finance")
    JST_OFFSET = timedelta(hours=9)
    DUNNING_STAGE_DAYS = 30  # stage 1: 1..30 days overdue; stage 2: 31+
    LEGAL_EFFECT_NOTE = (
        "催告の法律効果は系統が自動判定しません。実際に送付された"
        "通知の法律効果は事案ごとに判断し、必要に応じて "
        "legal_determinations に確認記録として保持します。")
    WORK_ORDER_CATEGORY_CODES = {
        "REPAIR", "RESTORATION", "EQUIPMENT_REPLACEMENT", "OTHER_WORK"}
    # Section 18.3 operation matrix for the B6-enabled document types:
    # draft / second-person confirmation / document package / ISSUE /
    # provision start, per type. "NONE" = the stage does not exist.
    B6_DOCUMENT_MATRIX = {
        "RENEWAL_NOTICE": {
            "draft": "manager", "confirm": "executive",
            "package": "SYSTEM", "issue": "manager",
            "provide": "manager"},
        "RENEWAL_NOTICE_LEASE": {
            "draft": "manager", "confirm": "executive",
            "package": "SYSTEM", "issue": "manager",
            "provide": "manager"},
        "DUNNING_REMINDER": {
            "draft": "manager", "confirm": "NONE",
            "package": "SYSTEM", "issue": "manager",
            "provide": "manager"},
        "DUNNING_DEMAND": {
            "draft": "manager", "confirm": "executive",
            "package": "SYSTEM", "issue": "executive",
            "provide": "executive"},
        "DEPOSIT_SETTLEMENT": {
            "draft": "hq_finance", "confirm": "executive",
            "package": "SYSTEM", "issue": "executive",
            "provide": "hq_finance"},
    }

    def b6_jst_today():
        return (datetime.utcnow() + JST_OFFSET).date()

    def b6_add_months(anchor, months):
        """Month addition with month-end clamping (13.1): Jan 31 + 1
        month is the last day of February, never Mar 3."""
        total = (anchor.year * 12 + (anchor.month - 1)) + int(months)
        year, month0 = divmod(total, 12)
        month = month0 + 1
        day = min(anchor.day, monthrange(year, month)[1])
        return date(year, month, day)

    def b6_pdate(value, field):
        if value is None:
            return None
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            invalid(f"{field} の日付が正しくありません")

    def b6_charge_settled(db, charge):
        return int(charge["amount"]) - b5_charge_unpaid(db, charge)

    def b6_case_charges(db, case):
        """Charges whose responsibility snapshot places them in this
        case (debtor + creditor + creditor_source triple)."""
        rows = db.execute(
            """SELECT * FROM rent_charges WHERE tenant_id=?
               AND debtor_party_id=? AND creditor_party_id=?
               AND creditor_source=? AND status<>'CANCELLED'
               ORDER BY id""",
            (TENANT_ID, case["debtor_party_id"],
             case["creditor_party_id"], case["creditor_source"])).fetchall()
        if case["lease_id"] is not None:
            rows = [r for r in rows
                    if int(r["lease_id"]) == int(case["lease_id"])]
        return rows

    def b6_stage_for(charge, as_of):
        due = charge["due_date"]
        if isinstance(due, datetime):
            due = due.date()
        overdue = (as_of - due).days
        if overdue <= 0:
            return 0
        return 1 if overdue <= DUNNING_STAGE_DAYS else 2

    def b6_active_promises(db, case_id):
        contacts = db.execute(
            """SELECT * FROM dunning_contacts WHERE tenant_id=?
               AND case_id=? AND contact_kind IN
                 ('PROMISE','PROMISE_CORRECTION')
               ORDER BY contact_seq""",
            (TENANT_ID, case_id)).fetchall()
        superseded = set()
        withdrawn = set()
        for row in db.execute(
                """SELECT * FROM dunning_contacts WHERE tenant_id=?
                   AND case_id=? AND contact_kind IN
                     ('PROMISE_CORRECTION','PROMISE_WITHDRAWAL')
                   ORDER BY contact_seq""",
                (TENANT_ID, case_id)).fetchall():
            if row["supersedes_contact_id"] is not None:
                superseded.add(int(row["supersedes_contact_id"]))
                if row["contact_kind"] == "PROMISE_WITHDRAWAL":
                    withdrawn.add(int(row["supersedes_contact_id"]))
        return [c for c in contacts
                if int(c["id"]) not in superseded
                and int(c["id"]) not in withdrawn]

    def b6_promise_allocations(db, contact_id):
        """Current allocation view of a promise: the highest
        allocation_seq row per charge (originals are never rewritten;
        redistributions are correction rows, spec 12.3)."""
        rows = db.execute(
            """SELECT * FROM dunning_promise_allocations
               WHERE tenant_id=? AND contact_id=? ORDER BY charge_id,
               allocation_seq""",
            (TENANT_ID, contact_id)).fetchall()
        current = {}
        original = {}
        for row in rows:
            if int(row["allocation_seq"]) == 1:
                original[int(row["charge_id"])] = int(
                    row["allocated_amount"])
            current[int(row["charge_id"])] = int(row["allocated_amount"])
        return current, original

    def b6_compute_reserves(db, case, charges_by_id):
        """Deterministic reserve derivation (spec 12.3): per promise,
        the unfulfilled remainder is redistributed over the charges
        whose actual application is below their original allocation,
        in charge-id order; unified occupation across promises caps
        the per-charge total at the effective unpaid amount. Returns
        {charge_id: reserved} and the per-promise reserve maps."""
        today = b6_jst_today()
        reserved = {}
        per_promise = {}
        for promise in b6_active_promises(db, case["id"]):
            if promise["promise_date"] is not None and \
                    promise["promise_date"] < today:
                per_promise[int(promise["id"])] = {}
                continue  # hold expired at end of promise_date (JST)
            current, original = b6_promise_allocations(db, promise["id"])
            charge_ids = sorted(original.keys())
            applied = {}
            for cid in charge_ids:
                charge = charges_by_id.get(cid)
                applied[cid] = b6_charge_settled(db, charge) \
                    if charge is not None else 0
            applied_total = sum(applied.values())
            residual_total = max(int(promise["promise_amount"])
                                 - applied_total, 0)
            remaining = residual_total
            mine = {}
            for cid in charge_ids:
                if original[cid] <= 0 or applied[cid] >= original[cid]:
                    mine[cid] = 0
                    continue
                charge = charges_by_id.get(cid)
                unpaid = b5_charge_unpaid(db, charge) \
                    if charge is not None else 0
                cap = max(unpaid - reserved.get(cid, 0), 0)
                value = min(original[cid] - applied[cid], unpaid,
                            remaining, cap)
                mine[cid] = value
                remaining -= value
            for cid, value in mine.items():
                if value:
                    reserved[cid] = reserved.get(cid, 0) + value
            per_promise[int(promise["id"])] = mine
        return reserved, per_promise

    def b6_case_breakdown(db, case, as_of=None):
        as_of = as_of or b6_jst_today()
        charges = b6_case_charges(db, case)
        charges_by_id = {int(c["id"]): c for c in charges}
        reserved, per_promise = b6_compute_reserves(db, case,
                                                    charges_by_id)
        hold_active = bool(case["contact_hold_until"]) and \
            case["contact_hold_until"] >= as_of
        fragments = []
        totals = {"mother_total": 0, "excluded_settled": 0,
                  "contact_hold": 0, "promise_reserved": 0,
                  "stage_target": 0}
        max_stage = 0
        for charge in charges:
            unpaid = b5_charge_unpaid(db, charge)
            if unpaid <= 0 and int(charge["amount"]) <= 0:
                continue
            settled = int(charge["amount"]) - unpaid
            stage = b6_stage_for(charge, as_of)
            if unpaid > 0:
                max_stage = max(max_stage, stage)
            hold_part = unpaid if hold_active else 0
            rest = unpaid - hold_part
            reserve_part = min(reserved.get(int(charge["id"]), 0), rest)
            stage_part = rest - reserve_part
            fragments.append({
                "charge_id": int(charge["id"]),
                "lease_id": int(charge["lease_id"]),
                "amount": int(charge["amount"]),
                "settled_fragment": settled,
                "unpaid": unpaid,
                "contact_hold_fragment": hold_part,
                "promise_reserved_fragment": reserve_part,
                "stage_target_fragment": stage_part,
                "stage_seq": stage if unpaid > 0 else 0,
                "due_date": str(charge["due_date"])[:10],
            })
            totals["mother_total"] += unpaid
            totals["excluded_settled"] += settled
            totals["contact_hold"] += hold_part
            totals["promise_reserved"] += reserve_part
            totals["stage_target"] += stage_part
        classified = (totals["contact_hold"]
                      + totals["promise_reserved"]
                      + totals["stage_target"])
        return {
            "case_id": int(case["id"]), "as_of": str(as_of),
            "fragments": fragments, "totals": totals,
            "representative_stage_seq": max_stage,
            "contact_hold_active": hold_active,
            "per_promise_reserves": {
                str(k): v for k, v in per_promise.items()},
            "reconciled": classified == totals["mother_total"],
        }

    def b6_case_view(db, case):
        breakdown = b6_case_breakdown(db, case)
        return {
            "id": int(case["id"]), "lease_id": case["lease_id"],
            "debtor_party_id": int(case["debtor_party_id"]),
            "creditor_party_id": int(case["creditor_party_id"]),
            "creditor_source": case["creditor_source"],
            "legal_recovery_qualification":
                case["legal_recovery_qualification"],
            "status": case["status"],
            "total_unpaid": breakdown["totals"]["mother_total"],
            "stage_seq": breakdown["representative_stage_seq"],
            "contact_hold": {
                "claim_ref": case["contact_hold_claim_ref"],
                "reason": case["contact_hold_reason"],
                "until": (str(case["contact_hold_until"])
                          if case["contact_hold_until"] else None),
                "active": breakdown["contact_hold_active"]},
            "breakdown": breakdown,
            "closure_history": case["closure_history"],
            "extraction_snapshot": case["extraction_snapshot"],
        }

    @router.post("/dunning/extract")
    def b6_extract_dunning(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("as_of", "lease_id"))
        as_of = b6_pdate(values.get("as_of"), "as_of") or b6_jst_today()

        def operation(db):
            charges = db.execute(
                """SELECT * FROM rent_charges WHERE tenant_id=?
                   AND status<>'CANCELLED' ORDER BY id""",
                (TENANT_ID,)).fetchall()
            groups = {}
            for charge in charges:
                if values.get("lease_id") is not None and \
                        int(charge["lease_id"]) != int(values["lease_id"]):
                    continue
                unpaid = b5_charge_unpaid(db, charge)
                if unpaid <= 0:
                    continue
                debtor = charge["debtor_party_id"]
                creditor = charge["creditor_party_id"]
                source = charge["creditor_source"]
                if debtor is None or creditor is None or source is None:
                    # F-B6-2: derive the parties from the real lease
                    # facts -- debtor from the primary lease party,
                    # creditor from the management contract owner --
                    # never debtor-as-creditor placeholder.
                    lease = get(db, "leases", int(charge["lease_id"]))
                    if debtor is None:
                        party = b4_primary_party_row(
                            db, int(lease["id"]), as_of)
                        debtor = int(party["party_id"]) if party else (
                            int(lease["tenant_party_id"])
                            if lease["tenant_party_id"] else None)
                    if creditor is None:
                        contract = b4_management_contract(
                            db, lease, as_of)
                        creditor = (int(contract["owner_party_id"])
                                    if contract is not None and
                                    contract["owner_party_id"]
                                    else None)
                        if creditor is not None:
                            source = "ORIGINAL_LANDLORD"
                if debtor is None or creditor is None or source is None:
                    record_reconciliation(
                        db, actor,
                        f"DUNNING_SNAPSHOT_MISSING:{charge['id']}",
                        f"charge:{charge['id']}",
                        "DUNNING_EXTRACTION",
                        "responsibility snapshot missing and the "
                        "parties could not be derived from the lease "
                        "facts; charge excluded from dunning "
                        "extraction")
                    continue
                key = (int(debtor), int(creditor), source, "STANDARD",
                       int(charge["lease_id"]))
                groups.setdefault(key, []).append(charge)
            results = []
            for (debtor, creditor, source, qual, lease_id), members \
                    in sorted(groups.items()):
                existing = db.execute(
                    """SELECT * FROM dunning_cases WHERE tenant_id=?
                       AND debtor_party_id=? AND creditor_party_id=?
                       AND creditor_source=?
                       AND legal_recovery_qualification=?
                       AND lease_id=? ORDER BY id""",
                    (TENANT_ID, debtor, creditor, source, qual,
                     lease_id)).fetchall()
                case = None
                for row in existing:
                    if row["status"] == "OPEN":
                        case = row
                        break
                if case is None and existing:
                    case = existing[-1]  # reopen the closed case (12.3)
                snapshot_charges = {int(c["id"]): c for c in members}
                if case is None:
                    case_id = insert(db, actor, "dunning_cases", dict(
                        lease_id=lease_id, debtor_party_id=debtor,
                        debtor_snapshot=b5_canon({"party_id": debtor}),
                        creditor_party_id=creditor,
                        creditor_source=source,
                        legal_recovery_qualification=qual,
                        status="OPEN", total_unpaid=0))
                    case = get(db, "dunning_cases", case_id, lock=True)
                breakdown = b6_case_breakdown(db, case, as_of)
                history = case["closure_history"]
                hist = json.loads(history) if isinstance(
                    history, str) and history else []
                updates = {"total_unpaid":
                           breakdown["totals"]["mother_total"],
                           "stage": (f"STAGE_{breakdown['representative_stage_seq']}"
                                     if breakdown["representative_stage_seq"]
                                     else None),
                           "extraction_snapshot": json.dumps({
                               "as_of": str(as_of),
                               "mother_charge_ids": sorted(
                                   snapshot_charges.keys()),
                               "totals": breakdown["totals"],
                               "fragment_count": len(
                                   breakdown["fragments"]),
                               "reconciled": breakdown["reconciled"],
                           }, ensure_ascii=False)}
                if case["status"] == "CLOSED" and \
                        breakdown["totals"]["mother_total"] > 0:
                    hist.append({"event": "REOPENED",
                                 "at": str(as_of),
                                 "reason": "UNPAID_REAPPEARED"})
                    updates["status"] = "OPEN"
                    updates["closed_at"] = None
                updates["closure_history"] = json.dumps(
                    hist, ensure_ascii=False)
                update(db, actor, "dunning_cases", case, updates)
                case = get(db, "dunning_cases", int(case["id"]))
                results.append(b6_case_view(db, case))
            # auto-close open cases whose balance reached zero
            for row in db.execute(
                    """SELECT * FROM dunning_cases WHERE tenant_id=?
                       AND status='OPEN'""", (TENANT_ID,)).fetchall():
                view = b6_case_breakdown(db, row, as_of)
                if view["totals"]["mother_total"] == 0:
                    hist = json.loads(row["closure_history"]) \
                        if isinstance(row["closure_history"], str) \
                        and row["closure_history"] else []
                    hist.append({"event": "CLOSED", "at": str(as_of),
                                 "reason": "FULLY_SETTLED"})
                    update(db, actor, "dunning_cases", row, dict(
                        status="CLOSED", total_unpaid=0,
                        closed_at=datetime.utcnow(),
                        closure_history=json.dumps(
                            hist, ensure_ascii=False)))
            audit105(db, actor, "g105.b6.dunning.extract",
                     "dunning_cases", None,
                     note=f"cases={len(results)} as_of={as_of}")
            return {"as_of": str(as_of), "cases": results}

        return write(operation)

    @router.get("/dunning-cases", dependencies=[Depends(b6_read)])
    def b6_list_dunning_cases(status: str = None):
        with connect() as db:
            sql = "SELECT * FROM dunning_cases WHERE tenant_id=?"
            params = [TENANT_ID]
            if status is not None:
                sql += " AND status=?"
                params.append(status)
            rows = db.execute(sql + " ORDER BY id", params).fetchall()
            return [b6_case_view(db, row) for row in rows]

    @router.get("/dunning-cases/{case_id}",
                dependencies=[Depends(b6_read)])
    def b6_get_dunning_case(case_id: int):
        with connect() as db:
            return b6_case_view(db, get(db, "dunning_cases", case_id))

    @router.post("/dunning-cases/{case_id}/contact-hold")
    def b6_set_contact_hold(case_id: int, payload: dict,
                            actor=Depends(manager)):
        values = body_of(payload, ("claim_ref", "reason", "until"),
                         required=("claim_ref", "reason", "until"))
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            case = get(db, "dunning_cases", case_id, lock=True)
            update(db, actor, "dunning_cases", case, dict(
                contact_hold_claim_ref=values["claim_ref"],
                contact_hold_reason=values["reason"],
                contact_hold_until=b6_pdate(values["until"], "until"),
                contact_hold_set_by=actor.user_id))
            seq = db.execute(
                """SELECT COALESCE(MAX(contact_seq),0)+1 AS s
                   FROM dunning_contacts WHERE tenant_id=? AND case_id=?""",
                (TENANT_ID, case_id)).fetchone()["s"]
            insert_append(db, actor, "dunning_contacts", dict(
                case_id=case_id, contact_seq=int(seq),
                contact_kind="CONTACT_HOLD",
                contacted_at=datetime.utcnow(),
                handler_user_id=actor.user_id,
                reason=values["reason"],
                note=f"claim:{values['claim_ref']}"))
            audit105(db, actor, "g105.b6.dunning.contact_hold",
                     "dunning_cases", case_id,
                     ref=values["claim_ref"])
            return {"id": case_id, "contact_hold_until":
                    str(b6_pdate(values["until"], "until"))}

        return write(operation)

    @router.post("/dunning-cases/{case_id}/contact-hold/release")
    def b6_release_contact_hold(case_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(payload, ("reason",), required=("reason",))
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            case = get(db, "dunning_cases", case_id, lock=True)
            update(db, actor, "dunning_cases", case, dict(
                contact_hold_claim_ref=None, contact_hold_reason=None,
                contact_hold_until=None, contact_hold_set_by=None))
            seq = db.execute(
                """SELECT COALESCE(MAX(contact_seq),0)+1 AS s
                   FROM dunning_contacts WHERE tenant_id=? AND case_id=?""",
                (TENANT_ID, case_id)).fetchone()["s"]
            insert_append(db, actor, "dunning_contacts", dict(
                case_id=case_id, contact_seq=int(seq),
                contact_kind="CONTACT_HOLD_RELEASE",
                contacted_at=datetime.utcnow(),
                handler_user_id=actor.user_id,
                reason=values["reason"]))
            audit105(db, actor, "g105.b6.dunning.contact_hold_release",
                     "dunning_cases", case_id)
            return {"id": case_id, "released": True}

        return write(operation)

    def b6_next_contact_seq(db, case_id):
        return int(db.execute(
            """SELECT COALESCE(MAX(contact_seq),0)+1 AS s
               FROM dunning_contacts WHERE tenant_id=? AND case_id=?""",
            (TENANT_ID, case_id)).fetchone()["s"])

    def b6_write_promise(db, actor, case, kind, values, supersedes=None):
        allocations = values.get("allocations")
        if not isinstance(allocations, list) or not allocations:
            invalid("allocations が必要です")
        total = 0
        for entry in allocations:
            if not isinstance(entry, dict) or not _is_int(
                    entry.get("charge_id")) or not _is_int(
                    entry.get("amount")) or int(entry["amount"]) < 0:
                invalid("allocations の形式が正しくありません")
            total += int(entry["amount"])
        if total != int(values["promise_amount"]):
            invalid("配分合計は約束金額と一致しなければなりません")
        contact_id = insert_append(db, actor, "dunning_contacts", dict(
            case_id=int(case["id"]),
            contact_seq=b6_next_contact_seq(db, int(case["id"])),
            contact_kind=kind,
            contacted_at=values.get("contacted_at")
            or datetime.utcnow(),
            handler_user_id=values.get("handler_user_id")
            or actor.user_id,
            promise_amount=int(values["promise_amount"]),
            promise_date=b6_pdate(values.get("promise_date"),
                                  "promise_date"),
            charge_ids=json.dumps([int(e["charge_id"])
                                   for e in allocations]),
            note=values.get("note"),
            reason=values.get("reason"),
            supersedes_contact_id=supersedes))
        for entry in allocations:
            insert_append(db, actor, "dunning_promise_allocations", dict(
                contact_id=contact_id,
                charge_id=int(entry["charge_id"]),
                allocation_seq=1,
                allocated_amount=int(entry["amount"]),
                evidence_ref=f"dunning_contact:{contact_id}",
                record_kind="ORIGINAL"))
        return contact_id

    @router.post("/dunning-cases/{case_id}/promises", status_code=201)
    def b6_create_promise(case_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, (
            "allocations", "promise_amount", "promise_date",
            "contacted_at", "handler_user_id", "note"),
            required=("allocations", "promise_amount", "promise_date"))

        def operation(db):
            case = get(db, "dunning_cases", case_id, lock=True)
            contact_id = b6_write_promise(db, actor, case, "PROMISE",
                                          values)
            audit105(db, actor, "g105.b6.dunning.promise",
                     "dunning_contacts", contact_id)
            return {"id": contact_id, "case_id": case_id}

        return write(operation)

    @router.post("/dunning-cases/{case_id}/promises/{contact_id}/correct")
    def b6_correct_promise(case_id: int, contact_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, (
            "allocations", "promise_amount", "promise_date",
            "contacted_at", "handler_user_id", "note", "reason"),
            required=("allocations", "promise_amount", "promise_date",
                      "reason"))
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            case = get(db, "dunning_cases", case_id, lock=True)
            get(db, "dunning_contacts", contact_id)
            new_id = b6_write_promise(db, actor, case,
                                      "PROMISE_CORRECTION", values,
                                      supersedes=contact_id)
            audit105(db, actor, "g105.b6.dunning.promise_correct",
                     "dunning_contacts", new_id,
                     ref=f"supersedes:{contact_id}")
            return {"id": new_id, "supersedes": contact_id}

        return write(operation)

    @router.post("/dunning-cases/{case_id}/promises/{contact_id}/withdraw")
    def b6_withdraw_promise(case_id: int, contact_id: int, payload: dict,
                            actor=Depends(manager)):
        values = body_of(payload, ("reason",), required=("reason",))
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            case = get(db, "dunning_cases", case_id, lock=True)
            target = get(db, "dunning_contacts", contact_id)
            new_id = insert_append(db, actor, "dunning_contacts", dict(
                case_id=case_id,
                contact_seq=b6_next_contact_seq(db, case_id),
                contact_kind="PROMISE_WITHDRAWAL",
                contacted_at=datetime.utcnow(),
                handler_user_id=actor.user_id,
                reason=values["reason"],
                supersedes_contact_id=contact_id))
            audit105(db, actor, "g105.b6.dunning.promise_withdraw",
                     "dunning_contacts", new_id,
                     ref=f"supersedes:{contact_id}")
            return {"id": new_id, "withdrawn": contact_id}

        return write(operation)

    @router.post("/dunning-cases/{case_id}/promises/{contact_id}/recompute")
    def b6_recompute_promise(case_id: int, contact_id: int,
                             payload: dict = None,
                             actor=Depends(manager)):
        """Persist the deterministic redistribution (12.3) as
        correction rows on the allocation chain; originals are never
        rewritten."""
        def operation(db):
            case = get(db, "dunning_cases", case_id, lock=True)
            charges = b6_case_charges(db, case)
            charges_by_id = {int(c["id"]): c for c in charges}
            _, per_promise = b6_compute_reserves(db, case, charges_by_id)
            mine = per_promise.get(int(contact_id), {})
            _, original = b6_promise_allocations(db, contact_id)
            written = []
            for cid in sorted(mine.keys()):
                naive = None
                charge = charges_by_id.get(cid)
                if charge is not None:
                    applied = b6_charge_settled(db, charge)
                    unpaid = b5_charge_unpaid(db, charge)
                    naive = min(max(original.get(cid, 0) - applied, 0),
                                unpaid)
                if naive is not None and mine[cid] != naive:
                    seq = int(db.execute(
                        """SELECT COALESCE(MAX(allocation_seq),0)+1 AS s
                           FROM dunning_promise_allocations
                           WHERE tenant_id=? AND contact_id=?
                             AND charge_id=?""",
                        (TENANT_ID, contact_id, cid)).fetchone()["s"])
                    insert_append(
                        db, actor, "dunning_promise_allocations", dict(
                            contact_id=contact_id, charge_id=cid,
                            allocation_seq=seq,
                            allocated_amount=int(mine[cid]),
                            evidence_ref=f"dunning_contact:{contact_id}",
                            record_kind="REDISTRIBUTION"))
                    written.append({"charge_id": cid,
                                    "reserve": int(mine[cid]),
                                    "allocation_seq": seq})
            audit105(db, actor, "g105.b6.dunning.promise_recompute",
                     "dunning_contacts", contact_id,
                     note=f"redistributed={len(written)}")
            return {"contact_id": contact_id, "reserves": mine,
                    "redistribution_rows": written}

        return write(operation)

    @router.get("/dunning-cases/{case_id}/promises",
                dependencies=[Depends(b6_read)])
    def b6_list_promises(case_id: int):
        with connect() as db:
            case = get(db, "dunning_cases", case_id)
            charges = b6_case_charges(db, case)
            charges_by_id = {int(c["id"]): c for c in charges}
            _, per_promise = b6_compute_reserves(db, case, charges_by_id)
            rows = db.execute(
                """SELECT * FROM dunning_contacts WHERE tenant_id=?
                   AND case_id=? ORDER BY contact_seq""",
                (TENANT_ID, case_id)).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["reserves"] = per_promise.get(int(row["id"]))
                out.append(item)
            return out

    # -- 13.1 periodic inspections --------------------------------------
    def b6_due_for(plan, seq):
        return b6_add_months(plan["anchor_date"],
                             int(plan["interval_months"]) * int(seq))

    def b6_plan_derived(db, plan):
        occs = db.execute(
            """SELECT * FROM inspection_occurrences WHERE tenant_id=?
               AND plan_id=? ORDER BY due_period_seq""",
            (TENANT_ID, plan["id"])).fetchall()
        completed = [o for o in occs if o["status"] == "COMPLETED"
                     and o["completed_date"] is not None]
        last_completed = max((o["completed_date"] for o in completed),
                             default=None)
        pending_dues = []
        for occ in occs:
            if occ["status"] == "PENDING":
                pending_dues.append(occ["due_date"])
        # periods not yet materialised still count for next_due: walk
        # forward from the highest materialised seq.
        max_seq = max((int(o["due_period_seq"]) for o in occs),
                      default=0)
        horizon = b6_jst_today() + timedelta(days=370)
        seq = max_seq + 1
        while True:
            due = b6_due_for(plan, seq)
            if due > horizon:
                break
            if not any(int(o["due_period_seq"]) == seq for o in occs):
                pending_dues.append(due)
            seq += 1
            if seq > max_seq + 64:
                break
        next_due = min(pending_dues) if pending_dues else None
        today = b6_jst_today()
        overdue = sorted({str(o["due_date"])[:10] for o in occs
                          if o["status"] == "PENDING"
                          and o["due_date"] < today})
        return {"last_completed_at": (str(last_completed)
                                      if last_completed else None),
                "next_due": str(next_due) if next_due else None,
                "overdue_due_dates": overdue,
                "occurrences": [dict(o) for o in occs]}

    @router.post("/inspection-plans", status_code=201)
    def b6_create_inspection_plan(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "plan_key", "target_type", "target_id", "inspection_kind",
            "interval_months", "anchor_date", "lead_days", "valid_from",
            "valid_to"),
            required=("plan_key", "target_type", "target_id",
                      "inspection_kind", "interval_months",
                      "anchor_date"))
        if values["target_type"] not in ("BUILDING", "UNIT"):
            invalid("target_type が正しくありません")
        if not _is_int(values["interval_months"]) or \
                int(values["interval_months"]) <= 0:
            invalid("interval_months が正しくありません")

        def operation(db):
            table = "buildings" if values["target_type"] == "BUILDING" \
                else "units"
            ref_or_reject(db, actor, table, int(values["target_id"]),
                          "target_id", "g105.b6.inspection_plan.create")
            row_id = insert(db, actor, "inspection_plans", dict(
                plan_key=values["plan_key"],
                target_type=values["target_type"],
                target_id=int(values["target_id"]),
                inspection_kind=values["inspection_kind"],
                interval_months=int(values["interval_months"]),
                anchor_date=b6_pdate(values["anchor_date"],
                                     "anchor_date"),
                lead_days=int(values.get("lead_days") or 30),
                valid_from=b6_pdate(values.get("valid_from"),
                                    "valid_from"),
                valid_to=b6_pdate(values.get("valid_to"), "valid_to"),
                status="ACTIVE"))
            audit105(db, actor, "g105.b6.inspection_plan.create",
                     "inspection_plans", row_id)
            return {"id": row_id}

        return write(operation)

    @router.post("/inspection-plans/{plan_id}/deactivate")
    def b6_deactivate_plan(plan_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, ("reason",), required=("reason",))
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            plan = get(db, "inspection_plans", plan_id, lock=True)
            update(db, actor, "inspection_plans", plan, dict(
                status="DEACTIVATED",
                deactivated_reason=values["reason"],
                deactivated_at=datetime.utcnow()))
            audit105(db, actor, "g105.b6.inspection_plan.deactivate",
                     "inspection_plans", plan_id)
            return {"id": plan_id, "status": "DEACTIVATED"}

        return write(operation)

    @router.get("/inspection-plans/{plan_id}",
                dependencies=[Depends(b6_read)])
    def b6_get_inspection_plan(plan_id: int):
        with connect() as db:
            plan = get(db, "inspection_plans", plan_id)
            view = dict(plan)
            view.update(b6_plan_derived(db, plan))
            return view

    @router.post("/inspection-plans/{plan_id}/occurrences",
                 status_code=201)
    def b6_materialize_occurrence(plan_id: int, payload: dict,
                                  actor=Depends(manager)):
        values = body_of(payload, ("due_period_seq",),
                         required=("due_period_seq",))

        def operation(db):
            plan = get(db, "inspection_plans", plan_id, lock=True)
            seq = int(values["due_period_seq"])
            existing = db.execute(
                """SELECT * FROM inspection_occurrences
                   WHERE tenant_id=? AND plan_id=? AND due_period_seq=?""",
                (TENANT_ID, plan_id, seq)).fetchone()
            if existing is not None:
                return {"id": int(existing["id"]), "idempotent": True}
            due = b6_due_for(plan, seq)
            row_id = insert(db, actor, "inspection_occurrences", dict(
                plan_id=plan_id, due_period_seq=seq, due_date=due,
                due_period=f"{due.year:04d}-{due.month:02d}",
                status="PENDING"))
            audit105(db, actor, "g105.b6.inspection_occurrence.create",
                     "inspection_occurrences", row_id)
            return {"id": row_id, "due_date": str(due)}

        return write(operation)

    @router.post("/inspection-occurrences/{occ_id}/complete")
    def b6_complete_occurrence(occ_id: int, payload: dict,
                               actor=Depends(manager)):
        values = body_of(payload, (
            "completed_date", "completed_by", "result", "evidence_ref"),
            required=("completed_date", "evidence_ref"))

        def operation(db):
            occ = get(db, "inspection_occurrences", occ_id, lock=True)
            if occ["status"] == "COMPLETED":
                conflict("この周期は既に完了しています")
            update(db, actor, "inspection_occurrences", occ, dict(
                status="COMPLETED",
                completed_date=b6_pdate(values["completed_date"],
                                        "completed_date"),
                completed_by=values.get("completed_by")
                or actor.user_id,
                result=values.get("result"),
                evidence_ref=values["evidence_ref"]))
            audit105(db, actor, "g105.b6.inspection_occurrence.complete",
                     "inspection_occurrences", occ_id)
            return {"id": occ_id, "status": "COMPLETED"}

        return write(operation)

    @router.post("/inspection-occurrences/{occ_id}/correct")
    def b6_correct_occurrence(occ_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, (
            "completed_date", "result", "evidence_ref", "reason"),
            required=("reason",))
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            occ = get(db, "inspection_occurrences", occ_id, lock=True)
            history = occ["correction_history"]
            hist = json.loads(history) if isinstance(history, str) \
                and history else []
            hist.append({
                "reason": values["reason"],
                "previous_completed_date": (str(occ["completed_date"])
                                            if occ["completed_date"]
                                            else None),
                "previous_status": occ["status"],
                "corrected_by": actor.user_id})
            new_date = b6_pdate(values.get("completed_date"),
                                "completed_date")
            updates = {"correction_history": json.dumps(
                hist, ensure_ascii=False)}
            if new_date is None:
                updates.update(status="PENDING", completed_date=None,
                               evidence_ref=None)
            else:
                updates.update(
                    status="COMPLETED", completed_date=new_date,
                    evidence_ref=values.get("evidence_ref")
                    or occ["evidence_ref"],
                    result=values.get("result") or occ["result"])
            update(db, actor, "inspection_occurrences", occ, updates)
            audit105(db, actor, "g105.b6.inspection_occurrence.correct",
                     "inspection_occurrences", occ_id)
            return {"id": occ_id, "corrections": len(hist)}

        return write(operation)

    @router.post("/inspection-plans/{plan_id}/reminders", status_code=201)
    def b6_send_reminder(plan_id: int, payload: dict,
                         actor=Depends(manager)):
        values = body_of(payload, (
            "due_period_seq", "recipient_user_id", "recipient_label",
            "assignment_generation", "reminder_kind"),
            required=("due_period_seq", "recipient_user_id"))

        def operation(db):
            plan = get(db, "inspection_plans", plan_id, lock=True)
            generation = int(values.get("assignment_generation") or 1)
            existing = db.execute(
                """SELECT * FROM inspection_reminder_deliveries
                   WHERE tenant_id=? AND plan_id=? AND due_period_seq=?
                     AND recipient_user_id=? AND assignment_generation=?
                     AND status='SENT'""",
                (TENANT_ID, plan_id, int(values["due_period_seq"]),
                 int(values["recipient_user_id"]),
                 generation)).fetchone()
            if existing is not None:
                return {"id": int(existing["id"]), "idempotent": True}
            occ = db.execute(
                """SELECT * FROM inspection_occurrences
                   WHERE tenant_id=? AND plan_id=? AND due_period_seq=?""",
                (TENANT_ID, plan_id,
                 int(values["due_period_seq"]))).fetchone()
            row_id = insert_append(
                db, actor, "inspection_reminder_deliveries", dict(
                    plan_id=plan_id,
                    occurrence_id=int(occ["id"]) if occ else None,
                    due_period_seq=int(values["due_period_seq"]),
                    recipient_user_id=int(values["recipient_user_id"]),
                    recipient_label=values.get("recipient_label"),
                    assignment_generation=generation,
                    status="SENT",
                    reminder_kind=values.get("reminder_kind") or "DUE"))
            audit105(db, actor, "g105.b6.inspection_reminder.send",
                     "inspection_reminder_deliveries", row_id)
            return {"id": row_id}

        return write(operation)

    @router.post("/inspection-reminders/{delivery_id}/reassign")
    def b6_reassign_reminder(delivery_id: int, payload: dict,
                             actor=Depends(manager)):
        values = body_of(payload, (
            "new_recipient_user_id", "new_recipient_label"),
            required=("new_recipient_user_id",))

        def operation(db):
            old = get(db, "inspection_reminder_deliveries", delivery_id,
                      lock=True)
            if old["status"] != "SENT":
                conflict("SENT の通知のみ担当交代できます")
            insert_append(db, actor, "inspection_reminder_deliveries",
                          dict(plan_id=int(old["plan_id"]),
                               occurrence_id=old["occurrence_id"],
                               due_period_seq=int(
                                   old["due_period_seq"]),
                               recipient_user_id=int(
                                   old["recipient_user_id"]),
                               recipient_label=old["recipient_label"],
                               assignment_generation=int(
                                   old["assignment_generation"]),
                               status="SUPERSEDED",
                               reminder_kind=old["reminder_kind"]))
            new_id = insert_append(
                db, actor, "inspection_reminder_deliveries", dict(
                    plan_id=int(old["plan_id"]),
                    occurrence_id=old["occurrence_id"],
                    due_period_seq=int(old["due_period_seq"]),
                    recipient_user_id=int(
                        values["new_recipient_user_id"]),
                    recipient_label=values.get("new_recipient_label"),
                    assignment_generation=int(
                        old["assignment_generation"]) + 1,
                    status="SENT",
                    reminder_kind=old["reminder_kind"]))
            audit105(db, actor, "g105.b6.inspection_reminder.reassign",
                     "inspection_reminder_deliveries", new_id,
                     ref=f"supersedes:{delivery_id}")
            return {"id": new_id, "superseded_delivery": delivery_id}

        return write(operation)

    # -- 13.2 fire insurance ---------------------------------------------
    def b6_policy_status(policy, as_of):
        if policy["cancelled_on"] is not None and \
                as_of >= policy["cancelled_on"]:
            return "CANCELLED"
        if as_of > policy["end_date"]:
            return "EXPIRED"
        reminder_from = b6_add_months(policy["end_date"], -2)
        if as_of >= reminder_from:
            return "EXPIRING_REMINDER"
        return "ACTIVE"

    @router.post("/insurance-policies", status_code=201)
    def b6_create_policy(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "policy_key", "target_kind", "building_id", "unit_id",
            "lease_id", "insurer", "policy_number", "insurance_kind",
            "policyholder_party_id", "insured_subject", "premium_amount",
            "premium_expense_ref", "start_date", "end_date",
            "evidence_ref"),
            required=("policy_key", "target_kind", "insurer",
                      "policy_number", "insurance_kind", "start_date",
                      "end_date", "evidence_ref"))
        targets = [k for k in ("building_id", "unit_id", "lease_id")
                   if values.get(k) is not None]
        if len(targets) != 1:
            invalid("対象参照は building／unit／lease のいずれか"
                    "1つだけです")
        kind_map = {"building_id": "BUILDING", "unit_id": "UNIT",
                    "lease_id": "LEASE"}
        if kind_map[targets[0]] != values["target_kind"]:
            invalid("target_kind と対象参照が一致しません")

        def operation(db):
            duplicate = db.execute(
                """SELECT id FROM insurance_policies WHERE tenant_id=?
                   AND insurer=? AND policy_number=?""",
                (TENANT_ID, values["insurer"],
                 values["policy_number"])).fetchone()
            if duplicate is not None:
                conflict("同一保険者・証券番号の保険は既に登記されて"
                         "います")
            table = {"building_id": "buildings", "unit_id": "units",
                     "lease_id": "leases"}[targets[0]]
            ref_or_reject(db, actor, table, int(values[targets[0]]),
                          targets[0], "g105.b6.insurance.create")
            row_id = insert(db, actor, "insurance_policies", dict(
                policy_key=values["policy_key"],
                target_kind=values["target_kind"],
                building_id=values.get("building_id"),
                unit_id=values.get("unit_id"),
                lease_id=values.get("lease_id"),
                insurer=values["insurer"],
                policy_number=values["policy_number"],
                insurance_kind=values["insurance_kind"],
                policyholder_party_id=values.get(
                    "policyholder_party_id"),
                insured_subject=values.get("insured_subject"),
                premium_amount=values.get("premium_amount"),
                premium_expense_ref=values.get("premium_expense_ref"),
                start_date=b6_pdate(values["start_date"], "start_date"),
                end_date=b6_pdate(values["end_date"], "end_date"),
                evidence_ref=values["evidence_ref"]))
            audit105(db, actor, "g105.b6.insurance.create",
                     "insurance_policies", row_id)
            return {"id": row_id}

        return write(operation)

    @router.get("/insurance-policies/{policy_id}",
                dependencies=[Depends(b6_read)])
    def b6_get_policy(policy_id: int, on: str = None):
        with connect() as db:
            policy = get(db, "insurance_policies", policy_id)
            view = dict(policy)
            as_of = b6_pdate(on, "on") or b6_jst_today()
            view["derived_status"] = b6_policy_status(policy, as_of)
            view["premium_is_reference_only"] = True
            return view

    @router.post("/insurance-policies/{policy_id}/cancel")
    def b6_cancel_policy(policy_id: int, payload: dict,
                         actor=Depends(manager)):
        values = body_of(payload, ("cancelled_on", "lapse_reason"),
                         required=("cancelled_on", "lapse_reason"))
        _check_str(values["lapse_reason"], "lapse_reason", 255)

        def operation(db):
            policy = get(db, "insurance_policies", policy_id, lock=True)
            update(db, actor, "insurance_policies", policy, dict(
                cancelled_on=b6_pdate(values["cancelled_on"],
                                      "cancelled_on"),
                lapse_reason=values["lapse_reason"]))
            audit105(db, actor, "g105.b6.insurance.cancel",
                     "insurance_policies", policy_id)
            return {"id": policy_id, "status": "CANCELLED"}

        return write(operation)

    @router.get("/insurance-coverage", dependencies=[Depends(b6_read)])
    def b6_insurance_coverage(target_kind: str, target_id: int,
                              start: str, end: str):
        start_d = b6_pdate(start, "start")
        end_d = b6_pdate(end, "end")
        column = {"BUILDING": "building_id", "UNIT": "unit_id",
                  "LEASE": "lease_id"}.get(target_kind)
        if column is None:
            invalid("target_kind が正しくありません")
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM insurance_policies WHERE tenant_id=?
                    AND {column}=? ORDER BY start_date""",
                (TENANT_ID, target_id)).fetchall()
            intervals = []
            for row in rows:
                stop = row["end_date"]
                if row["cancelled_on"] is not None and \
                        row["cancelled_on"] < stop:
                    stop = row["cancelled_on"] - timedelta(days=1)
                intervals.append((row["start_date"], stop,
                                  int(row["id"])))
            overlaps = []
            for i in range(len(intervals)):
                for j in range(i + 1, len(intervals)):
                    lo = max(intervals[i][0], intervals[j][0])
                    hi = min(intervals[i][1], intervals[j][1])
                    if lo <= hi:
                        overlaps.append({
                            "policy_ids": [intervals[i][2],
                                           intervals[j][2]],
                            "from": str(lo), "to": str(hi)})
            gaps = []
            cursor = start_d
            for lo, hi, _pid in sorted(intervals):
                if hi < cursor:
                    continue
                if lo > cursor:
                    gaps.append({"from": str(cursor),
                                 "to": str(min(lo - timedelta(days=1),
                                                end_d))})
                cursor = max(cursor, hi + timedelta(days=1))
                if cursor > end_d:
                    break
            if cursor <= end_d:
                gaps.append({"from": str(cursor), "to": str(end_d)})
            return {"target_kind": target_kind, "target_id": target_id,
                    "gaps": gaps, "overlaps": overlaps,
                    "policy_count": len(rows)}

    # -- 13.3 vacancy listings -------------------------------------------
    def b6_unit_intervals(db, unit_id, window_start, window_end):
        """Occupied / unavailable intervals for a unit: lease contract
        occupancy, future SIGNED leases, physical occupancy (legal end
        passed but no move-out fact) and registered unavailable
        periods (works etc.)."""
        intervals = []
        leases = db.execute(
            """SELECT * FROM leases WHERE tenant_id=? AND unit_id=?
               ORDER BY id""", (TENANT_ID, unit_id)).fetchall()
        for lease in leases:
            start = lease["start_date"]
            sched_end = lease["scheduled_end_date"]
            move_out = lease["actual_move_out_date"]
            if lease["status"] in ("SIGNED", "OCCUPIED",
                                   "TERMINATION_PENDING"):
                stop = sched_end or window_end
                intervals.append({
                    "kind": "CONTRACT", "lease_id": int(lease["id"]),
                    "from": start, "to": stop})
                if move_out is None and sched_end is not None and \
                        sched_end < window_start:
                    intervals.append({
                        "kind": "PHYSICAL", "lease_id": int(lease["id"]),
                        "from": start, "to": window_end})
            elif move_out is not None:
                intervals.append({
                    "kind": "PHYSICAL", "lease_id": int(lease["id"]),
                    "from": start, "to": move_out})
        listing = db.execute(
            """SELECT * FROM vacancy_listings WHERE tenant_id=?
               AND unit_id=?""", (TENANT_ID, unit_id)).fetchone()
        if listing is not None and listing["snapshot"]:
            snap = listing["snapshot"]
            snap = json.loads(snap) if isinstance(snap, str) else snap
            for period in (snap or {}).get("unavailable_periods", []):
                intervals.append({
                    "kind": "UNAVAILABLE",
                    "from": b6_pdate(period["from"], "from"),
                    "to": b6_pdate(period["to"], "to"),
                    "reason": period.get("reason")})
        return intervals

    def b6_free_intervals(db, unit_id, window_start, window_end):
        busy = []
        for iv in b6_unit_intervals(db, unit_id, window_start,
                                    window_end):
            lo = max(iv["from"], window_start)
            hi = min(iv["to"], window_end)
            if lo <= hi:
                busy.append((lo, hi))
        busy.sort()
        free = []
        cursor = window_start
        for lo, hi in busy:
            if lo > cursor:
                free.append((cursor, lo - timedelta(days=1)))
            cursor = max(cursor, hi + timedelta(days=1))
        if cursor <= window_end:
            free.append((cursor, window_end))
        return free

    def b6_vacancy_view(db, listing, on_date):
        unit_id = int(listing["unit_id"])
        intervals = b6_unit_intervals(db, unit_id, on_date,
                                      on_date + timedelta(days=365))
        contract_occ = any(
            iv["kind"] == "CONTRACT" and iv["from"] <= on_date <= iv["to"]
            for iv in intervals)
        physical_occ = any(
            iv["kind"] == "PHYSICAL" and iv["from"] <= on_date <= iv["to"]
            for iv in intervals)
        future_signed = [iv for iv in intervals
                         if iv["kind"] == "CONTRACT"
                         and iv["from"] > on_date]
        free = b6_free_intervals(db, unit_id, on_date,
                                 on_date + timedelta(days=365))
        status = listing["listing_status"]
        if status == "RESERVED" and listing["reserved_until"] and \
                listing["reserved_until"] < datetime.utcnow():
            status = "LISTED"  # expired reservation auto-releases
        recruitable = bool(free) and not contract_occ \
            and not physical_occ
        return {
            "id": int(listing["id"]), "unit_id": unit_id,
            "listing_status": status,
            "derived": {
                "on": str(on_date),
                "contract_occupied": contract_occ,
                "physical_occupied": physical_occ,
                "future_signed_leases": [
                    {"lease_id": iv["lease_id"], "from": str(iv["from"]),
                     "to": str(iv["to"])} for iv in future_signed],
                "recruitable": recruitable,
                "free_intervals": [
                    {"from": str(a), "to": str(b)} for a, b in free],
                "move_in_date": (str(free[0][0]) if free else None)},
            "asking_rent": listing["asking_rent"],
            "snapshot_seq": listing["snapshot_seq"],
            "snapshot_hash": listing["snapshot_hash"],
            "drawing_file_id": listing["drawing_file_id"]}

    @router.post("/vacancy-listings", status_code=201)
    def b6_create_listing(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("unit_id", "asking_rent"),
                         required=("unit_id",))

        def operation(db):
            ref_or_reject(db, actor, "units", int(values["unit_id"]),
                          "unit_id", "g105.b6.vacancy.create")
            row_id = insert(db, actor, "vacancy_listings", dict(
                unit_id=int(values["unit_id"]),
                asking_rent=values.get("asking_rent"),
                listing_status="NOT_LISTED",
                snapshot=json.dumps({"unavailable_periods": []})))
            audit105(db, actor, "g105.b6.vacancy.create",
                     "vacancy_listings", row_id)
            return {"id": row_id}

        return write(operation)

    @router.get("/vacancy-listings/{listing_id}",
                dependencies=[Depends(b6_read)])
    def b6_get_listing(listing_id: int, on: str = None):
        with connect() as db:
            listing = get(db, "vacancy_listings", listing_id)
            on_date = b6_pdate(on, "on") or b6_jst_today()
            return b6_vacancy_view(db, listing, on_date)

    @router.post("/vacancy-listings/{listing_id}/unavailable-periods")
    def b6_add_unavailable(listing_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, ("from", "to", "reason"),
                         required=("from", "to", "reason"))

        def operation(db):
            listing = get(db, "vacancy_listings", listing_id, lock=True)
            snap = listing["snapshot"]
            snap = json.loads(snap) if isinstance(snap, str) and snap \
                else {}
            periods = snap.get("unavailable_periods", [])
            periods.append({"from": values["from"], "to": values["to"],
                            "reason": values["reason"]})
            snap["unavailable_periods"] = periods
            update(db, actor, "vacancy_listings", listing, dict(
                snapshot=json.dumps(snap, ensure_ascii=False)))
            audit105(db, actor, "g105.b6.vacancy.unavailable",
                     "vacancy_listings", listing_id)
            return {"id": listing_id, "periods": len(periods)}

        return write(operation)

    @router.post("/vacancy-listings/{listing_id}/publish")
    def b6_publish_listing(listing_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, ("available_from", "confirm_dialog"),
                         required=("available_from",))

        def operation(db):
            listing = get(db, "vacancy_listings", listing_id, lock=True)
            on_date = b6_jst_today()
            free = b6_free_intervals(db, int(listing["unit_id"]),
                                     on_date,
                                     on_date + timedelta(days=365))
            target = b6_pdate(values["available_from"],
                              "available_from")
            starts = {a for a, _b in free}
            if target not in starts:
                blockers = b6_unit_intervals(
                    db, int(listing["unit_id"]), target, target)
                reasons = [f"{iv['kind']}:lease={iv.get('lease_id')}"
                           f" {iv['from']}..{iv['to']}"
                           for iv in blockers
                           if iv["from"] <= target <= iv["to"]]
                invalid("入居可能日は募集可能区間の開始日としてのみ"
                        "提示できます。指定日を含む占有・不可期間: "
                        + ("; ".join(reasons) or "区間開始日ではありません"))
            update(db, actor, "vacancy_listings", listing, dict(
                listing_status="LISTED", available_from=target))
            audit105(db, actor, "g105.b6.vacancy.publish",
                     "vacancy_listings", listing_id)
            return {"id": listing_id, "status": "LISTED",
                    "available_from": str(target)}

        return write(operation)

    @router.post("/vacancy-listings/{listing_id}/reserve")
    def b6_reserve_listing(listing_id: int, payload: dict,
                           actor=Depends(manager)):
        values = body_of(payload, ("reserved_until", "reason"),
                         required=("reserved_until", "reason"))

        def operation(db):
            listing = get(db, "vacancy_listings", listing_id, lock=True)
            until = values["reserved_until"]
            until_dt = until if isinstance(until, datetime) else \
                datetime.fromisoformat(str(until))
            update(db, actor, "vacancy_listings", listing, dict(
                listing_status="RESERVED", reserved_until=until_dt,
                reserved_by=actor.user_id,
                reserve_reason=values["reason"]))
            audit105(db, actor, "g105.b6.vacancy.reserve",
                     "vacancy_listings", listing_id)
            return {"id": listing_id, "status": "RESERVED"}

        return write(operation)

    @router.post("/vacancy-listings/{listing_id}/snapshots",
                 status_code=201)
    def b6_listing_snapshot(listing_id: int, payload: dict,
                            actor=Depends(manager)):
        values = body_of(payload, (
            "asking_rent", "drawing_file_id", "conditions",
            "person_info"), required=("asking_rent", "drawing_file_id"))
        if values.get("person_info"):
            invalid("募集スナップショットに個人情報等の機微情報は"
                    "含めません（物件情報のみ）")

        def operation(db):
            listing = get(db, "vacancy_listings", listing_id, lock=True)
            snap = listing["snapshot"]
            snap = json.loads(snap) if isinstance(snap, str) and snap \
                else {}
            history = snap.get("snapshots", [])
            seq = int(listing["snapshot_seq"]) + 1
            entry = {
                "snapshot_seq": seq,
                "asking_rent": int(values["asking_rent"]),
                "conditions": values.get("conditions"),
                "drawing_file_id": int(values["drawing_file_id"]),
                "generated_at": datetime.utcnow().isoformat(),
                "unit_id": int(listing["unit_id"])}
            entry_hash = b5_hash(b5_canon(entry))
            entry["snapshot_hash"] = entry_hash
            history.append(entry)
            snap["snapshots"] = history
            update(db, actor, "vacancy_listings", listing, dict(
                snapshot=json.dumps(snap, ensure_ascii=False),
                snapshot_seq=seq, snapshot_hash=entry_hash,
                drawing_file_id=int(values["drawing_file_id"]),
                asking_rent=int(values["asking_rent"])))
            audit105(db, actor, "g105.b6.vacancy.snapshot",
                     "vacancy_listings", listing_id,
                     ref=f"seq:{seq}")
            return {"id": listing_id, "snapshot_seq": seq,
                    "snapshot_hash": entry_hash}

        return write(operation)

    # -- 13.4 work orders + PATCH-02-09 mirror ----------------------------
    def b6_effective_acceptance(db, record_id):
        rows = db.execute(
            """SELECT * FROM work_order_acceptances WHERE tenant_id=?
               AND record_id=? ORDER BY acceptance_seq""",
            (TENANT_ID, record_id)).fetchall()
        cancelled = {int(r["cancels_acceptance_seq"]) for r in rows
                     if r["record_kind"] == "CORRECTION"
                     and r["cancels_acceptance_seq"] is not None}
        total = 0
        passed_ranges = []
        evidence_missing = False
        for row in rows:
            if row["record_kind"] != "NORMAL":
                continue
            if row["result"] == "PASSED" and \
                    int(row["acceptance_seq"]) not in cancelled:
                total += int(row["amount"])
                passed_ranges.append((int(row["scope_start_bp"]),
                                      int(row["scope_end_bp"])))
                if not row["evidence_ref"]:
                    evidence_missing = True
        return total, passed_ranges, evidence_missing, rows

    def b6_qualification(db, record):
        effective, _ranges, evidence_missing, _rows = \
            b6_effective_acceptance(db, int(record["id"]))
        paid = int(record["paid_amount"])
        approved = int(record["approved_unpaid_amount"])
        inflight = int(record["inflight_amount"])
        remaining = max(effective - paid - approved - inflight, 0)
        qualified = not evidence_missing \
            and not record["payment_hold_reason"]
        return {
            "record_id": int(record["id"]),
            "effective_acceptance_total": effective,
            "paid_amount": paid,
            "approved_unpaid_amount": approved,
            "inflight_amount": inflight,
            "remaining_qualification": remaining,
            "qualification": "QUALIFIED" if qualified
            else "NOT_QUALIFIED",
            "evidence_missing": evidence_missing,
            "payment_hold_reason": record["payment_hold_reason"]}

    @router.post("/work-order-records", status_code=201)
    def b6_create_work_order(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "expense_item_id", "order_seq", "expense_category_code",
            "contractor_party_id", "order_amount", "estimate_ref",
            "ordered_date", "period_from", "period_to",
            "idempotency_key"),
            required=("expense_item_id", "order_seq",
                      "expense_category_code", "order_amount",
                      "idempotency_key"))
        code = values["expense_category_code"]
        if code not in WORK_ORDER_CATEGORY_CODES:
            invalid(f"費目コード {code} は PATCH-02-09 互換書込経路の"
                    "対象外のため発注記録を作成できません（対象: "
                    "REPAIR／RESTORATION／EQUIPMENT_REPLACEMENT／"
                    "OTHER_WORK）")

        def operation(db):
            existing = db.execute(
                """SELECT * FROM work_order_records WHERE tenant_id=?
                   AND idempotency_key=?""",
                (TENANT_ID, values["idempotency_key"])).fetchone()
            if existing is not None:
                return {"id": int(existing["id"]),
                        "mirror_work_order_id":
                            existing["mirror_work_order_id"],
                        "idempotent": True}
            item = ref_or_reject(db, actor, "expense_items",
                                 int(values["expense_item_id"]),
                                 "expense_item_id",
                                 "g105.b6.work_order.create")
            unit = None
            if item["unit_id"] is not None:
                unit = get(db, "units", int(item["unit_id"]))
            building_id = int(unit["building_id"]) if unit else None
            if building_id is None:
                invalid("expense_item に紐付く building が必要です")
            record_id = insert(db, actor, "work_order_records", dict(
                expense_item_id=int(values["expense_item_id"]),
                order_seq=int(values["order_seq"]),
                expense_category_code=code,
                contractor_party_id=values.get("contractor_party_id"),
                order_amount=int(values["order_amount"]),
                estimate_ref=values.get("estimate_ref"),
                ordered_date=b6_pdate(values.get("ordered_date"),
                                      "ordered_date"),
                period_from=b6_pdate(values.get("period_from"),
                                     "period_from"),
                period_to=b6_pdate(values.get("period_to"),
                                   "period_to"),
                status="ORDERED",
                idempotency_key=values["idempotency_key"]))
            mirror_id = insert(db, actor, "work_orders", dict(
                work_order_code=(f"WO-MIR-{values['expense_item_id']}"
                                 f"-{values['order_seq']}"),
                building_id=building_id,
                unit_id=item["unit_id"],
                management_contract_id=item["management_contract_id"],
                received_date=b6_pdate(values.get("ordered_date"),
                                       "ordered_date")
                or b6_jst_today(),
                category=code, urgency="NORMAL",
                description=(f"G1-05 work order mirror: expense_item="
                             f"{values['expense_item_id']} order_seq="
                             f"{values['order_seq']}"),
                contractor_party_id=values.get("contractor_party_id"),
                estimated_amount=int(values["order_amount"]),
                assigned_user_id=actor.user_id, status="ORDERED"))
            record = get(db, "work_order_records", record_id, lock=True)
            update(db, actor, "work_order_records", record, dict(
                mirror_work_order_id=mirror_id))
            audit105(db, actor, "g105.b6.work_order.create",
                     "work_order_records", record_id,
                     ref=f"mirror:{mirror_id}")
            return {"id": record_id, "mirror_work_order_id": mirror_id}

        return write(operation)

    @router.get("/work-order-records/{record_id}",
                dependencies=[Depends(b6_read)])
    def b6_get_work_order(record_id: int):
        with connect() as db:
            record = get(db, "work_order_records", record_id)
            view = dict(record)
            view["qualification"] = b6_qualification(db, record)
            changes = db.execute(
                """SELECT * FROM work_order_changes WHERE tenant_id=?
                   AND record_id=? ORDER BY change_seq""",
                (TENANT_ID, record_id)).fetchall()
            view["difference_items"] = [
                {"change_id": int(c["id"]),
                 "fund_state_check": c["fund_state_check"]}
                for c in changes
                if c["fund_state_check"] and
                "difference" in str(c["fund_state_check"])]
            return view

    @router.post("/work-order-records/{record_id}/acceptances",
                 status_code=201)
    def b6_add_acceptance(record_id: int, payload: dict,
                          actor=Depends(manager)):
        values = body_of(payload, (
            "scope_start_bp", "scope_end_bp", "result", "amount",
            "evidence_ref", "record_kind", "cancels_acceptance_seq"),
            required=("scope_start_bp", "scope_end_bp", "result",
                      "amount"))
        if values["result"] not in ("PASSED", "FAILED"):
            invalid("result が正しくありません")
        kind = values.get("record_kind") or "NORMAL"
        if kind not in ("NORMAL", "CORRECTION"):
            invalid("record_kind が正しくありません")

        def operation(db):
            record = get(db, "work_order_records", record_id, lock=True)
            if record["status"] == "CANCELLED":
                conflict("取消済みの発注記録に検収は記録できません")
            effective, passed_ranges, _em, _rows = \
                b6_effective_acceptance(db, record_id)
            start, end = int(values["scope_start_bp"]), \
                int(values["scope_end_bp"])
            if kind == "NORMAL" and values["result"] == "PASSED":
                for lo, hi in passed_ranges:
                    if start < hi and lo < end:
                        invalid("再検収は不合格範囲にのみ算入できます"
                                "（合格済範囲との重複は校験で拒否）")
                if effective + int(values["amount"]) > \
                        int(record["order_amount"]):
                    invalid("有効検収累計は発注額を超えられません")
            seq = int(db.execute(
                """SELECT COALESCE(MAX(acceptance_seq),0)+1 AS s
                   FROM work_order_acceptances WHERE tenant_id=?
                     AND record_id=?""",
                (TENANT_ID, record_id)).fetchone()["s"])
            row_id = insert_append(db, actor, "work_order_acceptances",
                                   dict(
                                       record_id=record_id,
                                       acceptance_seq=seq,
                                       scope_start_bp=start,
                                       scope_end_bp=end,
                                       result=values["result"],
                                       amount=int(values["amount"]),
                                       evidence_ref=values.get(
                                           "evidence_ref"),
                                       accepted_by=actor.user_id,
                                       accepted_at=datetime.utcnow(),
                                       record_kind=kind,
                                       cancels_acceptance_seq=values.get(
                                           "cancels_acceptance_seq")))
            new_effective, _r, _e, _x = b6_effective_acceptance(
                db, record_id)
            status = record["status"]
            if kind == "CORRECTION" and \
                    new_effective < int(record["paid_amount"]):
                difference = int(record["paid_amount"]) - new_effective
                cseq = int(db.execute(
                    """SELECT COALESCE(MAX(change_seq),0)+1 AS s
                       FROM work_order_changes WHERE tenant_id=?
                         AND record_id=?""",
                    (TENANT_ID, record_id)).fetchone()["s"])
                insert_append(db, actor, "work_order_changes", dict(
                    record_id=record_id, change_seq=cseq,
                    change_kind="AMEND",
                    reason="支払後検収更正による差額処理項目",
                    fund_state_check=json.dumps({
                        "difference_item": difference,
                        "status": "PENDING_DECISION"})))
                update(db, actor, "work_order_records", record, dict(
                    payment_hold_reason=(
                        f"DIFFERENCE_PENDING:{difference}")))
                record = get(db, "work_order_records", record_id)
            elif values["result"] == "FAILED" and kind == "NORMAL":
                status = "ACCEPTANCE_FAILED"
            elif values["result"] == "PASSED":
                status = "COMPLETED" if new_effective >= int(
                    record["order_amount"]) else "PARTIALLY_COMPLETED"
            if status != record["status"]:
                update(db, actor, "work_order_records", record,
                       dict(status=status))
            audit105(db, actor, "g105.b6.work_order.acceptance",
                     "work_order_acceptances", row_id,
                     ref=f"seq:{seq} result:{values['result']}")
            return {"id": row_id, "acceptance_seq": seq,
                    "effective_acceptance_total": new_effective}

        return write(operation)

    @router.post("/work-order-records/{record_id}/rework")
    def b6_mark_rework(record_id: int, payload: dict = None,
                       actor=Depends(manager)):
        def operation(db):
            record = get(db, "work_order_records", record_id, lock=True)
            if record["status"] != "ACCEPTANCE_FAILED":
                conflict("ACCEPTANCE_FAILED の記録のみ返工できます")
            update(db, actor, "work_order_records", record,
                   dict(status="REWORK"))
            audit105(db, actor, "g105.b6.work_order.rework",
                     "work_order_records", record_id)
            return {"id": record_id, "status": "REWORK"}

        return write(operation)

    @router.get("/work-order-records/{record_id}/payment-qualification",
                dependencies=[Depends(b6_read)])
    def b6_get_qualification(record_id: int):
        with connect() as db:
            record = get(db, "work_order_records", record_id)
            return b6_qualification(db, record)

    @router.post("/work-order-records/{record_id}/payments")
    def b6_work_order_payment(record_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, ("amount", "action"),
                         required=("amount", "action"))
        action = values["action"]
        if action not in ("APPROVE", "INSTRUCT", "EXECUTE", "FAIL",
                          "UNKNOWN"):
            invalid("action が正しくありません")
        amount = int(values["amount"])

        def operation(db):
            record = get(db, "work_order_records", record_id, lock=True)
            # consumption gate (15.6-3d): lock the CONTRACT guard row
            # of the item's management contract and re-validate the
            # block state at the commit point.
            item = get(db, "expense_items",
                       int(record["expense_item_id"]))
            if item["management_contract_id"] is not None:
                lock_block_guard(db, actor, "CONTRACT",
                                 int(item["management_contract_id"]))
                assert_not_blocked(db, actor, "CONTRACT",
                                   int(item["management_contract_id"]))
            qual = b6_qualification(db, record)
            paid = int(record["paid_amount"])
            approved = int(record["approved_unpaid_amount"])
            inflight = int(record["inflight_amount"])
            updates = {}
            if action == "APPROVE":
                if qual["qualification"] != "QUALIFIED":
                    invalid("支払資格が NOT_QUALIFIED のため承認"
                            "できません")
                if amount > qual["remaining_qualification"]:
                    invalid("承認額が残り支払資格を超えています")
                updates["approved_unpaid_amount"] = approved + amount
            elif action == "INSTRUCT":
                if amount > approved:
                    invalid("承認済未実行額を超えています")
                updates["approved_unpaid_amount"] = approved - amount
                updates["inflight_amount"] = inflight + amount
            elif action == "EXECUTE":
                if amount > inflight:
                    invalid("試行中占用額を超えています")
                if paid + amount > qual["effective_acceptance_total"]:
                    invalid("支払済累計は有効検収累計を超えられません")
                updates["inflight_amount"] = inflight - amount
                updates["paid_amount"] = paid + amount
            elif action == "FAIL":
                if amount > inflight:
                    invalid("試行中占用額を超えています")
                updates["inflight_amount"] = inflight - amount
            # UNKNOWN: occupation stays in the in-flight bucket.
            if updates:
                update(db, actor, "work_order_records", record, updates)
            audit105(db, actor, "g105.b6.work_order.payment",
                     "work_order_records", record_id,
                     ref=f"{action}:{amount}")
            record = get(db, "work_order_records", record_id)
            return b6_qualification(db, record)

        return write(operation)

    @router.post("/work-order-records/{record_id}/changes",
                 status_code=201)
    def b6_add_change(record_id: int, payload: dict,
                      actor=Depends(manager)):
        values = body_of(payload, (
            "change_kind", "after_ref", "reason", "evidence_ref",
            "fund_state_check"),
            required=("change_kind", "reason"))
        if values["change_kind"] not in ("AMEND", "CANCEL"):
            invalid("change_kind が正しくありません")
        _check_str(values["reason"], "reason", 255)

        def operation(db):
            record = get(db, "work_order_records", record_id, lock=True)
            before = {"order_amount": int(record["order_amount"]),
                      "status": record["status"],
                      "contractor_party_id":
                          record["contractor_party_id"],
                      "period_to": (str(record["period_to"])
                                    if record["period_to"] else None)}
            fund_check = values.get("fund_state_check") or {}
            if values["change_kind"] == "CANCEL":
                if not fund_check.get("obligation_status"):
                    invalid("取消には関連資金義務の状態確認記録が"
                            "必須です")
                if int(record["inflight_amount"]) > 0:
                    conflict("支払試行が INSTRUCTED／UNKNOWN の間は"
                             "取消できず、保留（reservations）も"
                             "解放しません（LC-63）")
            seq = int(db.execute(
                """SELECT COALESCE(MAX(change_seq),0)+1 AS s
                   FROM work_order_changes WHERE tenant_id=?
                     AND record_id=?""",
                (TENANT_ID, record_id)).fetchone()["s"])
            row_id = insert_append(db, actor, "work_order_changes", dict(
                record_id=record_id, change_seq=seq,
                change_kind=values["change_kind"],
                before_ref=json.dumps(before, ensure_ascii=False),
                after_ref=json.dumps(values.get("after_ref") or {},
                                     ensure_ascii=False),
                confirmed_by=actor.user_id,
                reason=values["reason"],
                evidence_ref=values.get("evidence_ref"),
                fund_state_check=json.dumps(
                    fund_check, ensure_ascii=False) if fund_check
                else None))
            updates = {}
            if values["change_kind"] == "AMEND" and \
                    values.get("after_ref"):
                after = values["after_ref"]
                if "order_amount" in after:
                    effective, _r, _e, _x = b6_effective_acceptance(
                        db, record_id)
                    if int(after["order_amount"]) < effective:
                        invalid("発注額は有効検収累計を下回れません")
                    updates["order_amount"] = int(after["order_amount"])
                if "contractor_party_id" in after:
                    updates["contractor_party_id"] = after[
                        "contractor_party_id"]
                if "period_to" in after:
                    updates["period_to"] = b6_pdate(after["period_to"],
                                                    "period_to")
            if values["change_kind"] == "CANCEL":
                updates["status"] = "CANCELLED"
                # release only the unoccupied approved remainder
                updates["approved_unpaid_amount"] = 0
            if updates:
                update(db, actor, "work_order_records", record, updates)
            audit105(db, actor, "g105.b6.work_order.change",
                     "work_order_changes", row_id,
                     ref=f"seq:{seq} kind:{values['change_kind']}")
            return {"id": row_id, "change_seq": seq}

        return write(operation)

    @router.post("/work-order-records/{record_id}/difference-items/resolve")
    def b6_resolve_difference(record_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, ("resolution",),
                         required=("resolution",))
        _check_str(values["resolution"], "resolution", 255)

        def operation(db):
            record = get(db, "work_order_records", record_id, lock=True)
            if not record["payment_hold_reason"]:
                conflict("差額処理項目はありません")
            seq = int(db.execute(
                """SELECT COALESCE(MAX(change_seq),0)+1 AS s
                   FROM work_order_changes WHERE tenant_id=?
                     AND record_id=?""",
                (TENANT_ID, record_id)).fetchone()["s"])
            insert_append(db, actor, "work_order_changes", dict(
                record_id=record_id, change_seq=seq, change_kind="AMEND",
                reason=f"差額処理の裁決: {values['resolution']}",
                fund_state_check=json.dumps({
                    "difference_item": 0,
                    "status": "RESOLVED",
                    "resolution": values["resolution"]})))
            update(db, actor, "work_order_records", record,
                   dict(payment_hold_reason=None))
            audit105(db, actor, "g105.b6.work_order.difference_resolve",
                     "work_order_records", record_id)
            return {"id": record_id, "resolved": True}

        return write(operation)

    @router.post("/work-order-records/{record_id}/evidence-links",
                 status_code=201)
    def b6_work_order_evidence_link(record_id: int, payload: dict,
                                    actor=Depends(manager)):
        values = body_of(payload, ("file_id", "link_kind"),
                         required=("file_id", "link_kind"))
        if values["link_kind"] not in ("PHOTO", "EVIDENCE"):
            invalid("link_kind は PHOTO／EVIDENCE です")

        def operation(db):
            record = get(db, "work_order_records", record_id, lock=True)
            if record["mirror_work_order_id"] is None:
                conflict("ミラー行のない発注記録に証拠は紐付け"
                         "できません")
            ref_or_reject(db, actor, "stored_files",
                          int(values["file_id"]), "file_id",
                          "g105.b6.work_order.evidence_link")
            row_id = insert(db, actor, "file_links", dict(
                entity_type="WORK_ORDER",
                entity_id=int(record["mirror_work_order_id"]),
                file_id=int(values["file_id"]),
                link_role=values["link_kind"],
                linked_by=actor.user_id))
            audit105(db, actor, "g105.b6.work_order.evidence_link",
                     "file_links", row_id,
                     ref=f"mirror:{record['mirror_work_order_id']}")
            return {"id": row_id,
                    "entity_id": int(record["mirror_work_order_id"])}

        return write(operation)
    # -- 14.2 structured criteria consumption (PATCH-04-08) ---------------
    B6_CRITERIA = {
        "EXPL-READY": {"values": {"READY", "NOT_READY"}},
        "EXPL-COMPLIANT": {"values": {"COMPLIANT", "NOT_COMPLIANT",
                                      "UNVERIFIED"},
                           "branches": {"A", "B", "C"}},
        "CONCLUSION-DUTY": {"values": {
            "DUTY_COMPLETED", "DUTY_EXEMPT", "NOT_APPLICABLE",
            "UNKNOWN"}},
        "REPORT-VALID": {"values": {"VALID", "INVALID"}},
        "REPORT-COMPLETE": {"values": {"COMPLETE", "INCOMPLETE"}},
        "REPORT-TIMELY": {"values": {"TIMELY", "LATE", "NOT_DUE"}},
    }
    # 05 display labels (PATCH-04-08): a 05 label is a display value
    # only and is never presented as the 04 truth itself.
    B6_LABELS = {
        "INCOMPLETE": "未完",
        "COMPLETED": "完了",
        "NOT_APPLICABLE_04": "不適用（04判定）",
        "EXEMPT_04": "免除（04判定）",
        "MISSING_05": "欠落（05検出）",
        "CORRECTION_PENDING": "更正待ち（05状態）",
    }

    def b6_display_label(criterion, result, branch, correction_pending):
        if correction_pending:
            return B6_LABELS["CORRECTION_PENDING"]
        if criterion == "EXPL-READY":
            return B6_LABELS["COMPLETED"] if result == "READY" \
                else B6_LABELS["INCOMPLETE"]
        if criterion == "EXPL-COMPLIANT":
            if result == "COMPLIANT":
                return B6_LABELS["COMPLETED"]
            if result == "UNVERIFIED" and branch == "C":
                return B6_LABELS["NOT_APPLICABLE_04"]
            return B6_LABELS["INCOMPLETE"]
        if criterion == "CONCLUSION-DUTY":
            return {"DUTY_COMPLETED": B6_LABELS["COMPLETED"],
                    "DUTY_EXEMPT": B6_LABELS["EXEMPT_04"],
                    "NOT_APPLICABLE": B6_LABELS["NOT_APPLICABLE_04"],
                    "UNKNOWN": B6_LABELS["INCOMPLETE"]}[result]
        if criterion.startswith("REPORT-"):
            return B6_LABELS["COMPLETED"] if result in (
                "VALID", "COMPLETE", "TIMELY") else \
                B6_LABELS["INCOMPLETE"]
        return B6_LABELS["INCOMPLETE"]

    @router.post("/reconciliation/criteria/consume", status_code=201)
    def b6_consume_criterion(payload: dict, actor=Depends(manager)):
        values = body_of(payload, (
            "criterion", "subject_ref", "result", "branch",
            "evaluated_at", "evidence_refs", "missing_elements",
            "correction_pending", "record_missing"),
            required=("criterion", "subject_ref", "result",
                      "evaluated_at"))
        spec = B6_CRITERIA.get(values["criterion"])
        if spec is None:
            invalid("criterion は PATCH-04-08 の固定値域外です")
        if values["result"] not in spec["values"]:
            invalid(f"result {values['result']} は "
                    f"{values['criterion']} の値域外です")
        branch = values.get("branch")
        if "branches" in spec and branch is not None and \
                branch not in spec["branches"]:
            invalid("branch は A／B／C のみです")
        correction_pending = bool(values.get("correction_pending"))

        def operation(db):
            label = b6_display_label(values["criterion"],
                                     values["result"], branch,
                                     correction_pending)
            structured = {
                "criterion": values["criterion"],
                "subject_ref": values["subject_ref"],
                "result": values["result"],
                "branch": branch,
                "evaluated_at": values["evaluated_at"],
                "evidence_refs": values.get("evidence_refs") or [],
                "missing_elements": values.get("missing_elements")
                or [],
                "correction_pending": correction_pending,
                "display_label": label,
                "label_is_04_truth": False}
            record_id = None
            negative = values["result"] in (
                "NOT_READY", "NOT_COMPLIANT", "INVALID", "INCOMPLETE",
                "LATE", "UNKNOWN") or values.get("record_missing")
            if negative:
                record_id = insert(db, actor,
                                   "reconciliation_records", dict(
                                       recon_key=(
                                           "CRITERIA:"
                                           + values["subject_ref"]
                                           + ":" + values["criterion"]
                                           + ":" + str(values[
                                               "evaluated_at"])),
                                       duty_kind="CRITERIA",
                                       subject_ref=values["subject_ref"],
                                       detail=json.dumps(
                                           structured,
                                           ensure_ascii=False),
                                       status="OPEN"))
            audit105(db, actor, "g105.b6.criteria.consume",
                     "reconciliation_records", record_id or 0,
                     ref=f"{values['criterion']}:{values['result']}")
            return {"structured": structured,
                    "reconciliation_record_id": record_id}

        return write(operation)

    # -- 14.1 / 14.3 reconciliation consumption surface -------------------
    @router.get("/reconciliation/tasks", dependencies=[Depends(b6_read)])
    def b6_reconciliation_tasks(entity_type: str = None):
        with connect() as db:
            query = """SELECT * FROM post_event_tasks
                       WHERE tenant_id=?"""
            params = [TENANT_ID]
            if entity_type:
                query += " AND entity_type=?"
                params.append(entity_type)
            query += " ORDER BY id"
            rows = db.execute(query, params).fetchall()
            return {"tasks": [dict(r) for r in rows]}

    @router.post("/reconciliation/document-orphans")
    def b6_document_orphan_scan(actor=Depends(manager)):
        """Reverse reconciliation (LC-E02): formal documents without a
        business root are detected and recorded; fictional business
        facts are never generated."""

        def operation(db):
            rows = db.execute(
                """SELECT id, business_root_key FROM document_instances
                   WHERE tenant_id=? AND status='ISSUED'
                     AND (business_root_key IS NULL
                          OR business_root_key='')""",
                (TENANT_ID,)).fetchall()
            recorded = 0
            for row in rows:
                exists = db.execute(
                    """SELECT id FROM reconciliation_records
                       WHERE tenant_id=? AND recon_key=?
                         AND status='OPEN'""",
                    (TENANT_ID,
                     f"ORPHAN_DOCUMENT:document:{row['id']}")).fetchone()
                if exists is None:
                    insert(db, actor, "reconciliation_records", dict(
                        recon_key=(
                            f"ORPHAN_DOCUMENT:document:{row['id']}"),
                        duty_kind="ORPHAN_DOCUMENT",
                        subject_ref=f"document:{row['id']}",
                        detail=json.dumps({
                            "issue": "formal document without a "
                                     "business root (LC-E02)"}),
                        status="OPEN"))
                    recorded += 1
            audit105(db, actor, "g105.b6.reconciliation.orphan_scan",
                     "reconciliation_records", 0,
                     ref=f"recorded:{recorded}")
            return {"orphans_found": len(rows), "recorded": recorded}

        return write(operation)
    # -- 11 document-type enablement (PATCH-04-01..06, 18.3) --------------
    B6_LEGAL_CLASS = {
        "RENEWAL_NOTICE": "OPERATIONAL",
        "RENEWAL_NOTICE_LEASE": "OPERATIONAL",
        "DUNNING_REMINDER": "OPERATIONAL",
        "DUNNING_DEMAND": "OPERATIONAL",
        "DEPOSIT_SETTLEMENT": "FINANCIAL_STATEMENT",
    }

    def b6_subject_check(db, actor, doc_type, management_contract_id,
                         lease_id):
        """PATCH-04-01 subject dichotomy: exactly one subject root, the
        referenced subject must exist, be tenant-consistent and fit
        the document type; statutory types reject lease subjects."""
        if (management_contract_id is None) == (lease_id is None):
            invalid("文書の主体は管理契約か lease のいずれか一方のみ"
                    "です（PATCH-04-01）")
        legal_class = B6_LEGAL_CLASS.get(doc_type)
        if lease_id is not None:
            if legal_class == "STATUTORY":
                invalid("法定文書は lease 主体型では発行できません"
                        "（PATCH-04-01）")
            lease = ref_or_reject(db, actor, "leases", int(lease_id),
                                  "lease_id",
                                  "g105.b6.document.subject")
            if doc_type == "DEPOSIT_SETTLEMENT":
                deposits = db.execute(
                    """SELECT COUNT(*) AS c FROM deposits
                       WHERE tenant_id=? AND lease_id=?""",
                    (TENANT_ID, int(lease_id))).fetchone()["c"]
                if not deposits:
                    invalid("敷金精算書の lease 主体には敷金事実が"
                            "必要です（種別適合校験）")
            elif doc_type == "RENEWAL_NOTICE_LEASE":
                if lease["status"] not in (
                        "SIGNED", "OCCUPIED", "TERMINATION_PENDING"):
                    invalid("更新通知（lease 主体）の対象 lease が"
                            "更新可能な状態にありません")
            elif doc_type in ("DUNNING_REMINDER", "DUNNING_DEMAND"):
                charges = db.execute(
                    """SELECT COUNT(*) AS c FROM rent_charges
                       WHERE tenant_id=? AND lease_id=?""",
                    (TENANT_ID, int(lease_id))).fetchone()["c"]
                if not charges:
                    invalid("催告文書の lease 主体には charge 事実が"
                            "必要です（業務関係校験）")
            return lease
        return ref_or_reject(db, actor, "management_contracts",
                             int(management_contract_id),
                             "management_contract_id",
                             "g105.b6.document.subject")

    def b6_stage_role_ok(required, actor):
        role = role_of(actor)
        if required == "hq_finance":
            return role == "hq_finance"
        if required == "executive":
            return role == "executive"
        if required == "manager":
            return role in ("manager", "executive")
        return False

    def b6_stage_gate(document_id, stage):
        with connect() as db:
            doc = get(db, "document_instances", document_id)
        if doc["document_type"] not in B6_DOCUMENT_MATRIX:
            invalid("document_type は B6 啓用対象外です")
        matrix = B6_DOCUMENT_MATRIX[doc["document_type"]]
        return doc, matrix[stage]

    def b6_doc_view(db, doc):
        view = dict(doc)
        content = doc["content_snapshot"]
        if isinstance(content, str):
            content = json.loads(content) if content else {}
        view["subject_ref"] = (
            {"type": "MANAGEMENT_CONTRACT",
             "id": doc["management_contract_id"]}
            if doc["management_contract_id"] is not None else
            {"type": "LEASE", "id": doc["lease_id"]})
        view["issue_form"] = (content or {}).get("issue_form",
                                                "DETERMINED")
        view["display_notice"] = (
            "【提案・未確定】この文書は提案であり、確定した内容では"
            "ありません。"
            if view["issue_form"] == "PROPOSED" else None)
        return view

    def b6_provision_template(db, actor, doc_type):
        """Resolve (creating on first use) the document_types registry
        row and the ACTIVE default template version for a B6-enabled
        type, so instances can be written against the real 04 schema
        (template_version_id is NOT NULL there)."""
        legal_class = B6_LEGAL_CLASS[doc_type]
        row = db.execute(
            """SELECT * FROM document_types WHERE tenant_id=?
               AND document_type=?""",
            (TENANT_ID, doc_type)).fetchone()
        if row is None:
            insert(db, actor, "document_types", dict(
                document_type=doc_type, legal_class=legal_class,
                status="ACTIVE"))
            row = db.execute(
                """SELECT * FROM document_types WHERE tenant_id=?
                   AND document_type=?""",
                (TENANT_ID, doc_type)).fetchone()
        version = None
        if row["default_template_id"] is not None:
            version = db.execute(
                """SELECT v.* FROM document_template_versions v
                   JOIN document_templates t
                     ON t.tenant_id=v.tenant_id AND t.id=v.template_id
                   WHERE v.tenant_id=? AND t.id=?
                     AND v.id=t.default_version_id
                     AND v.status='ACTIVE'""",
                (TENANT_ID, int(row["default_template_id"]))).fetchone()
        if version is None:
            template_id = insert(db, actor, "document_templates", dict(
                document_type=doc_type,
                template_name=f"B6 system template: {doc_type}",
                description="Provisioned by G1-05 B6 for the enabled "
                            "document type.",
                status="ACTIVE"))
            body = {"document_type": doc_type, "format": "SYSTEM"}
            version_id = insert(db, actor,
                                "document_template_versions", dict(
                                    template_id=template_id, version_no=1,
                                    body_definition=b5_canon(body),
                                    content_hash=b5_hash(b5_canon(body)),
                                    legal_source_refs="[]",
                                    planned_from=datetime(2020, 1, 1),
                                    status="ACTIVE",
                                    activated_at=datetime.utcnow()))
            template = get(db, "document_templates", template_id)
            update(db, actor, "document_templates", template, dict(
                default_version_id=version_id))
            type_row = get(db, "document_types", int(row["id"]))
            update(db, actor, "document_types", type_row, dict(
                default_template_id=template_id))
            version = get(db, "document_template_versions", version_id)
        return version

    def b6_insert_instance(db, actor, *, doc_type, root,
                           management_contract_id, lease_id,
                           recipient, content, applicability_mode=None):
        version = b6_provision_template(db, actor, doc_type)
        legal_class = B6_LEGAL_CLASS[doc_type]
        legal_app = "STATUTORY" if str(legal_class).startswith(
            "STATUTORY_") else "VOLUNTARY_EQUIVALENT"
        subject_refs = (
            {"type": "MANAGEMENT_CONTRACT",
             "id": management_contract_id}
            if management_contract_id is not None else
            {"type": "LEASE", "id": lease_id})
        row_id = insert(db, actor, "document_instances", dict(
            document_type=doc_type, legal_class=legal_class,
            legal_applicability=legal_app,
            applicability_mode=applicability_mode,
            intake_kind="NORMAL",
            template_version_id=int(version["id"]),
            management_contract_id=management_contract_id,
            lease_id=lease_id,
            recipient_party_id=int(recipient["id"]),
            subject_refs=b5_canon(subject_refs),
            business_root_key=root, revision_no=1,
            content_snapshot=b5_canon(content),
            content_hash=b5_hash(b5_canon(content)),
            status="DRAFT"))
        return row_id

    @router.post("/documents", status_code=201)
    def b6_create_document(payload: dict,
                           actor=Depends(require_actor)):
        values = body_of(payload, (
            "document_type", "business_root_key",
            "management_contract_id", "lease_id", "recipient_party_id",
            "issue_form", "snapshot", "snapshot_hash", "content"),
            required=("document_type", "business_root_key",
                      "recipient_party_id"))
        doc_type = values["document_type"]
        if doc_type not in B6_DOCUMENT_MATRIX:
            invalid("document_type は B6 啓用対象外です")
        if not b6_stage_role_ok(B6_DOCUMENT_MATRIX[doc_type]["draft"],
                                actor):
            raise HTTPException(
                status_code=403,
                detail="起票段階の実行権限がありません（18.3 矩陣）")
        root = values["business_root_key"]
        expected_prefix = {"RENEWAL_NOTICE": "RENEWAL:",
                           "RENEWAL_NOTICE_LEASE": "RENEWAL:",
                           "DUNNING_REMINDER": "DUNNING:",
                           "DUNNING_DEMAND": "DUNNING:",
                           "DEPOSIT_SETTLEMENT": "DEPOSIT-SETTLE:"}[
                               doc_type]
        if not str(root).startswith(expected_prefix):
            invalid(f"business_root_key は {expected_prefix} 形式です")
        if doc_type == "DEPOSIT_SETTLEMENT":
            parts = str(root).split(":")
            if len(parts) != 3 or not parts[1].isdigit() or \
                    not parts[2].isdigit():
                invalid("business_root_key は DEPOSIT-SETTLE:"
                        "<settlement_id>:<part_id> 形式です"
                        "（PATCH-04-02）")
        issue_form = values.get("issue_form") or "DETERMINED"
        if issue_form not in ("DETERMINED", "PROPOSED"):
            invalid("issue_form が正しくありません")
        if issue_form == "PROPOSED":
            if doc_type not in ("RENEWAL_NOTICE",
                                "RENEWAL_NOTICE_LEASE"):
                invalid("擬議（提案）形式は更新通知のみです"
                        "（PATCH-04-03 白名单）")
            snap = values.get("snapshot")
            if not isinstance(snap, dict) or not snap.get("ref"):
                invalid("擬議には提案スナップショット参照が必須です")
            if values.get("snapshot_hash") != b5_hash(b5_canon(snap)):
                invalid("提案スナップショットの hash が一致しません")
        if issue_form == "DETERMINED" and doc_type in (
                "RENEWAL_NOTICE", "RENEWAL_NOTICE_LEASE") and \
                values.get("snapshot") is not None:
            invalid("確定発行に提案スナップショットは付けません")

        def operation(db):
            b6_subject_check(db, actor, doc_type,
                             values.get("management_contract_id"),
                             values.get("lease_id"))
            recipient = ref_or_reject(
                db, actor, "parties", int(values["recipient_party_id"]),
                "recipient_party_id", "g105.b6.document.create")
            existing = db.execute(
                """SELECT * FROM document_instances WHERE tenant_id=?
                   AND business_root_key=? AND document_type=?
                   AND status IN ('DRAFT','ISSUED')""",
                (TENANT_ID, root, doc_type)).fetchone()
            if existing is not None:
                view = b6_doc_view(db, existing)
                view["idempotent"] = True
                return view
            content = {
                "document_type": doc_type, "business_root_key": root,
                "issue_form": issue_form,
                "recipient_party_id": int(values["recipient_party_id"]),
                "body": values.get("content") or {}}
            if issue_form == "PROPOSED":
                content["proposal_snapshot"] = values["snapshot"]
                content["proposal_snapshot_hash"] = values[
                    "snapshot_hash"]
            row_id = b6_insert_instance(
                db, actor, doc_type=doc_type, root=root,
                management_contract_id=values.get(
                    "management_contract_id"),
                lease_id=values.get("lease_id"), recipient=recipient,
                content=content)
            audit105(db, actor, "g105.b6.document.create",
                     "document_instances", row_id,
                     ref=f"{doc_type}:{issue_form}")
            return {"id": row_id}

        return write(operation)

    @router.get("/documents/{document_id}",
                dependencies=[Depends(b6_read)])
    def b6_get_document(document_id: int):
        with connect() as db:
            doc = get(db, "document_instances", document_id)
            return b6_doc_view(db, doc)

    @router.post("/documents/{document_id}/confirm",
                 responses={422: {"description": "制御された拒否："
                                   "B6 対象外種別の文書・入力不正"
                                   "（FIX-P WS-P1、invalid）"},
                            409: {"description": "状態前提との競合"}})
    def b6_confirm_document(document_id: int, payload: dict = None,
                            actor=Depends(require_actor)):
        _doc, required = b6_stage_gate(document_id, "confirm")
        if required == "NONE" or not b6_stage_role_ok(required, actor):
            raise HTTPException(
                status_code=403,
                detail="この段階の実行権限がありません（18.3 矩陣）")

        def operation(db):
            doc = get(db, "document_instances", document_id, lock=True)
            if doc["status"] != "DRAFT":
                conflict("DRAFT の文書のみ確認できます")
            if int(doc["created_by"]) == actor.user_id:
                reject_audit(actor, "g105.b6.document.confirm",
                             "document_instances", document_id,
                             "second-person confirmation must differ "
                             "from the drafter")
                raise HTTPException(
                    403, "第二人確認は起票者と異なる者が行います"
                    "（18.3 矩陣）")
            update(db, actor, "document_instances", doc, dict(
                approval_hash=b5_hash(
                    f"{doc['content_hash']}:{actor.user_id}"),
                second_confirmer_id=actor.user_id,
                second_confirmed_at=datetime.utcnow()))
            audit105(db, actor, "g105.b6.document.confirm",
                     "document_instances", document_id)
            return {"id": document_id, "status": "CONFIRMED"}

        return write(operation)

    # ================================================================
    # FIX-O WS-O1 (F-R5-12): package binding at B6 issuance.
    # Spec G1-04 4.3: package_hash is determined in the ISSUE
    # transaction. The binding reuses the g104 canonical form and
    # the g104 PDF builder (module-level functions of domain_g104);
    # the stored-file write is the B6-side equivalent of the g104
    # _store_instance_pdf (which lives inside register_g104_routes
    # and cannot be shared). The binding NEVER rewrites
    # content_snapshot / content_hash / approval_hash /
    # second_confirmer fields.
    # ================================================================
    def b6_package_verify(doc, *, self_confirmed=False):
        """P3-1 split (FIX-O review filing): approval_hash invariance.
        Normal form (confirmation precedes issuance): the stored
        approval_hash must still equal the value derived at
        confirmation time from content_hash + second confirmer, and
        content_hash must still be the hash of the frozen snapshot.
        Self-confirmation form (DUNNING_DEMAND, confirm role ==
        issue role): the approval_hash was recorded inside the
        issue operation itself; verify it equals the value derived
        canonically from document_id + content_hash + confirmer,
        and that the binding does not rewrite it. Confirm=NONE
        types carry approval_hash as-is (NULL included); no value
        is ever invented."""
        content = doc["content_snapshot"]
        if isinstance(content, str):
            try:
                parsed = json.loads(content) if content else {}
            except ValueError:
                invalid("content_snapshot ga kaishaku dekimasen "
                        "(FIX-O package binding precondition)")
        else:
            parsed = content
        if b5_hash(b5_canon(parsed)) != doc["content_hash"]:
            invalid("content_hash ga toketsu snapshot to icchi shimasen "
                    "(FIX-O binding verification)")
        if self_confirmed:
            expected = b5_hash(b5_canon({
                "document_id": int(doc["id"]),
                "content_hash": doc["content_hash"],
                "confirmer_id": int(doc["second_confirmer_id"])}))
            if doc["approval_hash"] != expected:
                invalid("self-confirm approval_hash derivation mismatch "
                        "(FIX-O P3-1)")
        elif doc["second_confirmer_id"] is not None:
            expected = b5_hash(
                f"{doc['content_hash']}:{int(doc['second_confirmer_id'])}")
            if doc["approval_hash"] != expected:
                invalid("approval_hash changed since confirmation "
                        "(FIX-O binding verification)")

    def b6_bind_package(db, actor, doc, issued_at, issued_by, *,
                        self_confirmed=False):
        from backend.domain_g104 import (
            _build_instance_pdf_bytes, canonical_json, canonical_sha256)
        b6_package_verify(doc, self_confirmed=self_confirmed)
        year = (issued_at + timedelta(hours=9)).year
        db.execute(
            """INSERT INTO doc_number_sequences
               (tenant_id, fiscal_year, last_seq, created_by, updated_by)
               VALUES (?, ?, 0, ?, ?)
               ON DUPLICATE KEY UPDATE fiscal_year=fiscal_year""",
            (TENANT_ID, year, actor.user_id, actor.user_id))
        seq_row = db.execute(
            """SELECT * FROM doc_number_sequences
               WHERE tenant_id=? AND fiscal_year=? FOR UPDATE""",
            (TENANT_ID, year)).fetchone()
        next_seq = int(seq_row["last_seq"]) + 1
        update(db, actor, "doc_number_sequences", seq_row,
               {"last_seq": next_seq})
        doc_number = f"DOC-{year}-{next_seq:06d}"
        inst = dict(doc)
        inst["issued_at"] = issued_at
        inst["issued_by"] = issued_by
        pdf, digest = _build_instance_pdf_bytes(inst, doc_number)
        _pdf2, digest2 = _build_instance_pdf_bytes(inst, doc_number)
        if digest != digest2:
            invalid("正式ファイルの再導出照合が一致しません（FIX-O）")
        storage_dir = os.environ.get("ATTACHMENT_STORAGE_DIR",
                                     "/app/attachments")
        os.makedirs(storage_dir, exist_ok=True)
        stamp = issued_at.strftime("%Y%m%d%H%M%S%f")
        storage_key = (f"g105/instances/{doc['id']}-{stamp}-"
                       f"{uuid.uuid4().hex[:8]}.pdf")
        path = os.path.join(storage_dir, storage_key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(pdf)
        file_id = insert(db, actor, "stored_files", dict(
            storage_key=storage_key,
            original_name=f"{doc_number}.pdf",
            mime_type="application/pdf",
            size_bytes=len(pdf),
            sha256=digest,
            uploaded_by=actor.user_id,
            status="ACTIVE"))
        manifest = {
            "doc_number": doc_number,
            "document_type": doc["document_type"],
            "legal_class": doc["legal_class"],
            "template_version_id": doc["template_version_id"],
            "recipient_party_id": doc["recipient_party_id"],
            "content_hash": doc["content_hash"],
            "approval_hash": doc["approval_hash"],
            "file_id": file_id,
            "file_sha256": digest,
        }
        package_hash = canonical_sha256(manifest)
        if package_hash != b5_hash(b5_canon(manifest)):
            invalid("canonical 形の対照が一致しません（FIX-O）")
        return doc_number, file_id, canonical_json(manifest), package_hash

    @router.post("/documents/{document_id}/issue",
                 responses={422: {"description": "制御された拒否："
                                   "B6 対象外種別の文書・入力不正"
                                   "（FIX-P WS-P1、invalid）"},
                            409: {"description": "状態前提との競合"}})
    def b6_issue_document(document_id: int, payload: dict = None,
                          actor=Depends(require_actor)):
        _doc, required = b6_stage_gate(document_id, "issue")
        if not b6_stage_role_ok(required, actor):
            raise HTTPException(
                status_code=403,
                detail="この段階の実行権限がありません（18.3 矩陣）")

        def operation(db):
            doc = get(db, "document_instances", document_id, lock=True)
            # FIX-Q Q-5(b) / filing P3-1: at the head of the operation
            # (immediately after the document load, before the
            # DUNNING_DEMAND self-confirmation write and before the
            # package binding), enforce for dunning document types
            # only (DUNNING_REMINDER / DUNNING_DEMAND) the same
            # recipient eligibility as g104 Gate 4: the union of the
            # target contract's OPERATIONAL role columns
            # (owner_party_id / principal_party_id) and the debtor of
            # the dunning case linked by business_root_key
            # (FIX-P hardened parse: prefix "DUNNING:" + numeric case
            # id; dunning_cases.debtor_party_id is canonical; a
            # malformed key or missing case yields no basis).
            # Ineligible recipients are refused with invalid() (422),
            # the B6 controlled-error form consistent with Gate 4's
            # fail_issue=422, with a message to the same effect as
            # RW3-M01. On refusal no state transition, package binding
            # or delivery row occurs and the document stays DRAFT.
            # Non-dunning B6 types are untouched by this check.
            b6_recipient_basis = None
            if doc["document_type"] in (
                    "DUNNING_REMINDER", "DUNNING_DEMAND"):
                _legit = set()
                if doc["management_contract_id"] is not None:
                    _crow = db.execute(
                        "SELECT * FROM management_contracts "
                        "WHERE tenant_id=? AND id=?",
                        (TENANT_ID, doc["management_contract_id"]),
                    ).fetchone()
                    if _crow is not None:
                        for _col in ("owner_party_id",
                                     "principal_party_id"):
                            if _crow[_col] is not None:
                                _legit.add(int(_crow[_col]))
                _role_hit = int(doc["recipient_party_id"]) in _legit
                _debtor_hit = False
                _case_id = None
                _root_parts = str(
                    doc["business_root_key"] or "").split(":")
                if len(_root_parts) >= 2 \
                        and _root_parts[0] == "DUNNING" \
                        and _root_parts[1].isdigit():
                    _case_id = int(_root_parts[1])
                    _case_row = db.execute(
                        "SELECT debtor_party_id FROM dunning_cases "
                        "WHERE tenant_id=? AND id=?",
                        (TENANT_ID, _case_id),
                    ).fetchone()
                    if _case_row is not None:
                        _legit.add(int(_case_row["debtor_party_id"]))
                        _debtor_hit = (
                            int(doc["recipient_party_id"])
                            == int(_case_row["debtor_party_id"]))
                if int(doc["recipient_party_id"]) not in _legit:
                    invalid(
                        "宛先当事者が当該文書の dunning case の債務者"
                        "でも対象契約の受領ロールでもありません"
                        "（FIX-Q Q-5／RW3-M01 同旨）")
                _basis_parts = []
                if _role_hit:
                    _basis_parts.append("ROLE_MAP")
                if _debtor_hit:
                    _basis_parts.append(
                        f"DUNNING_CASE_DEBTOR:{_case_id}")
                if _basis_parts:
                    b6_recipient_basis = (
                        "recipient_basis=" + "+".join(_basis_parts))
            if doc["document_type"] not in B6_DOCUMENT_MATRIX:
                invalid("document_type は B6 啓用対象外です")
            matrix = B6_DOCUMENT_MATRIX[doc["document_type"]]
            self_confirmed = False
            if doc["status"] != "DRAFT":
                conflict("DRAFT の文書のみ発行できます")
            if matrix["confirm"] != "NONE" and \
                    doc["second_confirmer_id"] is None:
                # 18.3 DUNNING_DEMAND: the second confirmation is held
                # by the issuing executive themself (発行者自身が確認を
                # 兼ねる) - the issue act records the confirmation.
                if doc["document_type"] == "DUNNING_DEMAND" and \
                        matrix["confirm"] == matrix["issue"]:
                    self_confirmed = True
                    update(db, actor, "document_instances", doc, dict(
                        second_confirmer_id=actor.user_id,
                        second_confirmed_at=datetime.utcnow(),
                        approval_hash=b5_hash(b5_canon({
                            "document_id": int(doc["id"]),
                            "content_hash": doc["content_hash"],
                            "confirmer_id": actor.user_id}))))
                    doc = get(db, "document_instances",
                              int(doc["id"]), lock=True)
                else:
                    conflict("第二人確認済みの文書のみ発行できます")
            if doc["document_type"] == "DEPOSIT_SETTLEMENT":
                # LC-58 / PATCH-04-02 consumption: formal issuance is
                # bound to a CONFIRMED settlement part (the B5-landed
                # qualification); for a self-managed lease the
                # document subject is the lease itself - no management
                # contract or 03 source is ever fictionalised.
                _tag, settlement_id, part_id = str(
                    doc["business_root_key"]).split(":")
                settlement = get(db, "deposit_settlements",
                                 int(settlement_id))
                part = get(db, "deposit_settlement_parts",
                           int(part_id))
                if int(part["settlement_id"]) != int(settlement_id):
                    invalid("business_root_key の part が settlement "
                            "に属していません（PATCH-04-02）")
                if part["status"] != "CONFIRMED":
                    invalid("敷金精算書の正式発行資格が成立して"
                            "いません（part 未確定・PATCH-04-02）")
                deposit = get(db, "deposits",
                              int(settlement["deposit_id"]))
                if doc["lease_id"] is not None and \
                        int(doc["lease_id"]) != int(deposit["lease_id"]):
                    invalid("文書の lease 主体が精算対象 lease と"
                            "一致しません")
            # FIX-O WS-O1: bind the package in the SAME transaction
            # as the ISSUED transition. Any binding failure fails the
            # whole issuance and the document stays DRAFT; no path
            # produces an ISSUED document without a package.
            issued_at = datetime.utcnow()
            doc_number, file_id, manifest_json, package_hash = \
                b6_bind_package(db, actor, doc, issued_at,
                                actor.user_id,
                                self_confirmed=self_confirmed)
            update(db, actor, "document_instances", doc, dict(
                doc_number=doc_number, file_id=file_id,
                package_manifest=manifest_json,
                package_hash=package_hash,
                status="ISSUED", issued_by=actor.user_id,
                issued_at=issued_at))
            audit105(db, actor, "g105.b6.document.issue",
                     "document_instances", document_id,
                     note=b6_recipient_basis)
            return {"id": document_id, "status": "ISSUED"}

        return write(operation)

    @router.post("/documents/{document_id}/provide",
                 responses={422: {"description": "制御された拒否："
                                   "B6 対象外種別の文書・入力不正"
                                   "（FIX-P WS-P1、invalid）"},
                            409: {"description": "状態前提との競合"}})
    def b6_provide_document(document_id: int, payload: dict = None,
                            actor=Depends(require_actor)):
        _doc, required = b6_stage_gate(document_id, "provide")
        if not b6_stage_role_ok(required, actor):
            raise HTTPException(
                status_code=403,
                detail="この段階の実行権限がありません（18.3 矩陣）")
        values = body_of(payload or {}, (
            "method", "electronic_consent"),
            required=("method",))
        method = values["method"]
        if method not in ("PAPER", "ELECTRONIC"):
            invalid("method が正しくありません")

        def operation(db):
            doc = get(db, "document_instances", document_id, lock=True)
            if doc["status"] != "ISSUED":
                conflict("ISSUED の文書のみ提供開始できます")
            if not doc["package_hash"]:
                # FIX-O WS-O3: no issued package -> fail-closed.
                # Binding legacy documents is the WS-O2 maintenance
                # path's job; the business path never repairs silently
                # and never books content_hash as a package_hash.
                conflict("発行パッケージ（package_hash）がない文書は"
                         "提供できません（FIX-O WS-O3）")
            consent_id = None
            if method == "ELECTRONIC":
                # Spec 12.2 (F-B6-1): electronic provision requires a
                # consent grant whose document_type matches AND whose
                # method_type is an electronic method (EMAIL_SEND /
                # PORTAL_POST / PORTAL_VIEW / MEDIA), with the consent
                # and the grant both ACTIVE -- for every document,
                # statutory or not (LC-59).
                grant = db.execute(
                    """SELECT g.consent_id FROM consent_grants g
                       JOIN electronic_consents c
                         ON c.tenant_id=g.tenant_id
                        AND c.id=g.consent_id
                       WHERE g.tenant_id=? AND g.document_type=?
                         AND c.party_id=? AND c.status='ACTIVE'
                         AND g.grant_status='ACTIVE'
                         AND g.method_type IN ('EMAIL_SEND',
                             'PORTAL_POST', 'PORTAL_VIEW', 'MEDIA')
                       ORDER BY g.id DESC LIMIT 1""",
                    (TENANT_ID, doc["document_type"],
                     int(doc["recipient_party_id"]))).fetchone()
                if grant is not None:
                    consent_id = int(grant["consent_id"])
                else:
                    invalid("電子的提供には対象文書種別・電子的方式に"
                            "一致する有効な承諾 grant が必要です"
                            "（§12.2／LC-59）")
            if doc["document_type"] in ("DUNNING_REMINDER",
                                        "DUNNING_DEMAND"):
                # LC-55: re-validate unpaid amount, recipient and
                # stage immediately before provision starts.
                # FIX-P WS-P4 secondary item (reproduced on the
                # candidate stack): a DUNNING root key whose case
                # segment is missing or non-numeric previously fell
                # through to ValueError/IndexError -> HTTP 500.
                # Creation checks the "DUNNING:" prefix only, so the
                # parse point carries the same invalid() guard form.
                _root_parts = str(doc["business_root_key"]).split(":")
                if len(_root_parts) < 2 or not _root_parts[1].isdigit():
                    invalid("business_root_key の case 参照が不正です"
                            "（DUNNING:<case_id>:... 形式）")
                case_id = int(_root_parts[1])
                case = get(db, "dunning_cases", case_id, lock=True)
                charges = b6_case_charges(db, case)
                view = b6_case_view(db, case)
                if view["total_unpaid"] <= 0:
                    conflict("提供開始直前の再校验で未清償額が消失して"
                             "います。再生成が必要です（LC-55）")
                recipient = get(db, "parties",
                                int(doc["recipient_party_id"]))
                content = doc["content_snapshot"]
                if isinstance(content, str):
                    content = json.loads(content) if content else {}
                if int((content or {}).get("recipient_party_id") or 0) \
                        != int(doc["recipient_party_id"]):
                    conflict("提供開始直前の再校验で宛先が変化して"
                             "います。再生成が必要です（LC-55）")
                # FIX-K WS-3 (F-R5-07, ruling K-5 form A): the stage is
                # re-evaluated as of the business date frozen in the
                # case's extraction_snapshot at extraction time, never
                # the execution date. A missing snapshot / as_of is
                # fail-closed (explicit 409); there is NO silent
                # fallback to the execution date.
                _snap = case.get("extraction_snapshot")
                if isinstance(_snap, str):
                    _snap = json.loads(_snap) if _snap else {}
                _as_of_raw = (_snap or {}).get("as_of")
                if not _as_of_raw:
                    conflict("LC-55 as_of missing (FIX-K WS-3 fail-closed)")
                try:
                    _as_of = date.fromisoformat(str(_as_of_raw)[:10])
                except ValueError:
                    conflict("LC-55 as_of invalid (FIX-K WS-3 fail-closed)")
                stages = [b6_stage_for(c, _as_of)
                          for c in charges
                          if b5_charge_unpaid(db, c) > 0]
                expected_type = "DUNNING_DEMAND" if any(
                    s == 2 for s in stages) else "DUNNING_REMINDER"
                if expected_type != doc["document_type"]:
                    conflict("提供開始直前の再校验で段階が変化して"
                             "います。再生成が必要です（LC-55）")
            attempt_no = int(db.execute(
                """SELECT COALESCE(MAX(attempt_no),0)+1 AS s
                   FROM document_deliveries WHERE tenant_id=?
                     AND instance_id=?""",
                (TENANT_ID, document_id)).fetchone()["s"])
            delivery_id = insert(db, actor, "document_deliveries",
                                 dict(
                                     instance_id=document_id,
                                     attempt_no=attempt_no,
                                     method=method,
                                     destination_snapshot=b5_canon({
                                         "recipient_party_id": int(
                                             doc["recipient_party_id"])}),
                                     package_hash=doc["package_hash"],
                                     consent_id=consent_id,
                                     authorized_at=datetime.utcnow(),
                                     method_type=method,
                                     initiated_by=actor.user_id,
                                     initiated_at=datetime.utcnow(),
                                     channel=method,
                                     execution_idempotency_key=(
                                         f"b6-provide:{document_id}:"
                                         f"{attempt_no}"),
                                     status="INITIATED"))
            audit105(db, actor, "g105.b6.document.provide",
                     "document_instances", document_id,
                     ref=f"method:{method} delivery:{delivery_id}")
            return {"id": document_id, "delivery_id": delivery_id,
                    "provision_started": True}

        return write(operation)

    # PATCH-04-06: renewal explanation mapping.
    @router.post("/renewal-explanations", status_code=201)
    def b6_create_renewal_explanation(payload: dict,
                                      actor=Depends(manager)):
        values = body_of(payload, (
            "renewal_case_id", "branch", "recipient_party_id"),
            required=("renewal_case_id", "branch",
                      "recipient_party_id"))
        if values["branch"] not in ("A", "B"):
            invalid("更新説明は分支 A／B のみです。分支 C は更新手続に"
                    "適用されません（PATCH-04-06）")

        def operation(db):
            case = ref_or_reject(db, actor, "renewal_cases",
                                 int(values["renewal_case_id"]),
                                 "renewal_case_id",
                                 "g105.b6.renewal_explanation.create")
            root = f"EXPL-RENEWAL:{values['renewal_case_id']}"
            existing = db.execute(
                """SELECT * FROM document_instances WHERE tenant_id=?
                   AND business_root_key=? AND document_type=
                   'EXPLANATION_INITIAL'""",
                (TENANT_ID, root)).fetchone()
            if existing is not None:
                view = b6_doc_view(db, existing)
                view["idempotent"] = True
                return view
            recipient = ref_or_reject(
                db, actor, "parties",
                int(values["recipient_party_id"]),
                "recipient_party_id",
                "g105.b6.renewal_explanation.create")
            content = {
                "document_type": "EXPLANATION_INITIAL",
                "business_root_key": root, "issue_form": "DETERMINED",
                "explanation_branch": values["branch"],
                "explanation_scope": "FULL",
                "recipient_party_id": int(values["recipient_party_id"])}
            row_id = b6_insert_instance(
                db, actor, doc_type="EXPLANATION_INITIAL", root=root,
                management_contract_id=int(case["contract_id"]),
                lease_id=None, recipient=recipient, content=content,
                applicability_mode="FULL")
            audit105(db, actor, "g105.b6.renewal_explanation.create",
                     "document_instances", row_id, ref=root)
            return {"id": row_id, "business_root_key": root}

        return write(operation)
    # -- 10 F-B5-5 / F-B5-6 two-stage refinement --------------------------
    # Landing (acceptance 15.3-10): the B5 single-step entrances stay
    # compatible; the refined two-stage entrances split the roles -
    # resubmit draft = hq_finance, resubmit approval = executive;
    # attempt-result verification = hq_finance, final confirmation =
    # executive. The substantive guards are unchanged (no resubmit
    # while UNKNOWN, not-debited bank evidence required, cap of 3
    # resubmits plus an executive decision record).
    def b6_last_attempt(db, refund_id):
        return db.execute(
            """SELECT * FROM deposit_refund_attempts
               WHERE tenant_id=? AND deposit_refund_id=?
               ORDER BY attempt_seq DESC LIMIT 1""",
            (TENANT_ID, refund_id)).fetchone()

    @router.post("/deposit-refunds/{refund_id}/resubmit-drafts",
                 status_code=201)
    def b6_resubmit_draft(refund_id: int, payload: dict,
                          actor=Depends(hq)):
        values = body_of(payload, (
            "not_debited_evidence_ref", "executive_decision_ref"),
            required=("not_debited_evidence_ref",))
        _check_str(values["not_debited_evidence_ref"],
                   "not_debited_evidence_ref", 191)

        def operation(db):
            if role_of(actor) != "hq_finance":
                reject_audit(actor, "g105.b6.refund.resubmit_draft",
                             "deposit_refunds", refund_id,
                             "起票は hq_finance のみです（F-B5-5）")
                raise HTTPException(
                    403, "起票は hq_finance のみです（F-B5-5）")
            refund = get(db, "deposit_refunds", refund_id, lock=True)
            if refund["resubmit_draft_by"] is not None:
                conflict("再提出の起票は既に存在します")
            if refund["status"] == "UNKNOWN":
                conflict("UNKNOWN の間は再送信しません。結果が確定"
                         "してから再提出します（実質ガード不変）")
            if refund["status"] != "OPEN":
                conflict("再提出できる状態ではありません")
            last = b6_last_attempt(db, refund_id)
            if last is None or last["status"] != "FAILED" or \
                    not last["not_debited_evidence_ref"]:
                conflict("再試行は銀行証拠により未出金が確認できた"
                         "場合に限ります（実質ガード不変）")
            if int(refund["resubmit_count"]) >= 3 and \
                    not values.get("executive_decision_ref"):
                conflict("再提出上限 3 回に到達しました。executive "
                         "の裁決記録が必要です（実質ガード不変）")
            update(db, actor, "deposit_refunds", refund, dict(
                resubmit_draft_by=actor.user_id,
                resubmit_draft_evidence=values[
                    "not_debited_evidence_ref"],
                resubmit_draft_decision=values.get(
                    "executive_decision_ref"),
                resubmit_draft_at=datetime.utcnow()))
            audit105(db, actor, "g105.b6.refund.resubmit_draft",
                     "deposit_refunds", refund_id)
            return {"id": refund_id, "stage": "DRAFTED"}

        return write(operation)

    @router.post("/deposit-refunds/{refund_id}/resubmit-approve")
    def b6_resubmit_approve(refund_id: int, payload: dict = None,
                            actor=Depends(executive)):
        def operation(db):
            refund = get(db, "deposit_refunds", refund_id, lock=True)
            if refund["resubmit_draft_by"] is None:
                conflict("起票（hq_finance）が先に必要です")
            last = b6_last_attempt(db, refund_id)
            seq = int(last["attempt_seq"]) + 1
            outstanding = int(refund["amount"]) - int(
                refund["settled_amount"])
            attempt_id = insert_append(
                db, actor, "deposit_refund_attempts", dict(
                    deposit_refund_id=refund_id, attempt_seq=seq,
                    executor_attempt_ref=(
                        f"DEPOSIT_REFUND:{refund_id}:A{seq}"),
                    submitted_at=datetime.utcnow(), channel="BANK",
                    status="SUBMITTED", amount=outstanding,
                    not_debited_evidence_ref=refund[
                        "resubmit_draft_evidence"]))
            b5_update(db, actor, "deposit_refunds", refund, dict(
                status="INSTRUCTED",
                resubmit_count=int(refund["resubmit_count"]) + 1,
                resubmit_draft_by=None, resubmit_draft_evidence=None,
                resubmit_draft_decision=None, resubmit_draft_at=None))
            audit105(db, actor, "g105.b6.refund.resubmit_approve",
                     "deposit_refunds", refund_id,
                     ref=f"attempt:{attempt_id} seq:{seq}")
            return {"id": refund_id, "attempt_id": attempt_id,
                    "attempt_seq": seq, "stage": "APPROVED"}

        return write(operation)

    @router.post("/deposit-refund-attempts/{attempt_id}/result/verify")
    def b6_attempt_result_verify(attempt_id: int, payload: dict,
                                 actor=Depends(hq)):
        values = body_of(payload, (
            "result", "amount", "bank_evidence_ref",
            "not_debited_evidence_ref"),
            required=("result",))
        if values["result"] not in ("CONFIRMED", "FAILED", "UNKNOWN"):
            invalid("result が正しくありません（RETURNED は一段経路"
                    "で処理します）")
        if values["result"] == "CONFIRMED" and \
                not values.get("bank_evidence_ref"):
            invalid("銀行証拠参照が必須です")

        def operation(db):
            if role_of(actor) != "hq_finance":
                reject_audit(actor, "g105.b6.refund.result_verify",
                             "deposit_refund_attempts", attempt_id,
                             "核実は hq_finance のみです（F-B5-6）")
                raise HTTPException(
                    403, "核実は hq_finance のみです（F-B5-6）")
            attempt = get(db, "deposit_refund_attempts", attempt_id,
                          lock=True)
            if attempt["status"] != "SUBMITTED":
                conflict("SUBMITTED の試行のみ核実できます")
            if attempt["pending_result"] is not None:
                conflict("既に核実済みです")
            updates = dict(
                pending_result=values["result"],
                pending_amount=values.get("amount"),
                pending_evidence=values.get("bank_evidence_ref"),
                verified_by=actor.user_id)
            if values["result"] == "FAILED" and \
                    values.get("not_debited_evidence_ref"):
                updates["not_debited_evidence_ref"] = values[
                    "not_debited_evidence_ref"]
            update(db, actor, "deposit_refund_attempts", attempt,
                   updates)
            audit105(db, actor, "g105.b6.refund_attempt.verify",
                     "deposit_refund_attempts", attempt_id)
            return {"id": attempt_id, "stage": "VERIFIED"}

        return write(operation)

    @router.post("/deposit-refund-attempts/{attempt_id}/result/confirm")
    def b6_attempt_result_confirm(attempt_id: int, payload: dict = None,
                                  actor=Depends(executive)):
        def operation(db):
            attempt = get(db, "deposit_refund_attempts", attempt_id,
                          lock=True)
            if attempt["pending_result"] is None:
                conflict("核実（hq_finance）が先に必要です")
            refund = get(db, "deposit_refunds",
                         int(attempt["deposit_refund_id"]), lock=True)
            settlement = get(db, "deposit_settlements",
                             int(refund["settlement_id"]), lock=True)
            deposit = get(db, "deposits", int(refund["deposit_id"]),
                          lock=True)
            result = attempt["pending_result"]
            amount = int(attempt["pending_amount"] or 0)
            if result == "CONFIRMED":
                evidence = attempt["pending_evidence"]
                if not evidence:
                    invalid("銀行証拠参照が必須です")
                clash = db.execute(
                    """SELECT id FROM deposit_refund_attempts
                       WHERE tenant_id=? AND bank_evidence_ref=?
                         AND id<>?""",
                    (TENANT_ID, evidence, attempt_id)).fetchone()
                if clash is not None:
                    conflict("銀行証拠は 1 件の attempt にのみ帰属"
                             "させます（使い回し禁止）")
                if amount <= 0 or amount > int(attempt["amount"]):
                    invalid("確定額は試行額の範囲内です")
                db.execute(
                    """UPDATE deposit_refund_attempts SET
                       status='CONFIRMED', bank_evidence_ref=?,
                       pending_result=NULL, pending_amount=NULL,
                       pending_evidence=NULL, verified_by=NULL
                       WHERE tenant_id=? AND id=?""",
                    (evidence, TENANT_ID, attempt_id))
                if refund["custodian_type"] == "MANAGER":
                    db.execute(
                        """UPDATE deposits SET refunded_amount=
                           refunded_amount+? WHERE tenant_id=?
                             AND id=?""",
                        (amount, TENANT_ID, deposit["id"]))
                settled = int(refund["settled_amount"]) + amount
                new_status = "CONFIRMED" if settled >= int(
                    refund["amount"]) else "PARTIALLY_SETTLED"
                b5_update(db, actor, "deposit_refunds", refund, dict(
                    status=new_status, settled_amount=settled,
                    bank_evidence_ref=evidence))
                if new_status == "CONFIRMED":
                    b5_update(db, actor, "deposit_settlements",
                              settlement,
                              dict(actual_completed_at=datetime
                                   .utcnow()))
                audit105(db, actor, "g105.b6.refund_attempt.confirm",
                         "deposit_refund_attempts", attempt_id,
                         ref=f"CONFIRMED:{amount}")
                return {"id": attempt_id, "result": "CONFIRMED",
                        "refund_status": new_status,
                        "settled_amount": settled}
            db.execute(
                """UPDATE deposit_refund_attempts SET status=?,
                   pending_result=NULL, pending_amount=NULL,
                   pending_evidence=NULL, verified_by=NULL
                   WHERE tenant_id=? AND id=?""",
                (result, TENANT_ID, attempt_id))
            if result == "UNKNOWN":
                b5_update(db, actor, "deposit_refunds", refund, dict(
                    status="UNKNOWN"))
            elif result == "FAILED":
                b5_update(db, actor, "deposit_refunds", refund, dict(
                    status="OPEN"))
            audit105(db, actor, "g105.b6.refund_attempt.confirm",
                     "deposit_refund_attempts", attempt_id,
                     ref=f"result:{result}")
            return {"id": attempt_id, "result": result}

        return write(operation)

    # -- 10 permission matrix: full 15 integration ------------------------
    B6_PERMISSION_ROWS = [
        {"endpoint": "POST /g105/dunning/extract", "role": "manager"},
        {"endpoint": "POST /g105/dunning-cases/{id}/contact-hold",
         "role": "manager"},
        {"endpoint": "POST /g105/dunning-cases/{id}/promises",
         "role": "manager"},
        {"endpoint": "POST /g105/inspection-plans", "role": "manager"},
        {"endpoint": "POST /g105/insurance-policies", "role": "manager"},
        {"endpoint": "POST /g105/vacancy-listings", "role": "manager"},
        {"endpoint": "POST /g105/work-order-records", "role": "manager"},
        {"endpoint": "POST /g105/documents (draft)",
         "role": "hq_finance"},
        {"endpoint": "POST /g105/documents/{id}/confirm (DEPOSIT_"
                    "SETTLEMENT)", "role": "executive != drafter"},
        {"endpoint": "POST /g105/documents/{id}/issue (DUNNING_DEMAND)",
         "role": "executive"},
        {"endpoint": "POST /g105/documents/{id}/provide (DEPOSIT_"
                    "SETTLEMENT)", "role": "hq_finance"},
        {"endpoint": "POST /g105/documents/{id}/provide (DUNNING_"
                    "REMINDER)", "role": "manager"},
        {"endpoint": "POST /g105/documents/{id}/provide (DUNNING_"
                    "DEMAND)", "role": "executive"},
        {"endpoint": "POST /g105/deposit-refunds/{id}/resubmit-drafts",
         "role": "hq_finance"},
        {"endpoint": "POST /g105/deposit-refunds/{id}/resubmit-approve",
         "role": "executive"},
        {"endpoint": "POST /g105/deposit-refund-attempts/{id}/result/"
                    "verify", "role": "hq_finance"},
        {"endpoint": "POST /g105/deposit-refund-attempts/{id}/result/"
                    "confirm", "role": "executive"},
        {"endpoint": "GET /g105/* (reads)", "role": "executive/hq_finance/manager (b6_read)"},
    ]

    @router.get("/permission-matrix", dependencies=[Depends(b6_read)])
    def b6_permission_matrix():
        return {"batch": "G1-05 B6",
                "rows": B6_PERMISSION_ROWS,
                "document_matrix": B6_DOCUMENT_MATRIX,
                "display_labels": B6_LABELS,
                "criteria_value_domains": {
                    k: sorted(v["values"]) for k, v in
                    B6_CRITERIA.items()}}

    app.include_router(router)
