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

    def resolve_version_on(db, contract_id, on_date):
        return db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               AND effective_from<=? AND (effective_to IS NULL OR effective_to>?)
               ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
            (TENANT_ID, contract_id, on_date, on_date)).fetchone()

    def latest_version(db, contract_id):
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

    def validate_b2_change(db, contract, change_type, before, after):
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
                _jload(proposal["after_snapshot"], {}) or {})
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
                   AND contract_id=? AND effective_from>=?
                   AND version_status<>'SUPERSEDED'
                   ORDER BY effective_from""",
                (TENANT_ID, contract["id"], effective_date)).fetchall():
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
            root_key = f"EXPL-CHG:{proposals[0]['amendment_id']}"
            state, inst = ready_recheck(
                db, root_key=root_key, contract_id=contract_id,
                doc_type="EXPLANATION_CHANGE",
                final_content_hash=values["final_content_hash"],
                agreement_at=agreement_at)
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
            current = latest_version(db, contract_id)
            merged = _jload(current["terms_snapshot"], {}) or {}
            merged.update(values["new_term"])
            for proposal in proposals:
                merged.update(validate_b2_change(
                    db, contract, proposal["change_type"],
                    _jload(proposal["before_snapshot"], {}) or {},
                    _jload(proposal["after_snapshot"], {}) or {}))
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

    app.include_router(router)
