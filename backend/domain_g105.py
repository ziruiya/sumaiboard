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
import os
from datetime import date, datetime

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

    app.include_router(router)
