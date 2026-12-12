"""G1-06 B1 import foundation: onboarding plans, source namespaces,
import jobs with the section 2.3 state machine, the job_executions
attempt model (spec 1.3), the MASTER-track posting executor, the
section 2.4 post-unknown resolution protocol with posting-generation
fencing, and the permanent master source registry (spec 2.5).

Implements the frozen G1-06 spec V0.5.1 sections 1.2 / 1.3 / 2.1-2.5
(B1 batch scope; see the build brief and acceptance record section 2):

- onboarding_plans approval validation (1.2): a REQUIRED scope must
  carry an object-level criterion (an identity list or an identity-set
  digest); counts + amount control totals alone never prove
  completeness. NOT_APPLICABLE requires a reason. A plan whose scopes
  are empty or all NOT_APPLICABLE cannot be approved.
- source_namespaces are registered / retired by executive only; a job
  may only reference an ACTIVE registered namespace.
- import jobs (physical table onboarding_import_jobs; the legacy
  import_jobs table is a different in-service feature and is untouched)
  follow the 2.3 state machine exactly, one transition service, every
  transition audited. POSTING -> POSTED is never reachable through the
  generic transition: only the posting transaction / the 2.4 protocol
  may establish POSTED. Cancellation after POSTING is refused;
  cancellation and submission serialise on the job row lock.
- input hash (2.3 / 9.2 calibre): canonical hash over the staging
  rows' payload_hash set + mapping binding + declared_totals. It is
  bound as approval_package_hash when the job enters APPROVAL_PENDING;
  any later input change expires the approval (APPROVAL_EXPIRED),
  checked again immediately before POSTING.
- job_executions (1.3): idempotency_key is the logical execution
  identity; a duplicate trigger returns the existing logical execution
  and never creates a second one. Retries append a new attempt_no;
  old attempts are never overwritten. Only one RUNNING attempt per
  key. A RUNNING attempt older than STALE_RUNNING_THRESHOLD_SECONDS
  is swept to UNKNOWN with an audit record; nothing auto-reruns.
- execute_posting (MASTER track in full; OPENING track passes only
  zero-candidate jobs through receipt + state, per the coordinator's
  batch-boundary ruling disclosed in the review package): one
  transaction -- job row lock re-acquired, the attempt's fixed
  posting_generation must equal the job's current generation, roots
  are registered in master_source_registry, posting_receipts is
  written, the job becomes POSTED and the candidate rows are copied
  to import_evidence_archive. Same key + same payload + same target
  is an idempotent hit; same key + different payload rolls the whole
  transaction back, records E-DUP-ROOT and leaves the job
  POST_FAILED. A REVOKED root re-introduced with its original
  payload appends a RESTORE correction; a second root is never
  created (INV-B / IM-E01).
- resolve_post_unknown (2.4): only POST_UNKNOWN jobs are considered;
  an established POSTED is never overwritten. Judgement requires the
  termination proof first (execution record in a final state AND no
  live DB transaction/lock under that execution's worker connection);
  without proof the job stays POST_UNKNOWN (proof_pending) and
  nothing is retried automatically. With proof: receipt present and
  counts matching the approval package -> COMMITTED (job POSTED);
  no trace in the registry / targets -> ROLLED_BACK (job
  POST_FAILED); otherwise the job stays POST_UNKNOWN with an audit
  escalation record (operation_cases is B6 scope). Both judgements
  advance posting_generation, which permanently fences the old
  attempt (its fixed generation no longer matches).

Self-assigned error codes (the section 8 catalogue is B5 scope; these
are used consistently inside this batch and disclosed in the review
package): E-PLAN-EMPTY, E-PLAN-CRITERIA, E-PLAN-NA-REASON,
E-PLAN-ALL-NA, E-NS-UNREGISTERED, E-NS-RETIRED, E-JOB-PLAN-MISSING,
E-JOB-OPENING-DATES, E-TRANSITION, E-POST-DIRECT, E-POST-VIA-EXECUTE,
E-POST-STATE, E-POST-SCOPE, E-POST-TARGET, E-APPROVAL-EXPIRED,
E-NOT-EXPIRED, E-DUP-ROOT, E-FENCED, E-EXEC-RUNNING,
E-REVERSAL-GUARD.
"""

import csv
import hashlib
import io
import json
import math
import os
import re
import uuid
import zipfile
from datetime import date, datetime, timedelta
from fractions import Fraction

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pymysql.err import IntegrityError, OperationalError

from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g106")

NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}

# Spec 1.3: a RUNNING execution older than this threshold (seconds) is
# considered stale and is swept to UNKNOWN. Stated as a constant, per
# the build brief.
STALE_RUNNING_THRESHOLD_SECONDS = 900

PLAN_STATUSES = (
    "DRAFT", "IN_PROGRESS", "READY_FOR_FIRST_MONTH", "COMPLETED",
    "SUSPENDED")
PLAN_EDGES = {
    "DRAFT": {"SUSPENDED"},
    "IN_PROGRESS": {"READY_FOR_FIRST_MONTH", "SUSPENDED"},
    "READY_FOR_FIRST_MONTH": {"COMPLETED", "SUSPENDED"},
    "SUSPENDED": {"IN_PROGRESS"},
    "COMPLETED": set(),
}

JOB_STATUSES = (
    "RECEIVED", "PARSING", "PARSE_FAILED", "VALIDATING",
    "VALIDATION_DONE", "DRY_RUNNING", "DRY_RUN_DONE", "DRY_RUN_FAILED",
    "APPROVAL_PENDING", "APPROVED", "APPROVAL_EXPIRED",
    "APPROVAL_REJECTED", "POSTING", "POSTED", "POST_FAILED",
    "POST_UNKNOWN", "RECONCILING", "RECONCILED", "CLOSED",
    "CANCELLED", "REVERSED")

# Spec 2.3 edge set. POSTING is entered only by execute_posting and
# POSTED is established only by the posting transaction / the 2.4
# protocol, so neither appears as a generic target here; the POSTING
# row lists only its non-POSTED exits for completeness of the record
# (they too are driven by the executor / protocol, not by callers).
JOB_EDGES = {
    "RECEIVED": {"PARSING", "CANCELLED"},
    "PARSING": {"PARSE_FAILED", "VALIDATING", "CANCELLED"},
    "PARSE_FAILED": set(),
    "VALIDATING": {"VALIDATION_DONE", "CANCELLED"},
    "VALIDATION_DONE": {"DRY_RUNNING", "CANCELLED"},
    "DRY_RUNNING": {"DRY_RUN_DONE", "DRY_RUN_FAILED", "CANCELLED"},
    "DRY_RUN_FAILED": {"VALIDATION_DONE"},
    "DRY_RUN_DONE": {"VALIDATION_DONE", "APPROVAL_PENDING", "CANCELLED"},
    "APPROVAL_PENDING": {"APPROVED", "APPROVAL_EXPIRED",
                         "APPROVAL_REJECTED", "CANCELLED"},
    "APPROVAL_REJECTED": {"DRY_RUN_DONE"},
    "APPROVED": {"APPROVAL_EXPIRED", "CANCELLED"},
    "APPROVAL_EXPIRED": {"DRY_RUN_DONE"},
    "POSTING": {"POST_FAILED", "POST_UNKNOWN"},
    "POST_FAILED": {"APPROVED", "APPROVAL_EXPIRED"},
    "POST_UNKNOWN": set(),
    "POSTED": {"RECONCILING", "REVERSED"},
    "RECONCILING": {"RECONCILED"},
    "RECONCILED": {"CLOSED", "REVERSED"},
    "CLOSED": {"REVERSED"},
    "CANCELLED": set(),
    "REVERSED": set(),
}

EXECUTION_FINAL_STATES = {"SUCCEEDED", "FAILED", "UNKNOWN"}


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


def _loads(value):
    if value is None or isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _payload_hash(payload):
    return _sha256(_canonical(payload))


class _PostingFailure(Exception):
    """A posting-transaction failure that rolls the whole transaction
    back and leaves the job POST_FAILED with the reason recorded
    (spec 2.3 confirmed-rollback path)."""

    def __init__(self, error_code, staging_row_id, message):
        super().__init__(message)
        self.error_code = error_code
        self.staging_row_id = staging_row_id
        self.message = message


class _DupRoot(_PostingFailure):
    def __init__(self, source_identity_key, staging_row_id):
        super().__init__(
            "E-DUP-ROOT", staging_row_id,
            f"E-DUP-ROOT: {source_identity_key}")
        self.source_identity_key = source_identity_key


def register_g106_routes(app, connect, require_actor, audit,
                         normalize_role=None):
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
    g106_write = require_roles("manager", "executive")
    g106_read = require_roles("executive", "hq_finance", "manager")

    # -- shared helpers (same discipline as domain_g105) --------------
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
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, created_by, {columns}) "
            f"VALUES (?, ?, {placeholders})",
            (TENANT_ID, actor.user_id if actor else None,
             *values.values()),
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

    def audit106(db, actor, action, target_type, target_id, *,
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

    def present(row):
        if row is None:
            return None
        out = dict(row)
        for key, value in list(out.items()):
            if isinstance(value, (datetime, date)):
                out[key] = value.isoformat()
            elif isinstance(value, str) and value[:1] in ("{", "["):
                parsed = _loads(value)
                if isinstance(parsed, (dict, list)):
                    out[key] = parsed
        return out

    # -- input hash (spec 2.3 / approval binding) ----------------------
    def compute_input_hash(db, job):
        rows = db.execute(
            """SELECT file_seq, sheet_kind, row_no, payload_hash
               FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        material = {
            "rows": [[r["file_seq"], r["sheet_kind"], r["row_no"],
                      r["payload_hash"]] for r in rows],
            "mapping": [job["mapping_profile_id"], job["mapping_version"]],
            "template": [job["template_code"], job["template_version"]],
            "declared_totals": _loads(job["declared_totals"]),
        }
        return _sha256(_canonical(material))

    def job_or_404(db, job_id, *, lock=False):
        return get(db, "onboarding_import_jobs", job_id, lock=lock)

    def transition_job(db, actor, job, to_status, *, note=None):
        from_status = job["status"]
        update(db, actor, "onboarding_import_jobs", job,
               {"status": to_status})
        audit106(db, actor, "g106.jobs.transition",
                 "onboarding_import_jobs", job["id"],
                 ref=f"{from_status}->{to_status}", note=note)
        job["status"] = to_status
        job["version"] = job["version"] + 1
        return job

    # -- plans (spec 1.2) ----------------------------------------------
    def validate_plan_scopes(scopes):
        """Approval-time completeness validation. Returns an error
        code string or None."""
        if not isinstance(scopes, dict) or not scopes:
            return "E-PLAN-EMPTY"
        required_seen = False
        for category, entry in scopes.items():
            if not isinstance(entry, dict):
                return "E-PLAN-CRITERIA"
            status = entry.get("status")
            if status == "REQUIRED":
                required_seen = True
                keys = entry.get("identity_keys")
                digest = entry.get("identity_digest")
                has_keys = isinstance(keys, list) and len(keys) > 0
                has_digest = isinstance(digest, str) and bool(digest.strip())
                if not has_keys and not has_digest:
                    return "E-PLAN-CRITERIA"
            elif status == "NOT_APPLICABLE":
                reason = entry.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    return "E-PLAN-NA-REASON"
            else:
                return "E-PLAN-CRITERIA"
        if not required_seen:
            return "E-PLAN-ALL-NA"
        return None

    @router.post("/plans", status_code=201, dependencies=[Depends(g106_write)])
    def create_plan(payload: dict, actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("plan_code", "customer_name", "cutoff_date",
             "first_open_month", "required_scopes"),
            required=("plan_code", "customer_name", "cutoff_date",
                      "first_open_month", "required_scopes"))
        _check_str(values["plan_code"], "plan_code", 32)
        _check_str(values["customer_name"], "customer_name", 200)
        for field in ("cutoff_date", "first_open_month"):
            try:
                date.fromisoformat(str(values[field])[:10])
            except ValueError:
                invalid(f"{field} の日付が正しくありません")
        if not isinstance(values["required_scopes"], dict):
            invalid("required_scopes はオブジェクトで指定してください")

        def operation(db):
            plan_id = insert(db, actor, "onboarding_plans", {
                "plan_code": values["plan_code"],
                "customer_name": values["customer_name"],
                "cutoff_date": str(values["cutoff_date"])[:10],
                "first_open_month": str(values["first_open_month"])[:10],
                "required_scopes": _canonical(values["required_scopes"]),
                "status": "DRAFT",
            })
            audit106(db, actor, "g106.plans.create", "onboarding_plans",
                     plan_id, ref=values["plan_code"])
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    @router.get("/plans/{plan_id}", dependencies=[Depends(g106_read)])
    def get_plan(plan_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    @router.post("/plans/{plan_id}/approve", dependencies=[Depends(executive)])
    def approve_plan(plan_id: int, actor=Depends(require_actor)):
        def operation(db):
            plan = get(db, "onboarding_plans", plan_id, lock=True)
            if plan["status"] != "DRAFT":
                conflict("E-TRANSITION: 承認できるのは DRAFT の計画のみです")
            error = validate_plan_scopes(_loads(plan["required_scopes"]))
            if error:
                raise HTTPException(
                    422, f"{error}: 計画の対象級判据が不足しています")
            update(db, actor, "onboarding_plans", plan, {
                "status": "IN_PROGRESS",
                "approved_by": actor.user_id,
                "approved_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
            audit106(db, actor, "g106.plans.approve", "onboarding_plans",
                     plan_id)
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    @router.post("/plans/{plan_id}/transition",
                 dependencies=[Depends(g106_write)])
    def transition_plan(plan_id: int, payload: dict,
                        actor=Depends(require_actor)):
        values = body_of(payload, ("to_status",), required=("to_status",))
        to_status = values["to_status"]
        if to_status not in PLAN_STATUSES:
            invalid("to_status が正しくありません")

        def operation(db):
            plan = get(db, "onboarding_plans", plan_id, lock=True)
            if to_status not in PLAN_EDGES.get(plan["status"], set()):
                conflict(f"E-TRANSITION: {plan['status']} -> {to_status} "
                         "は許可されていません")
            from_status = plan["status"]
            update(db, actor, "onboarding_plans", plan,
                   {"status": to_status})
            audit106(db, actor, "g106.plans.transition",
                     "onboarding_plans", plan_id,
                     ref=f"{from_status}->{to_status}")
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    # -- source namespaces (spec 2.5 note) ------------------------------
    @router.post("/source-namespaces", status_code=201,
                 dependencies=[Depends(executive)])
    def create_namespace(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("source_system", "name", "description"),
                         required=("source_system", "name"))
        _check_str(values["source_system"], "source_system", 64)
        _check_str(values["name"], "name", 64)

        def operation(db):
            ns_id = insert(db, actor, "source_namespaces", {
                "source_system": values["source_system"],
                "name": values["name"],
                "description": values.get("description"),
                "status": "ACTIVE",
                "registered_by": actor.user_id,
            })
            audit106(db, actor, "g106.namespaces.create",
                     "source_namespaces", ns_id,
                     ref=f"{values['source_system']}:{values['name']}")
            return present(get(db, "source_namespaces", ns_id))
        return write(operation)

    @router.post("/source-namespaces/{ns_id}/retire",
                 dependencies=[Depends(executive)])
    def retire_namespace(ns_id: int, actor=Depends(require_actor)):
        def operation(db):
            ns = get(db, "source_namespaces", ns_id, lock=True)
            if ns["status"] != "ACTIVE":
                conflict("E-TRANSITION: RETIRED 化できるのは ACTIVE のみです")
            update(db, actor, "source_namespaces", ns, {"status": "RETIRED"})
            audit106(db, actor, "g106.namespaces.retire",
                     "source_namespaces", ns_id)
            return present(get(db, "source_namespaces", ns_id))
        return write(operation)

    @router.get("/source-namespaces/{ns_id}",
                dependencies=[Depends(g106_read)])
    def get_namespace(ns_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(get(db, "source_namespaces", ns_id))
        return write(operation)

    # -- jobs (spec 2.1 / 2.3) -------------------------------------------
    @router.post("/jobs", status_code=201, dependencies=[Depends(g106_write)])
    def create_job(payload: dict, actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("job_code", "plan_id", "track", "source_system",
             "source_namespace", "source_description", "cutoff_date",
             "first_open_month", "template_code", "template_version",
             "mapping_profile_id", "mapping_version", "file_set",
             "declared_totals", "origin_job_id"),
            required=("job_code", "plan_id", "track", "source_system",
                      "source_namespace", "source_description",
                      "template_code", "template_version", "file_set"))
        _check_str(values["job_code"], "job_code", 32)
        if values["track"] not in ("MASTER", "OPENING"):
            invalid("track は MASTER / OPENING のいずれかです")
        if not _is_int(values["plan_id"]):
            invalid("plan_id は整数で指定してください")
        if not _is_int(values["template_version"]):
            invalid("template_version は整数で指定してください")
        if not isinstance(values["file_set"], (dict, list)):
            invalid("file_set は JSON で指定してください")

        def operation(db):
            plan = db.execute(
                "SELECT * FROM onboarding_plans WHERE tenant_id=? AND id=?",
                (TENANT_ID, values["plan_id"])).fetchone()
            if plan is None:
                raise HTTPException(
                    422, "E-JOB-PLAN-MISSING: plan_id の計画が存在しません")
            ns = db.execute(
                """SELECT * FROM source_namespaces
                   WHERE tenant_id=? AND source_system=? AND name=?""",
                (TENANT_ID, values["source_system"],
                 values["source_namespace"])).fetchone()
            if ns is None:
                raise HTTPException(
                    422, "E-NS-UNREGISTERED: 命名空間が登記されていません")
            if ns["status"] != "ACTIVE":
                raise HTTPException(
                    422, "E-NS-RETIRED: RETIRED の命名空間は使用できません")
            if values["track"] == "OPENING":
                cutoff = values.get("cutoff_date")
                first_month = values.get("first_open_month")
                if not cutoff or not first_month:
                    raise HTTPException(
                        422, "E-JOB-OPENING-DATES: OPENING 轨は cutoff_date / "
                             "first_open_month が必須です")
                if (str(cutoff)[:10] != str(plan["cutoff_date"])[:10]
                        or str(first_month)[:10]
                        != str(plan["first_open_month"])[:10]):
                    raise HTTPException(
                        422, "E-JOB-OPENING-DATES: OPENING の日付が計画と"
                             "一致しません")
            job_id = insert(db, actor, "onboarding_import_jobs", {
                "job_code": values["job_code"],
                "plan_id": values["plan_id"],
                "track": values["track"],
                "source_system": values["source_system"],
                "source_namespace": values["source_namespace"],
                "source_description": values["source_description"],
                "cutoff_date": (str(values["cutoff_date"])[:10]
                                if values.get("cutoff_date") else None),
                "first_open_month": (str(values["first_open_month"])[:10]
                                     if values.get("first_open_month")
                                     else None),
                "template_code": values["template_code"],
                "template_version": values["template_version"],
                "mapping_profile_id": values.get("mapping_profile_id"),
                "mapping_version": values.get("mapping_version"),
                "status": "RECEIVED",
                "file_set": _canonical(values["file_set"]),
                "declared_totals": (_canonical(values["declared_totals"])
                                    if values.get("declared_totals")
                                    is not None else None),
                "origin_job_id": values.get("origin_job_id"),
                "requested_by": actor.user_id,
            })
            audit106(db, actor, "g106.jobs.create",
                     "onboarding_import_jobs", job_id,
                     ref=values["job_code"])
            return present(get(db, "onboarding_import_jobs", job_id))
        return write(operation)

    @router.get("/jobs/{job_id}", dependencies=[Depends(g106_read)])
    def get_job(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(job_or_404(db, job_id))
        return write(operation)

    @router.post("/jobs/{job_id}/transition",
                 dependencies=[Depends(g106_write)])
    def transition_job_endpoint(job_id: int, payload: dict,
                                actor=Depends(require_actor)):
        values = body_of(payload, ("to_status", "reversal_completed"),
                         required=("to_status",))
        to_status = values["to_status"]
        if to_status not in JOB_STATUSES:
            invalid("to_status が正しくありません")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            from_status = job["status"]
            if to_status == "POSTED":
                conflict("E-POST-DIRECT: POSTED は落位事務／結果確認協議"
                         "でのみ成立します")
            if to_status == "POSTING":
                conflict("E-POST-VIA-EXECUTE: POSTING へは execute-posting "
                         "経由でのみ遷移します")
            if from_status == "POSTING":
                # F-B1-1: POSTING is driven only by the posting
                # transaction / the section 2.4 protocol (both call
                # transition_job directly); the generic endpoint
                # refuses every other transition out of POSTING.
                conflict("E-POST-VIA-PROTOCOL: POSTING からの遷移は"
                         "落位事務／結果確認協議でのみ成立します")
            if to_status not in JOB_EDGES.get(from_status, set()):
                conflict(f"E-TRANSITION: {from_status} -> {to_status} "
                         "は許可されていません")
            extra = {}
            note = None
            if to_status == "APPROVAL_PENDING":
                # The approval package is bound at submission time so a
                # later input change can expire it (spec 9.2 calibre).
                extra["approval_package_hash"] = compute_input_hash(db, job)
            elif to_status == "APPROVED" and from_status == "APPROVAL_PENDING":
                if compute_input_hash(db, job) != job["approval_package_hash"]:
                    # Committed expiry (returned as a decision, raised
                    # by the caller after write() commits).
                    transition_job(db, actor, job, "APPROVAL_EXPIRED",
                                   note="input changed while pending")
                    return {"expired": True}
            elif to_status == "APPROVED" and from_status == "POST_FAILED":
                if compute_input_hash(db, job) != job["approval_package_hash"]:
                    transition_job(db, actor, job, "APPROVAL_EXPIRED",
                                   note="input changed after POST_FAILED")
                    return present(job_or_404(db, job_id))
                note = "retry approved with unchanged input"
            elif to_status == "APPROVAL_EXPIRED":
                if compute_input_hash(db, job) == job["approval_package_hash"]:
                    conflict("E-NOT-EXPIRED: 入力は承認包と一致しています")
            elif to_status == "REVERSED":
                if values.get("reversal_completed") is not True:
                    conflict("E-REVERSAL-GUARD: REVERSED は §9.5/§9.6 の"
                             "完了手続 guard が必要です")
            if extra:
                update(db, actor, "onboarding_import_jobs", job, extra)
                job.update(extra)
                job["version"] += 1
            transition_job(db, actor, job, to_status, note=note)
            return present(job_or_404(db, job_id))
        outcome = write(operation)
        if isinstance(outcome, dict) and outcome.get("expired"):
            raise HTTPException(
                409, "E-APPROVAL-EXPIRED: 承認申請後に入力が変更されました")
        return outcome

    # -- staging rows (spec 2.2) ------------------------------------------
    @router.post("/jobs/{job_id}/staging-rows", status_code=201,
                 dependencies=[Depends(g106_write)])
    def add_staging_row(job_id: int, payload: dict,
                        actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("file_seq", "sheet_kind", "row_no", "source_record_key",
             "object_category", "raw_payload", "normalized_payload",
             "candidate_flag", "row_status", "disposition",
             "superseded_by_row_id", "target_entity_type",
             "target_entity_id", "error_refs"),
            required=("file_seq", "sheet_kind", "row_no",
                      "source_record_key", "raw_payload"))
        for field in ("file_seq", "row_no"):
            if not _is_int(values[field]):
                invalid(f"{field} は整数で指定してください")
        _check_str(values["sheet_kind"], "sheet_kind", 32)
        _check_str(values["source_record_key"], "source_record_key", 191)
        normalized = values.get("normalized_payload")
        if normalized is None:
            normalized = values["raw_payload"]

        def operation(db):
            job_or_404(db, job_id, lock=True)
            row_id = insert(db, actor, "import_staging_rows", {
                "job_id": job_id,
                "file_seq": values["file_seq"],
                "sheet_kind": values["sheet_kind"],
                "row_no": values["row_no"],
                "source_record_key": values["source_record_key"],
                "object_category": values.get("object_category"),
                "raw_payload": _canonical(values["raw_payload"]),
                "normalized_payload": _canonical(normalized),
                "payload_hash": _payload_hash(normalized),
                "row_status": values.get("row_status") or "RECEIVED",
                "disposition": values.get("disposition"),
                "candidate_flag": 1 if values.get("candidate_flag") else 0,
                "superseded_by_row_id": values.get("superseded_by_row_id"),
                "target_entity_type": values.get("target_entity_type"),
                "target_entity_id": values.get("target_entity_id"),
                "error_refs": (_canonical(values["error_refs"])
                               if values.get("error_refs") is not None
                               else None),
            })
            audit106(db, actor, "g106.staging_rows.create",
                     "import_staging_rows", row_id, ref=f"job:{job_id}")
            return present(get(db, "import_staging_rows", row_id))
        return write(operation)

    @router.post("/jobs/{job_id}/staging-rows/{row_id}/revise",
                 dependencies=[Depends(g106_write)])
    def revise_staging_row(job_id: int, row_id: int, payload: dict,
                           actor=Depends(require_actor)):
        values = body_of(payload, ("normalized_payload", "raw_payload"))
        if "normalized_payload" not in values and "raw_payload" not in values:
            invalid("normalized_payload / raw_payload のいずれかが必要です")

        def operation(db):
            job_or_404(db, job_id, lock=True)
            row = db.execute(
                """SELECT * FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND id=? FOR UPDATE""",
                (TENANT_ID, job_id, row_id)).fetchone()
            if row is None:
                raise HTTPException(404, "対象データが見つかりません")
            changes = {}
            normalized = _loads(row["normalized_payload"])
            if "raw_payload" in values:
                changes["raw_payload"] = _canonical(values["raw_payload"])
            if "normalized_payload" in values:
                normalized = values["normalized_payload"]
                changes["normalized_payload"] = _canonical(normalized)
            elif "raw_payload" in values:
                normalized = values["raw_payload"]
                changes["normalized_payload"] = _canonical(normalized)
            changes["payload_hash"] = _payload_hash(normalized)
            update(db, actor, "import_staging_rows", row, changes)
            audit106(db, actor, "g106.staging_rows.revise",
                     "import_staging_rows", row_id, ref=f"job:{job_id}")
            return present(get(db, "import_staging_rows", row_id))
        return write(operation)

    @router.get("/jobs/{job_id}/staging-rows",
                dependencies=[Depends(g106_read)])
    def list_staging_rows(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job_or_404(db, job_id)
            rows = db.execute(
                """SELECT * FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? ORDER BY id""",
                (TENANT_ID, job_id)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- job_executions (spec 1.3) -----------------------------------------
    def attempts_of(db, idempotency_key, *, lock=False):
        return db.execute(
            """SELECT * FROM job_executions
               WHERE tenant_id=? AND idempotency_key=? ORDER BY attempt_no"""
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, idempotency_key)).fetchall()

    def create_attempt(db, actor, *, job_kind, job_ref, idempotency_key,
                       posting_generation=None):
        attempts = attempts_of(db, idempotency_key, lock=True)
        attempt_no = (attempts[-1]["attempt_no"] + 1) if attempts else 1
        exec_id = insert_append(db, actor, "job_executions", {
            "execution_id": str(uuid.uuid4()),
            "job_kind": job_kind,
            "job_ref": job_ref,
            "idempotency_key": idempotency_key,
            "attempt_no": attempt_no,
            "status": "RUNNING",
            "progress_done": 0,
            "progress_total": 0,
            "started_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S.%f"),
            "posting_generation": posting_generation,
            "worker_connection_id": db.execute(
                "SELECT CONNECTION_ID() AS cid").fetchone()["cid"],
        })
        return get(db, "job_executions", exec_id)

    @router.post("/executions/acquire", dependencies=[Depends(g106_write)])
    def acquire_execution(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("job_kind", "job_ref", "idempotency_key"),
                         required=("job_kind", "job_ref", "idempotency_key"))
        _check_str(values["idempotency_key"], "idempotency_key", 191)

        def operation(db):
            attempts = attempts_of(db, values["idempotency_key"], lock=True)
            if attempts:
                latest = attempts[-1]
                if latest["status"] in ("QUEUED", "RUNNING", "SUCCEEDED"):
                    # Duplicate trigger: the existing logical execution
                    # is returned; no new logical execution / attempt.
                    return {"created": False,
                            "execution": present(latest)}
            attempt = create_attempt(
                db, actor, job_kind=values["job_kind"],
                job_ref=values["job_ref"],
                idempotency_key=values["idempotency_key"])
            audit106(db, actor, "g106.executions.acquire",
                     "job_executions", attempt["id"],
                     ref=values["idempotency_key"])
            return {"created": True, "execution": present(attempt)}
        return write(operation)

    @router.post("/executions/sweep-stale",
                 dependencies=[Depends(g106_write)])
    def sweep_stale(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM job_executions
                   WHERE tenant_id=? AND status='RUNNING'
                     AND started_at < UTC_TIMESTAMP() - INTERVAL ? SECOND
                   FOR UPDATE""",
                (TENANT_ID, STALE_RUNNING_THRESHOLD_SECONDS)).fetchall()
            swept = []
            for row in rows:
                update(db, actor, "job_executions", row, {
                    "status": "UNKNOWN",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": "STALE_RUNNING_SWEPT_TO_UNKNOWN",
                })
                audit106(db, actor, "g106.executions.stale_unknown",
                         "job_executions", row["id"],
                         ref=row["idempotency_key"])
                swept.append(row["id"])
            return {"swept": swept, "count": len(swept)}
        return write(operation)

    @router.post("/executions/{exec_row_id}/finish",
                 dependencies=[Depends(g106_write)])
    def finish_execution(exec_row_id: int, payload: dict,
                         actor=Depends(require_actor)):
        values = body_of(payload, ("status",), required=("status",))
        if values["status"] not in EXECUTION_FINAL_STATES:
            invalid("status が正しくありません")

        def operation(db):
            row = get(db, "job_executions", exec_row_id, lock=True)
            if row["status"] in EXECUTION_FINAL_STATES:
                conflict("E-TRANSITION: 終了済みの attempt は変更できません")
            update(db, actor, "job_executions", row, {
                "status": values["status"],
                "finished_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
            audit106(db, actor, "g106.executions.finish",
                     "job_executions", exec_row_id, ref=values["status"])
            return present(get(db, "job_executions", exec_row_id))
        return write(operation)

    # -- registry (spec 2.5) ------------------------------------------------
    def current_root_hash(db, root):
        row = db.execute(
            """SELECT after_payload_hash FROM master_source_corrections
               WHERE tenant_id=? AND root_registry_id=?
               ORDER BY correction_seq DESC LIMIT 1""",
            (TENANT_ID, root["id"])).fetchone()
        return row["after_payload_hash"] if row else root["initial_payload_hash"]

    def append_correction(db, actor, root, *, kind, after_hash, job_id):
        seq_row = db.execute(
            """SELECT COALESCE(MAX(correction_seq), 0) AS max_seq
               FROM master_source_corrections
               WHERE tenant_id=? AND root_registry_id=? FOR UPDATE""",
            (TENANT_ID, root["id"])).fetchone()
        corr_id = insert_append(db, actor, "master_source_corrections", {
            "root_registry_id": root["id"],
            "correction_seq": int(seq_row["max_seq"]) + 1,
            "kind": kind,
            "before_payload_hash": current_root_hash(db, root),
            "after_payload_hash": after_hash,
            "job_id": job_id,
        })
        audit106(db, actor, "g106.registry.correction",
                 "master_source_registry", root["id"], ref=kind)
        return corr_id

    @router.get("/registry/roots/{root_id}", dependencies=[Depends(g106_read)])
    def get_root(root_id: int, actor=Depends(require_actor)):
        def operation(db):
            root = get(db, "master_source_registry", root_id)
            corrections = db.execute(
                """SELECT * FROM master_source_corrections
                   WHERE tenant_id=? AND root_registry_id=?
                   ORDER BY correction_seq""",
                (TENANT_ID, root_id)).fetchall()
            out = present(root)
            out["current_payload_hash"] = current_root_hash(db, root)
            out["corrections"] = [present(c) for c in corrections]
            return out
        return write(operation)

    @router.post("/registry/roots/{root_id}/corrections",
                 dependencies=[Depends(g106_write)])
    def add_correction(root_id: int, payload: dict,
                       actor=Depends(require_actor)):
        values = body_of(payload, ("kind", "after_payload_hash", "job_id"),
                         required=("after_payload_hash", "job_id"))
        kind = values.get("kind") or "CORRECTION"
        if kind not in ("CORRECTION", "RESTORE"):
            invalid("kind が正しくありません")
        _check_str(values["after_payload_hash"], "after_payload_hash", 64)

        def operation(db):
            root = get(db, "master_source_registry", root_id, lock=True)
            corr_id = append_correction(
                db, actor, root, kind=kind,
                after_hash=values["after_payload_hash"],
                job_id=values["job_id"])
            return present(get(db, "master_source_corrections", corr_id))
        return write(operation)

    @router.post("/registry/roots/{root_id}/revoke",
                 dependencies=[Depends(executive)])
    def revoke_root(root_id: int, actor=Depends(require_actor)):
        def operation(db):
            root = get(db, "master_source_registry", root_id, lock=True)
            if root["status"] != "ACTIVE":
                conflict("E-TRANSITION: REVOKED 化できるのは ACTIVE のみです")
            update(db, actor, "master_source_registry", root,
                   {"status": "REVOKED"})
            audit106(db, actor, "g106.registry.revoke",
                     "master_source_registry", root_id)
            return present(get(db, "master_source_registry", root_id))
        return write(operation)

    # -- B2: file intake, normalisation, validation, posting support --
    # (spec sections 3 / 4 / 5; see the B2 build brief)

    def record_import_error(db, actor, job_id, row_id, code, severity,
                            message, detail=None):
        return insert_append(db, actor, "import_errors", {
            "job_id": job_id,
            "staging_row_id": row_id,
            "error_code": code,
            "severity": severity,
            "message": message,
            "detail": _canonical(detail) if detail is not None else None,
        })

    def find_root(db, source_identity_key):
        return db.execute(
            """SELECT * FROM master_source_registry
               WHERE tenant_id=? AND source_identity_key=?""",
            (TENANT_ID, source_identity_key)).fetchone()

    def job_identity_key(job, row):
        return (f"{job['source_system']}:{job['source_namespace']}:"
                f"{row['object_category']}:{row['source_record_key']}")

    NATIVE_PREFIX = "SUMAIBOARD:NATIVE:"

    def parse_native_key(value):
        """'SUMAIBOARD:NATIVE:{category}:{entity_code}' -> (category,
        entity_code) or None. The entity_code itself may contain ':'
        (UNIT uses '{building_code}:{unit_number}')."""
        if not isinstance(value, str) or not value.startswith(NATIVE_PREFIX):
            return None
        rest = value[len(NATIVE_PREFIX):]
        category, _, code = rest.partition(":")
        if category not in ("BUILDING", "PARTY", "UNIT", "SHARE") \
                or not code:
            return None
        return category, code

    def resolve_entity_by_code(db, category, code):
        if category == "BUILDING":
            row = db.execute(
                """SELECT id FROM buildings
                   WHERE tenant_id=? AND building_code=?""",
                (TENANT_ID, code)).fetchone()
            return ("BUILDING", row["id"]) if row else None
        if category == "PARTY":
            row = db.execute(
                """SELECT id FROM parties
                   WHERE tenant_id=? AND party_code=?""",
                (TENANT_ID, code)).fetchone()
            return ("PARTY", row["id"]) if row else None
        if category == "UNIT":
            building_code, _, unit_number = str(code).partition(":")
            row = db.execute(
                """SELECT u.id AS id FROM units u
                   JOIN buildings b ON b.tenant_id=u.tenant_id
                     AND b.id=u.building_id
                   WHERE u.tenant_id=? AND b.building_code=?
                     AND u.unit_number=?""",
                (TENANT_ID, building_code, unit_number)).fetchone()
            return ("UNIT", row["id"]) if row else None
        return None

    def resolve_ref_entity(db, job, category, key):
        """Resolve a reference used inside a job (a source record key
        of a sibling staging row, a native identity key, a registry
        root, or a plain entity code) to (entity_type, entity_id)."""
        if key is None:
            return None
        key = str(key)
        native = parse_native_key(key)
        if native is not None:
            return resolve_entity_by_code(db, native[0], native[1])
        row = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? AND source_record_key=?
                 AND object_category=? ORDER BY id LIMIT 1""",
            (TENANT_ID, job["id"], key, category)).fetchone()
        if row is not None and row["target_entity_id"] is not None:
            return row["target_entity_type"], int(row["target_entity_id"])
        root = find_root(db, f"{job['source_system']}:"
                             f"{job['source_namespace']}:{category}:{key}")
        if root is not None:
            return root["target_entity_type"], int(root["target_entity_id"])
        return resolve_entity_by_code(db, category, key)

    # ---- normalisation (spec 3.6) ------------------------------------
    _FW_TABLE = {}
    for _i in range(0x21, 0x7F):
        _FW_TABLE[0xFF01 + _i - 0x21] = _i
    _FW_TABLE[0x3000] = 0x20

    def fw2hw(text):
        return str(text).translate(_FW_TABLE)

    def _cell_value(raw):
        """Unwrap a raw cell: returns (value, formula, cached)."""
        if isinstance(raw, dict) and "formula" in raw:
            return None, raw.get("formula"), raw.get("cached")
        return raw, None, None

    def norm_str_id(value):
        if value is None:
            return None
        text = fw2hw(str(value)).strip()
        return text if text != "" else None

    def norm_str(value):
        if value is None:
            return None
        text = str(value).strip()
        return text if text != "" else None

    def norm_number(value, *, decimal_ok=False):
        """Returns (number, error_code). Empty is (None, None): an
        empty cell is NULL, never 0 (spec 3.6)."""
        if value is None:
            return None, None
        if isinstance(value, bool):
            return None, "E-TYPE"
        if isinstance(value, (int, float)):
            number = value
        elif isinstance(value, str):
            text = fw2hw(value).strip()
            if text == "":
                return None, None
            if text.startswith("(") and text.endswith(")") \
                    or text.startswith("（"):
                return None, "E-TYPE"
            text = text.replace(",", "").replace("，", "")
            text = text.replace("¥", "").replace("￥", "")
            text = text.replace("円", "").strip()
            if not re.fullmatch(r"-?\d+(\.\d+)?", text or ""):
                return None, "E-TYPE"
            number = float(text) if "." in text else int(text)
        else:
            return None, "E-TYPE"
        if decimal_ok:
            return float(number), None
        if isinstance(number, float):
            if not number.is_integer():
                return None, "E-TYPE"
            number = int(number)
        return number, None

    def norm_date(value, datemode=0):
        """Returns ('YYYY-MM-DD', error_code). Excel serials honour
        the workbook date system; strings accept only YYYY-MM-DD /
        YYYY/MM/DD (wareki etc. are E-TYPE, spec 3.6)."""
        if value is None:
            return None, None
        if isinstance(value, datetime):
            return value.date().isoformat(), None
        if isinstance(value, date):
            return value.isoformat(), None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            base = date(1904, 1, 1) if datemode else date(1899, 12, 30)
            try:
                return (base + timedelta(days=int(value))).isoformat(), None
            except (OverflowError, ValueError):
                return None, "E-TYPE"
        if isinstance(value, str):
            text = fw2hw(value).strip()
            if text == "":
                return None, None
            match = re.fullmatch(r"(\d{4})[-/](\d{2})[-/](\d{2})", text)
            if not match:
                return None, "E-TYPE"
            try:
                return date(int(match.group(1)), int(match.group(2)),
                            int(match.group(3))).isoformat(), None
            except ValueError:
                return None, "E-TYPE"
        return None, "E-TYPE"

    def norm_month(value, datemode=0):
        if isinstance(value, str):
            match = re.fullmatch(r"(\d{4})[-/](\d{2})",
                                 fw2hw(value).strip())
            if match:
                try:
                    return date(int(match.group(1)),
                                int(match.group(2)), 1).isoformat(), None
                except ValueError:
                    return None, "E-TYPE"
        result, error = norm_date(value, datemode)
        if error or result is None:
            return result, error
        return result[:8] + "01", None

    def norm_enum(value, field, dictionary):
        if value is None:
            return None, None
        text = fw2hw(str(value)).strip()
        if text == "":
            return None, None
        domain = (dictionary or {}).get(field)
        if not domain:
            return text, None
        if text in domain:
            return text, None
        for code, label in domain.items():
            if str(label) == text:
                return code, None
        return None, "E-DOMAIN"

    def norm_phone(value):
        if value is None:
            return None, None
        text = fw2hw(str(value)).replace(" ", "").replace("　", "")
        if text == "":
            return None, None
        if not re.fullmatch(r"\+?[\d\-]+", text):
            return None, "E-TYPE"
        digits = text.replace("-", "").replace("+", "")
        if not (7 <= len(digits) <= 15):
            return None, "E-TYPE"
        return text, None

    def norm_email(value):
        if value is None:
            return None, None
        text = fw2hw(str(value)).strip()
        if text == "":
            return None, None
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text):
            return None, "E-TYPE"
        return text, None

    # (kind, required, key_field) per target field; kind is a
    # normaliser name or 'enum:<dictionary field>'.
    FIELD_SPECS = {
        "BUILDING": {
            "building_code": ("str_id", True, True),
            "building_name": ("str", True, False),
            "postal_code": ("str", False, False),
            "address": ("str", True, False),
            "building_type": ("enum:building_type", True, True),
            "structure_type": ("enum:structure_type", False, True),
            "construction_month": ("month", False, True),
            "floor_count": ("int", False, False),
            "management_start_date": ("date", False, True),
            "branch_code": ("str_id", False, True),
            "notes": ("str", False, False),
        },
        "PARTY": {
            "party_code": ("str_id", True, True),
            "party_type": ("enum:party_type", True, True),
            "display_name": ("str", True, False),
            "name_kana": ("str", False, False),
            "postal_code": ("str", False, False),
            "address": ("str", False, False),
            "phone": ("phone", False, True),
            "email": ("email", False, True),
            "contact_person": ("str", False, False),
            "representative_name": ("str", False, False),
            "invoice_registrant_number": ("str_id", False, True),
            "remittance_account_holder": ("str", False, False),
            "remittance_destination_ref": ("str_id", False, False),
            "notes": ("str", False, False),
        },
        "UNIT": {
            "building_key": ("str_id", True, True),
            "unit_number": ("str_id", True, True),
            "owner_key": ("str_id", True, True),
            "floor_number": ("int", False, False),
            "floor_area": ("decimal", False, False),
            "layout_type": ("enum:layout_type", False, True),
            "advertised_rent": ("money", True, True),
            "advertised_common_fee": ("money", False, True),
            "notes": ("str", False, False),
        },
        "SHARE": {
            "unit_key": ("str_id", True, True),
            "party_key": ("str_id", True, True),
            "share_numerator": ("int", True, True),
            "share_denominator": ("int", True, True),
            "valid_from": ("date", True, True),
            "valid_to": ("date", False, True),
            "acquisition_reason": ("enum:acquisition_reason", True, True),
            "notes": ("str", False, False),
        },
    }

    STANDARD_COLUMNS = {
        "M1": {"物件キー": "__key__", "物件コード": "building_code",
               "物件名": "building_name", "郵便番号": "postal_code",
               "住所": "address", "建物種別": "building_type",
               "構造": "structure_type", "建築年月": "construction_month",
               "階数": "floor_count", "管理開始日": "management_start_date",
               "営業所コード": "branch_code", "備考": "notes"},
        "M3": {"当事者キー": "__key__", "当事者コード": "party_code",
               "区分": "party_type", "氏名／法人名": "display_name",
               "フリガナ": "name_kana", "郵便番号": "postal_code",
               "住所": "address", "電話": "phone", "メール": "email",
               "担当者名": "contact_person", "代表者名": "representative_name",
               "登録番号": "invoice_registrant_number",
               "送金先口座名義": "remittance_account_holder",
               "送金先参照": "remittance_destination_ref", "備考": "notes"},
        "M2": {"部屋キー": "__key__", "物件キー": "building_key",
               "部屋番号": "unit_number", "所有者キー": "owner_key",
               "階": "floor_number", "専有面積": "floor_area",
               "間取り": "layout_type", "募集賃料": "advertised_rent",
               "募集共益費": "advertised_common_fee", "備考": "notes"},
        "M4": {"持分キー": "__key__", "部屋キー": "unit_key",
               "所有者キー": "party_key", "持分分子": "share_numerator",
               "持分分母": "share_denominator", "効力開始日": "valid_from",
               "効力終了日": "valid_to", "取得事由": "acquisition_reason",
               "備考": "notes"},
    }
    KEY_COLUMNS = {"M1": "物件キー", "M3": "当事者キー",
                   "M2": "部屋キー", "M4": "持分キー"}
    KIND_CATEGORY = {"M1": "BUILDING", "M3": "PARTY",
                     "M2": "UNIT", "M4": "SHARE"}
    STATE_COLUMNS = ("管理状態", "占有状態",
                     "management_status", "occupancy_status")

    def normalize_row(category, raw_by_field, dictionary, datemode=0):
        """raw_by_field: {target_field: raw cell value}. Returns
        (normalized, errors, warnings) where errors/warnings are
        (code, field, message) tuples."""
        specs = FIELD_SPECS[category]
        normalized = {}
        errors = []
        warnings = []
        for field, (kind, _required, is_key) in specs.items():
            raw = raw_by_field.get(field)
            value, formula, cached = _cell_value(raw)
            if formula is not None:
                if is_key:
                    errors.append(("E-FORMULA-KEY", field,
                                   "关键字段の公式は受付できません"))
                    normalized[field] = None
                    continue
                if cached is None:
                    errors.append(("E-TYPE", field,
                                   "公式の缓存値がありません"))
                    normalized[field] = None
                    continue
                warnings.append(("W-FORMULA", field,
                                 "非关键字段の公式は缓存値を採用しました"))
                value = cached
            if kind == "str_id":
                result, error = norm_str_id(value), None
            elif kind == "str":
                result, error = norm_str(value), None
            elif kind in ("int", "money"):
                result, error = norm_number(value)
            elif kind == "decimal":
                result, error = norm_number(value, decimal_ok=True)
            elif kind == "date":
                result, error = norm_date(value, datemode)
            elif kind == "month":
                result, error = norm_month(value, datemode)
            elif kind == "phone":
                result, error = norm_phone(value)
            elif kind == "email":
                result, error = norm_email(value)
            elif kind.startswith("enum:"):
                result, error = norm_enum(value, kind[5:], dictionary)
            else:  # pragma: no cover
                result, error = value, None
            if error:
                errors.append((error, field,
                               f"{field} の形式が正しくありません"))
                result = None
            normalized[field] = result
        return normalized, errors, warnings

    # ---- field validation (spec sections 4 / 5.1) ---------------------
    def field_validate(category, normalized):
        errors = []
        specs = FIELD_SPECS[category]
        for field, (_kind, required, _key) in specs.items():
            if required and normalized.get(field) is None:
                errors.append(("E-VALUE", field, f"{field} は必須です"))
        postal = normalized.get("postal_code")
        if postal is not None and not re.fullmatch(
                r"\d{3}-\d{4}|\d{7}", str(postal)):
            errors.append(("E-VALUE", "postal_code",
                           "郵便番号の形式が正しくありません"))
        if category == "BUILDING":
            floor_count = normalized.get("floor_count")
            if floor_count is not None and not (1 <= floor_count <= 200):
                errors.append(("E-VALUE", "floor_count",
                               "階数は 1–200 です"))
        if category == "PARTY":
            invoice = normalized.get("invoice_registrant_number")
            if invoice is not None and not re.fullmatch(
                    r"T\d{13}", str(invoice)):
                errors.append(("E-VALUE", "invoice_registrant_number",
                               "登録番号は T＋13 桁数字です"))
        if category == "UNIT":
            floor_number = normalized.get("floor_number")
            if floor_number is not None and not (-5 <= floor_number <= 200):
                errors.append(("E-VALUE", "floor_number",
                               "階は −5–200 です"))
            floor_area = normalized.get("floor_area")
            if floor_area is not None and floor_area <= 0:
                errors.append(("E-VALUE", "floor_area",
                               "専有面積は正数です"))
            for field in ("advertised_rent", "advertised_common_fee"):
                amount = normalized.get(field)
                if amount is not None and amount < 0:
                    errors.append(("E-VALUE", field,
                                   f"{field} は 0 以上です"))
        if category == "SHARE":
            numerator = normalized.get("share_numerator")
            denominator = normalized.get("share_denominator")
            if numerator is not None and numerator <= 0:
                errors.append(("E-VALUE", "share_numerator",
                               "持分分子は正数です"))
            if denominator is not None and denominator <= 0:
                errors.append(("E-VALUE", "share_denominator",
                               "持分分母は正数です"))
            valid_from = normalized.get("valid_from")
            valid_to = normalized.get("valid_to")
            if valid_from and valid_to and valid_to <= valid_from:
                errors.append(("E-VALUE", "valid_to",
                               "効力終了日は開始日より後です"))
        return errors

    # ---- share merged-set validation (spec 5.1) -----------------------
    def _share_segments(entries):
        """entries: [{party, num, den, from(date), to(date|None), ref}].
        Returns (overlaps, segments): overlaps are (ref_a, ref_b) pairs
        of the same party with intersecting periods; segments are
        (start, end|None, {party: Fraction}, [refs]) over the union
        timeline cut at every share boundary."""
        overlaps = []
        for i, first in enumerate(entries):
            for second in entries[i + 1:]:
                if first["party"] != second["party"]:
                    continue
                first_end = first["to"] or date(9999, 12, 31)
                second_end = second["to"] or date(9999, 12, 31)
                if first["from"] < second_end and second["from"] < first_end:
                    overlaps.append((first["ref"], second["ref"]))
        boundaries = sorted(
            {e["from"] for e in entries}
            | {e["to"] for e in entries if e["to"] is not None})
        segments = []
        for idx, start in enumerate(boundaries):
            end = boundaries[idx + 1] if idx + 1 < len(boundaries) else None
            holders = {}
            refs = []
            for entry in entries:
                entry_end = entry["to"] or date(9999, 12, 31)
                probe_end = end or date(9999, 12, 31)
                if entry["from"] <= start and entry_end >= probe_end \
                        and entry["from"] < probe_end:
                    holders[entry["party"]] = holders.get(
                        entry["party"], Fraction(0)) + Fraction(
                            entry["num"], entry["den"])
                    refs.append(entry["ref"])
            if refs:
                segments.append((start, end, holders, refs))
        return overlaps, segments

    # ---- share gate predicate (spec 5.3, IM-E06) ----------------------
    def share_gate_violations(db, tenant_id, unit_id, start_date,
                              end_date):
        """Every shared interval (a period in which more than one
        party holds rights in the unit) intersecting the target
        period. The target period is converted to the half-open
        [start_date, end_date + 1 day); end_date None means
        [start_date, infinity). The target is never truncated by any
        plan period (spec 5.3 / M-024)."""
        target_start = start_date
        target_end = (end_date + timedelta(days=1)) if end_date else None
        shares = db.execute(
            """SELECT * FROM ownership_shares
               WHERE tenant_id=? AND unit_id=? ORDER BY valid_from, id""",
            (tenant_id, unit_id)).fetchall()
        entries = [{
            "party": row["party_id"], "num": row["share_numerator"],
            "den": row["share_denominator"], "from": row["valid_from"],
            "to": row["valid_to"], "ref": row["id"],
        } for row in shares]
        if not entries:
            return []
        _overlaps, segments = _share_segments(entries)
        violations = []
        for seg_start, seg_end, holders, _refs in segments:
            if len(holders) < 2:
                continue
            seg_end_open = seg_end or date(9999, 12, 31)
            if seg_start >= (target_end or date(9999, 12, 31)) \
                    or seg_end_open <= target_start:
                continue
            violations.append({
                "party_ids": sorted(holders.keys()),
                "from": seg_start.isoformat(),
                "to": (seg_end - timedelta(days=1)).isoformat()
                      if seg_end else None,
            })
        return violations

    # ---- unit mirror derivation (spec 5.2) -----------------------------
    def derive_unit_mirror(db, actor, unit_id):
        """EXPLICIT switch + owner mirror: the representative is the
        largest holder effective today (ties: registration order),
        following the existing G1-02 derivation convention. Returns
        the representative party id or None."""
        unit = get(db, "units", unit_id, lock=True)
        shares = db.execute(
            """SELECT * FROM ownership_shares
               WHERE tenant_id=? AND unit_id=? ORDER BY valid_from, id""",
            (TENANT_ID, unit_id)).fetchall()
        if not shares:
            return None
        changes = {}
        if unit["share_mode"] != "EXPLICIT":
            changes["share_mode"] = "EXPLICIT"
        today = date.today()
        effective = [s for s in shares
                     if s["valid_from"] <= today
                     and (s["valid_to"] is None or s["valid_to"] > today)]
        pool = effective
        if not pool:
            latest = max(s["valid_from"] for s in shares)
            pool = [s for s in shares if s["valid_from"] == latest]
        totals = {}
        first_seen = {}
        for share in pool:
            party = share["party_id"]
            totals[party] = totals.get(party, Fraction(0)) + Fraction(
                share["share_numerator"], share["share_denominator"])
            first_seen.setdefault(party, share["id"])
        representative = max(
            totals, key=lambda p: (totals[p], -first_seen[p]))
        if int(unit["owner_party_id"]) != int(representative):
            changes["owner_party_id"] = representative
        if changes:
            update(db, actor, "units", unit, changes)
        return representative

    # ---- entity creation for posting (spec 5.2) -------------------------
    def create_entity_for_row(db, actor, job, row, touched_units):
        payload = _loads(row["normalized_payload"]) or {}
        category = row["object_category"]
        if category == "BUILDING":
            branch_id = None
            branch = db.execute(
                """SELECT * FROM branches
                   WHERE tenant_id=? AND branch_code=?""",
                (TENANT_ID, payload.get("branch_code") or "MAIN")
            ).fetchone()
            if branch is not None:
                branch_id = branch["id"]
            new_id = insert(db, actor, "buildings", {
                "building_code": payload.get("building_code"),
                "building_name": payload.get("building_name"),
                "postal_code": payload.get("postal_code"),
                "address": payload.get("address"),
                "building_type": payload.get("building_type"),
                "structure_type": payload.get("structure_type"),
                "construction_month": payload.get("construction_month"),
                "floor_count": payload.get("floor_count"),
                "management_start_date":
                    payload.get("management_start_date"),
                "status": "ACTIVE",
                "notes": payload.get("notes"),
                "branch_id": branch_id,
            })
            return "BUILDING", new_id
        if category == "PARTY":
            new_id = insert(db, actor, "parties", {
                "party_code": payload.get("party_code"),
                "party_type": payload.get("party_type"),
                "display_name": payload.get("display_name"),
                "name_kana": payload.get("name_kana"),
                "postal_code": payload.get("postal_code"),
                "address": payload.get("address"),
                "phone": payload.get("phone"),
                "email": payload.get("email"),
                "contact_person": payload.get("contact_person"),
                "representative_name": payload.get("representative_name"),
                "invoice_registrant_number":
                    payload.get("invoice_registrant_number"),
                "remittance_account_holder":
                    payload.get("remittance_account_holder"),
                "remittance_destination_ref":
                    payload.get("remittance_destination_ref"),
                "status": "ACTIVE",
                "notes": payload.get("notes"),
            })
            return "PARTY", new_id
        if category == "UNIT":
            building = resolve_ref_entity(
                db, job, "BUILDING", payload.get("building_key"))
            owner = resolve_ref_entity(
                db, job, "PARTY", payload.get("owner_key"))
            if building is None or owner is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "部屋の物件／所有者を解決できません")
            new_id = insert(db, actor, "units", {
                "building_id": building[1],
                "unit_number": payload.get("unit_number"),
                "owner_party_id": owner[1],
                "floor_number": payload.get("floor_number"),
                "floor_area": payload.get("floor_area"),
                "layout_type": payload.get("layout_type"),
                "advertised_rent": payload.get("advertised_rent"),
                "advertised_common_fee":
                    payload.get("advertised_common_fee") or 0,
                "management_status": "MANAGED",
                "occupancy_status": "VACANT",
                "notes": payload.get("notes"),
            })
            return "UNIT", new_id
        if category == "SHARE":
            unit = resolve_ref_entity(
                db, job, "UNIT", payload.get("unit_key"))
            party = resolve_ref_entity(
                db, job, "PARTY", payload.get("party_key"))
            if unit is None or party is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "持分の部屋／所有者を解決できません")
            new_id = insert(db, actor, "ownership_shares", {
                "unit_id": unit[1],
                "party_id": party[1],
                "share_numerator": payload.get("share_numerator"),
                "share_denominator": payload.get("share_denominator"),
                "valid_from": payload.get("valid_from"),
                "valid_to": payload.get("valid_to"),
                "acquisition_reason": payload.get("acquisition_reason"),
                "notes": payload.get("notes"),
            })
            touched_units.add(unit[1])
            return "OWNERSHIP_SHARE", new_id
        raise _PostingFailure(
            "E-POST-TARGET", row["id"],
            f"object_category {category} の实体生成は未対応です")


    # ---- whole-job validation (spec sections 4 / 5.1 / 8.1) ------------
    def job_mapping(db, job, sheet_kind):
        """The column mapping bound to the job: the bound mapping
        profile version when bound, else the template standard
        columns for the sheet kind."""
        if job["mapping_profile_id"]:
            profile = db.execute(
                """SELECT * FROM mapping_profiles
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, job["mapping_profile_id"])).fetchone()
            if profile is not None:
                mapping = _loads(profile["mapping"]) or {}
                return {str(k): str(v) for k, v in mapping.items()}
        return dict(STANDARD_COLUMNS.get(sheet_kind, {}))

    def validate_job_rows(db, actor, job, template):
        """Recompute normalisation from raw_payload and run the full
        section 4 / 5.1 validation for every staging row of the job.
        Rewrites the rows' row-linked import_errors. Returns a
        summary dict. Runs inside the caller's transaction."""
        dictionary = _loads(template["dictionary"]) if template else None
        rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        db.execute(
            """DELETE FROM import_errors
               WHERE tenant_id=? AND job_id=? AND staging_row_id IS NOT NULL""",
            (TENANT_ID, job["id"]))
        outcomes = {}
        for row in rows:
            category = row["object_category"]
            raw = _loads(row["raw_payload"]) or {}
            mapping = job_mapping(db, job, row["sheet_kind"])
            raw_by_field = {}
            for source_col, value in raw.items():
                target = mapping.get(source_col, source_col)
                if target == "__key__" or target in STATE_COLUMNS \
                        or source_col in STATE_COLUMNS:
                    continue
                if target in FIELD_SPECS.get(category, {}):
                    raw_by_field[target] = value
            normalized, errors, warnings = normalize_row(
                category, raw_by_field, dictionary)
            errors = list(errors) + field_validate(category, normalized)
            if category == "SHARE":
                num = normalized.get("share_numerator")
                den = normalized.get("share_denominator")
                if num and den:
                    divisor = math.gcd(num, den)
                    normalized["share_numerator"] = num // divisor
                    normalized["share_denominator"] = den // divisor
            if category == "BUILDING":
                branch_code = normalized.get("branch_code")
                if branch_code is None:
                    normalized["branch_code"] = "MAIN"
                    warnings.append(("W-BRANCH-DEFAULT", "branch_code",
                                     "営業所コード缺省のため MAIN を"
                                     "適用しました"))
                else:
                    branch = db.execute(
                        """SELECT id FROM branches
                           WHERE tenant_id=? AND branch_code=?""",
                        (TENANT_ID, branch_code)).fetchone()
                    if branch is None:
                        errors.append(("E-VALUE", "branch_code",
                                       "営業所コードが存在しません"))
            if category == "UNIT":
                if any(raw.get(col) not in (None, "")
                       for col in STATE_COLUMNS if col in raw):
                    warnings.append(("W-STATUS-REF", "management_status",
                                     "来源の状態列は参考情報として保存のみ"
                                     "（落位には使用しません）"))
            outcomes[row["id"]] = {
                "row": row, "category": category,
                "normalized": normalized, "errors": errors,
                "warnings": warnings, "held": False,
            }

        def resolved_target(outcome):
            row = outcome["row"]
            root = find_root(db, job_identity_key(job, row))
            if root is not None:
                return (root["target_entity_type"],
                        int(root["target_entity_id"]))
            native = parse_native_key(row["source_record_key"])
            if native is not None:
                return resolve_entity_by_code(db, native[0], native[1])
            return None

        # Business-key duplicates + heuristic duplicates.
        seen_codes = {}
        for outcome in outcomes.values():
            category = outcome["category"]
            normalized = outcome["normalized"]
            row = outcome["row"]
            if outcome["errors"]:
                continue
            code_field = {"BUILDING": "building_code",
                          "PARTY": "party_code"}.get(category)
            if code_field:
                code = normalized.get(code_field)
                if code is None:
                    continue
                seen_key = (category, code)
                if seen_key in seen_codes \
                        and seen_codes[seen_key] != row["source_record_key"]:
                    outcome["errors"].append(
                        ("E-DUP-BIZKEY", code_field,
                         "同一 job 内で業務キーが重複しています"))
                    continue
                seen_codes.setdefault(seen_key, row["source_record_key"])
                if resolved_target(outcome) is not None:
                    continue
                table = "buildings" if category == "BUILDING" else "parties"
                existing = db.execute(
                    f"""SELECT * FROM {table}
                        WHERE tenant_id=? AND {code_field}=?""",
                    (TENANT_ID, code)).fetchone()
                if existing is not None:
                    outcome["errors"].append(
                        ("E-DUP-BIZKEY", code_field,
                         "業務キーが既存实体と衝突しています"))
                    continue
                if category == "BUILDING":
                    twin = db.execute(
                        """SELECT id FROM buildings
                           WHERE tenant_id=? AND building_name=?
                             AND address=?""",
                        (TENANT_ID, normalized.get("building_name"),
                         normalized.get("address"))).fetchone()
                    if twin is not None:
                        outcome["warnings"].append(
                            ("W-DUP-HEURISTIC", "building_name",
                             "物件名＋住所が既存物件と一致します"))
                else:
                    twin = None
                    for field in ("phone", "email", "address"):
                        value = normalized.get(field)
                        if value:
                            twin = db.execute(
                                f"""SELECT id FROM parties
                                    WHERE tenant_id=? AND display_name=?
                                      AND {field}=?""",
                                (TENANT_ID, normalized.get("display_name"),
                                 value)).fetchone()
                            if twin is not None:
                                break
                    if twin is not None:
                        outcome["warnings"].append(
                            ("W-DUP-HEURISTIC", "display_name",
                             "氏名／法人名＋連絡先が既存当事者と一致します"))
            if category == "UNIT":
                unit_number = normalized.get("unit_number")
                building_key = normalized.get("building_key")
                if unit_number is None or building_key is None:
                    continue
                seen_key = ("UNIT", building_key, unit_number)
                if seen_key in seen_codes \
                        and seen_codes[seen_key] != row["source_record_key"]:
                    outcome["errors"].append(
                        ("E-DUP-BIZKEY", "unit_number",
                         "同一 job 内で部屋が重複しています"))
                    continue
                seen_codes.setdefault(seen_key, row["source_record_key"])
                if resolved_target(outcome) is not None:
                    continue
                building = resolve_ref_entity(db, job, "BUILDING",
                                              building_key)
                if building is not None:
                    existing = db.execute(
                        """SELECT id FROM units
                           WHERE tenant_id=? AND building_id=?
                             AND unit_number=?""",
                        (TENANT_ID, building[1], unit_number)).fetchone()
                    if existing is not None:
                        outcome["errors"].append(
                            ("E-DUP-BIZKEY", "unit_number",
                             "部屋が既存实体と衝突しています"))

        # W-MIRROR at validation time: when this job carries the
        # unit's SHARE group, the derived representative wins over the
        # M2 owner column (spec 5.2).
        share_outcomes = [o for o in outcomes.values()
                          if o["category"] == "SHARE" and not o["errors"]]
        units_with_shares = {}
        for outcome in share_outcomes:
            units_with_shares.setdefault(
                outcome["normalized"].get("unit_key"), []).append(outcome)
        for outcome in outcomes.values():
            if outcome["category"] != "UNIT" or outcome["errors"]:
                continue
            group = None
            for token, members in units_with_shares.items():
                unit_ref = resolve_ref_entity(db, job, "UNIT", token)
                this_ref = None
                row = outcome["row"]
                if token == outcome["normalized"].get("building_key"):
                    pass
                # match by the unit's own source key appearing as the
                # SHARE rows' unit_key
                if token == row["source_record_key"]:
                    group = members
                    break
                if unit_ref is not None:
                    resolved = resolved_target(outcome)
                    if resolved is not None and resolved[1] == unit_ref[1]:
                        group = members
                        break
            if group is None:
                # SHARE rows reference units by the M2 row's source
                # key; the common case is the direct token match,
                # handled above. Nothing more to derive here.
                continue
            pool_from = max(o["normalized"]["valid_from"] for o in group
                            if o["normalized"].get("valid_from"))
            totals = {}
            for member in group:
                if member["normalized"].get("valid_from") != pool_from:
                    continue
                party = member["normalized"].get("party_key")
                totals[party] = totals.get(party, Fraction(0)) + Fraction(
                    member["normalized"]["share_numerator"],
                    member["normalized"]["share_denominator"])
            derived = max(totals, key=lambda p: totals[p])
            if derived != outcome["normalized"].get("owner_key"):
                outcome["warnings"].append(
                    ("W-MIRROR", "owner_key",
                     "所有者列が持分派生の镜像と一致しません"
                     "（派生が優先します）"))

        # SHARE merged-set validation (spec 5.1).
        share_groups = {}
        for outcome in share_outcomes:
            share_groups.setdefault(
                outcome["normalized"].get("unit_key"), []).append(outcome)
        for unit_token, members in share_groups.items():
            unit_ref = resolve_ref_entity(db, job, "UNIT", unit_token)
            existing_entries = []
            if unit_ref is not None:
                for share in db.execute(
                        """SELECT s.*, p.party_code AS party_code
                           FROM ownership_shares s
                           JOIN parties p ON p.tenant_id=s.tenant_id
                             AND p.id=s.party_id
                           WHERE s.tenant_id=? AND s.unit_id=?""",
                        (TENANT_ID, unit_ref[1])).fetchall():
                    existing_entries.append({
                        "party": f"code:{share['party_code']}",
                        "num": share["share_numerator"],
                        "den": share["share_denominator"],
                        "from": share["valid_from"],
                        "to": share["valid_to"],
                        "ref": ("db", share["id"]),
                    })
            entries = list(existing_entries)
            for member in members:
                normalized = member["normalized"]
                party_ref = resolve_ref_entity(
                    db, job, "PARTY", normalized.get("party_key"))
                # The party code comes from this run's in-memory
                # outcomes: the PARTY rows' stored normalized_payload
                # is only rewritten in the apply phase below.
                party_code = None
                for other in outcomes.values():
                    if other["category"] == "PARTY" and \
                            other["row"]["source_record_key"] == \
                            normalized.get("party_key"):
                        party_code = other["normalized"].get("party_code")
                        break
                if party_code:
                    token = f"code:{party_code}"
                elif party_ref is not None:
                    code_row = db.execute(
                        "SELECT party_code FROM parties "
                        "WHERE tenant_id=? AND id=?",
                        (TENANT_ID, party_ref[1])).fetchone()
                    token = f"code:{code_row['party_code']}"
                else:
                    token = f"key:{normalized.get('party_key')}"
                entries.append({
                    "party": token,
                    "num": normalized["share_numerator"],
                    "den": normalized["share_denominator"],
                    "from": date.fromisoformat(normalized["valid_from"]),
                    "to": (date.fromisoformat(normalized["valid_to"])
                           if normalized.get("valid_to") else None),
                    "ref": ("row", member["row"]["id"]),
                })
            overlaps, segments = _share_segments(entries)
            member_ids = {m["row"]["id"] for m in members}
            for ref_a, ref_b in overlaps:
                for ref in (ref_a, ref_b):
                    if ref[0] == "row" and ref[1] in member_ids:
                        outcomes[ref[1]]["errors"].append(
                            ("E-VALUE", "valid_from",
                             "同一 unit＋当事者の持分期間が重叠しています"))
            for seg_start, seg_end, holders, refs in segments:
                total = sum(holders.values())
                if total == 1:
                    continue
                row_refs = [r for r in refs
                            if r[0] == "row" and r[1] in member_ids]
                if not row_refs:
                    continue
                detail = {"segment_from": seg_start.isoformat(),
                          "segment_to": seg_end.isoformat()
                          if seg_end else None,
                          "sum": str(total)}
                if total > 1 or existing_entries:
                    for ref in row_refs:
                        outcomes[ref[1]]["errors"].append(
                            ("E-VALUE", "share_numerator",
                             "持分の片段和が 1 ではありません"))
                else:
                    for ref in row_refs:
                        outcomes[ref[1]]["held"] = True
                        outcomes[ref[1]]["warnings"].append(
                            ("W-SHARE-INCOMPLETE", "share_numerator",
                             "完全構成が揃うまで和校验を保留します"
                             "（HELD）"))

        summary = {"VALID": 0, "WARNING": 0, "HELD": 0, "REJECTED": 0}
        for outcome in outcomes.values():
            row = outcome["row"]
            errors = outcome["errors"]
            warnings = outcome["warnings"]
            held_codes = {"W-DUP-HEURISTIC", "W-MIRROR", "W-STATUS-REF"}
            if errors:
                status, candidate = "REJECTED", 0
            elif outcome["held"] or any(
                    code in held_codes for code, _f, _m in warnings):
                status, candidate = "HELD", 0
            elif warnings:
                status, candidate = "WARNING", 1
            else:
                status, candidate = "VALID", 1
            summary[status] += 1
            error_ids = []
            for code, field, message in errors:
                error_ids.append(record_import_error(
                    db, actor, job["id"], row["id"], code, "ERROR",
                    message, {"field": field}))
            for code, field, message in warnings:
                error_ids.append(record_import_error(
                    db, actor, job["id"], row["id"], code, "WARNING",
                    message, {"field": field}))
            normalized = outcome["normalized"]
            fresh = get(db, "import_staging_rows", row["id"])
            update(db, actor, "import_staging_rows", fresh, {
                "normalized_payload": _canonical(normalized),
                "payload_hash": _payload_hash(normalized),
                "row_status": status,
                "candidate_flag": candidate,
                "error_refs": _canonical(error_ids) if error_ids else None,
            })
        return summary


    # -- posting (spec 2.3 / 2.5, MASTER track) ------------------------------
    @router.post("/jobs/{job_id}/execute-posting",
                 dependencies=[Depends(g106_write)])
    def execute_posting(job_id: int, payload: dict,
                        actor=Depends(require_actor)):
        values = body_of(payload, ("attempt_id",))
        supplied_attempt_id = values.get("attempt_id")

        # Phase A: state / scope / fencing / approval-hash gate. The
        # approval-expiry outcome is committed by returning it as a
        # decision (write() commits on success); hard refusals raise.
        def gate(db):
            job = job_or_404(db, job_id, lock=True)
            if supplied_attempt_id is not None:
                attempt = db.execute(
                    """SELECT * FROM job_executions
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, supplied_attempt_id)).fetchone()
                if attempt is None:
                    raise HTTPException(404, "対象データが見つかりません")
                if attempt["posting_generation"] != job["posting_generation"]:
                    raise HTTPException(
                        409, "E-FENCED: attempt の固定世代が現在世代と"
                             "一致しません（提交資格なし）")
            if job["status"] != "APPROVED":
                conflict(f"E-POST-STATE: 落位できるのは APPROVED の job "
                         f"のみです（現在 {job['status']}）")
            candidates = db.execute(
                """SELECT COUNT(*) AS n FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND candidate_flag=1""",
                (TENANT_ID, job_id)).fetchone()["n"]
            if job["track"] == "OPENING" and candidates > 0:
                raise HTTPException(
                    422, "E-POST-SCOPE: OPENING 轨の实体落位は B4 批の"
                         "範囲です（候補行のある OPENING job は落位不可）")
            if compute_input_hash(db, job) != job["approval_package_hash"]:
                transition_job(db, actor, job, "APPROVAL_EXPIRED",
                               note="input changed before POSTING")
                return {"expired": True}
            return {"expired": False,
                    "job_code": job["job_code"],
                    "approval_package_hash": job["approval_package_hash"],
                    "posting_generation": job["posting_generation"]}
        gate_result = write(gate)
        if gate_result["expired"]:
            raise HTTPException(
                409, "E-APPROVAL-EXPIRED: 入力が承認包と一致しません")

        idempotency_key = (f"{gate_result['job_code']}:"
                           f"{gate_result['approval_package_hash']}")

        # Phase B0: the attempt is created in its own committed step
        # (fixing the current posting_generation on the attempt), so a
        # later rollback of the posting transaction cannot erase the
        # attempt record.
        def make_attempt(db):
            job = job_or_404(db, job_id, lock=True)
            if supplied_attempt_id is not None:
                return {"attempt_id": supplied_attempt_id}
            attempts = attempts_of(db, idempotency_key, lock=True)
            for attempt in attempts:
                if attempt["status"] == "RUNNING":
                    raise HTTPException(
                        409, "E-EXEC-RUNNING: 同一逻辑执行の RUNNING "
                             "attempt が存在します")
            attempt = create_attempt(
                db, actor, job_kind="IMPORT_POSTING",
                job_ref=gate_result["job_code"],
                idempotency_key=idempotency_key,
                posting_generation=job["posting_generation"])
            return {"attempt_id": attempt["id"]}
        attempt_id = write(make_attempt)["attempt_id"]

        # Phase B: the posting transaction itself.
        def posting(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] != "APPROVED":
                conflict(f"E-POST-STATE: 落位できるのは APPROVED の job "
                         f"のみです（現在 {job['status']}）")
            # Serialise concurrent postings of the same namespace:
            # identical source identity keys can only be produced
            # inside one namespace, so this lock makes the registry
            # check-and-insert race-free (IM-E02).
            db.execute(
                """SELECT id FROM source_namespaces
                   WHERE tenant_id=? AND source_system=? AND name=?
                   FOR UPDATE""",
                (TENANT_ID, job["source_system"],
                 job["source_namespace"])).fetchone()
            attempt = get(db, "job_executions", attempt_id, lock=True)
            if (attempt["posting_generation"] != job["posting_generation"]
                    or attempt["status"] != "RUNNING"):
                raise HTTPException(
                    409, "E-FENCED: attempt の固定世代／実行資格が"
                         "現在世代と一致しません")
            transition_job(db, actor, job, "POSTING")
            candidates = db.execute(
                """SELECT * FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND candidate_flag=1
                   ORDER BY id""",
                (TENANT_ID, job_id)).fetchall()
            # Spec 2.6 order: BUILDING -> PARTY -> UNIT -> SHARE.
            category_order = {"BUILDING": 0, "PARTY": 1, "UNIT": 2,
                              "SHARE": 3}
            candidates.sort(key=lambda r: (
                category_order.get(r["object_category"], 4), r["id"]))
            registered = 0
            idempotent = 0
            restored = 0
            touched_units = set()
            share_units = set()

            def note_share_target(target_id):
                share = db.execute(
                    """SELECT unit_id FROM ownership_shares
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, target_id)).fetchone()
                if share is not None:
                    share_units.add(int(share["unit_id"]))

            for row in candidates:
                if not row["object_category"]:
                    raise HTTPException(
                        422, "E-POST-TARGET: 候補行に object_category "
                             "がありません")
                category = row["object_category"]
                native = parse_native_key(row["source_record_key"])
                if native is not None:
                    key = row["source_record_key"]
                else:
                    key = (f"{job['source_system']}:"
                           f"{job['source_namespace']}:"
                           f"{row['object_category']}:"
                           f"{row['source_record_key']}")
                root = db.execute(
                    """SELECT * FROM master_source_registry
                       WHERE tenant_id=? AND source_identity_key=?
                       FOR UPDATE""",
                    (TENANT_ID, key)).fetchone()
                if root is not None:
                    if row["target_entity_id"] is None:
                        update(db, actor, "import_staging_rows", row, {
                            "target_entity_type":
                                root["target_entity_type"],
                            "target_entity_id":
                                int(root["target_entity_id"]),
                        })
                        row = dict(row)
                        row["target_entity_type"] =                             root["target_entity_type"]
                        row["target_entity_id"] =                             int(root["target_entity_id"])
                        row["version"] = row["version"] + 1
                    current_hash = current_root_hash(db, root)
                    same_target = (
                        root["target_entity_type"]
                        == row["target_entity_type"]
                        and int(root["target_entity_id"])
                        == int(row["target_entity_id"]))
                    if (root["status"] == "REVOKED"
                            and row["payload_hash"]
                            == root["initial_payload_hash"]):
                        append_correction(
                            db, actor, root, kind="RESTORE",
                            after_hash=root["initial_payload_hash"],
                            job_id=job_id)
                        restored += 1
                    elif row["payload_hash"] == current_hash \
                            and same_target:
                        idempotent += 1
                    else:
                        raise _DupRoot(key, row["id"])
                    if category == "SHARE":
                        note_share_target(int(row["target_entity_id"]))
                    if category == "UNIT":
                        touched_units.add(int(row["target_entity_id"]))
                    continue
                # No root yet: resolve or create the target entity.
                if native is not None:
                    resolved = resolve_entity_by_code(
                        db, native[0], native[1])
                    if resolved is None:
                        raise _PostingFailure(
                            "E-POST-TARGET", row["id"],
                            "原生身份の实体を解決できません")
                    entity_type, entity_id = resolved
                elif category in ("BUILDING", "PARTY", "UNIT", "SHARE") \
                        and row["target_entity_id"] is None:
                    entity_type, entity_id = create_entity_for_row(
                        db, actor, job, row, share_units)
                elif row["target_entity_id"] is not None:
                    entity_type = row["target_entity_type"]
                    entity_id = int(row["target_entity_id"])
                else:
                    raise HTTPException(
                        422, "E-POST-TARGET: 候補行に object_category / "
                             "target 回填がありません")
                if row["target_entity_id"] is None \
                        or int(row["target_entity_id"]) != entity_id:
                    update(db, actor, "import_staging_rows", row, {
                        "target_entity_type": entity_type,
                        "target_entity_id": entity_id,
                    })
                    row = dict(row)
                    row["target_entity_type"] = entity_type
                    row["target_entity_id"] = entity_id
                    row["version"] = row["version"] + 1
                insert_append(db, actor, "master_source_registry", {
                    "source_identity_key": key,
                    "target_entity_type": entity_type,
                    "target_entity_id": entity_id,
                    "initial_payload_hash": row["payload_hash"],
                    "status": "ACTIVE",
                    "job_id": job_id,
                    "registered_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                })
                registered += 1
                if category == "SHARE":
                    note_share_target(entity_id)
                if category == "UNIT":
                    touched_units.add(entity_id)
            # Spec 5.3 third checkpoint + 5.1: inside the posting
            # transaction, re-run the merged-set validation for every
            # unit this job touches with SHARE rows, on the newest
            # state; any violation rolls the whole transaction back.
            for unit_id in sorted(share_units):
                db.execute(
                    """SELECT id FROM units
                       WHERE tenant_id=? AND id=? FOR UPDATE""",
                    (TENANT_ID, unit_id)).fetchone()
                entries = [{
                    "party": share["party_id"],
                    "num": share["share_numerator"],
                    "den": share["share_denominator"],
                    "from": share["valid_from"],
                    "to": share["valid_to"],
                    "ref": share["id"],
                } for share in db.execute(
                    """SELECT * FROM ownership_shares
                       WHERE tenant_id=? AND unit_id=?
                       ORDER BY valid_from, id""",
                    (TENANT_ID, unit_id)).fetchall()]
                overlaps, segments = _share_segments(entries)
                bad_segment = next(
                    (seg for seg in segments
                     if sum(seg[2].values()) != 1), None)
                if overlaps or bad_segment is not None:
                    raise _PostingFailure(
                        "E-VALUE", None,
                        "提交事务内の持分合併集合校验に違反しました"
                        f"（unit {unit_id}）")
            touched_units |= share_units
            for unit_id in sorted(touched_units):
                derive_unit_mirror(db, actor, unit_id)
            total = registered + idempotent + restored
            receipt_id = insert_append(db, actor, "posting_receipts", {
                "job_id": job_id,
                "execution_id": attempt["execution_id"],
                "registered_count": registered,
                "idempotent_count": idempotent,
                "restored_count": restored,
                "total_count": total,
                "control_totals": job["declared_totals"],
                "committed_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
            for row in candidates:
                insert_append(db, actor, "import_evidence_archive", {
                    "job_id": job_id,
                    "file_seq": row["file_seq"],
                    "sheet_kind": row["sheet_kind"],
                    "row_no": row["row_no"],
                    "staging_row_id": row["id"],
                    "raw_payload": row["raw_payload"],
                    "payload_hash": row["payload_hash"],
                    "target_entity_type": row["target_entity_type"],
                    "target_entity_id": row["target_entity_id"],
                    "disposition_record": _canonical({
                        "disposition": row["disposition"],
                        "row_status": row["row_status"],
                        "receipt_id": receipt_id,
                    }),
                    "archived_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                })
            update(db, actor, "job_executions", attempt, {
                "status": "SUCCEEDED",
                "finished_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
                "progress_done": total,
                "progress_total": total,
                "result_summary": _canonical({
                    "registered": registered, "idempotent": idempotent,
                    "restored": restored, "receipt_id": receipt_id}),
            })
            transition_job(db, actor, job, "POSTED")
            audit106(db, actor, "g106.jobs.posted",
                     "onboarding_import_jobs", job_id,
                     ref=attempt["execution_id"])
            return {"job": present(job_or_404(db, job_id)),
                    "receipt_id": receipt_id,
                    "registered": registered, "idempotent": idempotent,
                    "restored": restored, "total": total}
        try:
            return write(posting)
        except _DupRoot as dup:
            # The posting transaction has rolled back in full. Record
            # the conflict, fail the attempt and leave the job
            # POST_FAILED (the confirmed-rollback path of spec 2.3).
            def fail_op(db):
                job = job_or_404(db, job_id, lock=True)
                attempt = get(db, "job_executions", attempt_id, lock=True)
                insert_append(db, actor, "import_errors", {
                    "job_id": job_id,
                    "staging_row_id": dup.staging_row_id,
                    "error_code": "E-DUP-ROOT",
                    "severity": "ERROR",
                    "message": ("同一来源身份に異なる payload が提示"
                                "されました"),
                    "detail": _canonical(
                        {"source_identity_key": dup.source_identity_key}),
                })
                update(db, actor, "job_executions", attempt, {
                    "status": "FAILED",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": "E-DUP-ROOT",
                })
                if job["status"] in ("APPROVED", "POSTING"):
                    transition_job(db, actor, job, "POST_FAILED",
                                   note="E-DUP-ROOT rollback confirmed")
                audit106(db, actor, "g106.jobs.post_failed",
                         "onboarding_import_jobs", job_id,
                         result="FAILED", ref="E-DUP-ROOT")
                return present(job_or_404(db, job_id))
            write(fail_op)
            raise HTTPException(
                409, f"E-DUP-ROOT: {dup.source_identity_key}")
        except _PostingFailure as failure:
            # Same confirmed-rollback path as E-DUP-ROOT: the posting
            # transaction has rolled back in full; record the reason,
            # fail the attempt and leave the job POST_FAILED.
            def fail_op2(db):
                job = job_or_404(db, job_id, lock=True)
                attempt = get(db, "job_executions", attempt_id,
                              lock=True)
                insert_append(db, actor, "import_errors", {
                    "job_id": job_id,
                    "staging_row_id": failure.staging_row_id,
                    "error_code": failure.error_code,
                    "severity": "ERROR",
                    "message": failure.message,
                    "detail": None,
                })
                update(db, actor, "job_executions", attempt, {
                    "status": "FAILED",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": failure.error_code,
                })
                if job["status"] in ("APPROVED", "POSTING"):
                    transition_job(db, actor, job, "POST_FAILED",
                                   note=failure.error_code
                                   + " rollback confirmed")
                audit106(db, actor, "g106.jobs.post_failed",
                         "onboarding_import_jobs", job_id,
                         result="FAILED", ref=failure.error_code)
                return present(job_or_404(db, job_id))
            write(fail_op2)
            raise HTTPException(409, failure.message)

    # -- post-unknown resolution protocol (spec 2.4) -------------------------
    @router.post("/jobs/{job_id}/resolve-post-unknown",
                 dependencies=[Depends(g106_write)])
    def resolve_post_unknown(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] != "POST_UNKNOWN":
                # An established POSTED (or any other state) is never
                # overwritten by the recovery program.
                return {"result": "not_applicable",
                        "job_status": job["status"]}
            idempotency_key = (f"{job['job_code']}:"
                               f"{job['approval_package_hash']}")
            attempts = attempts_of(db, idempotency_key)
            attempt = attempts[-1] if attempts else None
            # Termination proof, part 1: the execution record must be
            # in a final state.
            proof_record_final = (
                attempt is not None
                and attempt["status"] in EXECUTION_FINAL_STATES)
            # Termination proof, part 2: no live DB transaction under
            # the execution's worker connection may still exist.
            proof_no_live_trx = False
            if attempt is not None and attempt["worker_connection_id"]:
                try:
                    live = db.execute(
                        """SELECT COUNT(*) AS n
                           FROM information_schema.innodb_trx
                           WHERE trx_mysql_thread_id=?""",
                        (attempt["worker_connection_id"],)).fetchone()["n"]
                    proof_no_live_trx = int(live) == 0
                except OperationalError:
                    # innodb_trx visibility needs the PROCESS
                    # privilege; without it the termination proof
                    # cannot be established, so the protocol stays
                    # fail-closed (proof_pending), never a 500.
                    proof_no_live_trx = False
            elif attempt is not None:
                proof_no_live_trx = True
            if not (proof_record_final and proof_no_live_trx):
                audit106(db, actor, "g106.jobs.post_unknown_proof_pending",
                         "onboarding_import_jobs", job_id,
                         result="PENDING",
                         note="termination proof not established; "
                              "no automatic retry")
                return {"result": "proof_pending",
                        "job_status": "POST_UNKNOWN"}
            receipt = db.execute(
                """SELECT * FROM posting_receipts
                   WHERE tenant_id=? AND execution_id=?""",
                (TENANT_ID, attempt["execution_id"])).fetchone()
            roots = db.execute(
                """SELECT COUNT(*) AS n FROM master_source_registry
                   WHERE tenant_id=? AND job_id=?""",
                (TENANT_ID, job_id)).fetchone()["n"]
            archived = db.execute(
                """SELECT COUNT(*) AS n FROM import_evidence_archive
                   WHERE tenant_id=? AND job_id=?""",
                (TENANT_ID, job_id)).fetchone()["n"]
            candidates = db.execute(
                """SELECT COUNT(*) AS n FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND candidate_flag=1""",
                (TENANT_ID, job_id)).fetchone()["n"]
            if receipt is not None:
                counts_match = (
                    int(receipt["total_count"]) == int(candidates)
                    and _loads(receipt["control_totals"])
                    == _loads(job["declared_totals"]))
                if counts_match:
                    update(db, actor, "onboarding_import_jobs", job, {
                        "status": "POSTED",
                        "posting_generation":
                            job["posting_generation"] + 1,
                    })
                    audit106(db, actor, "g106.jobs.post_unknown_resolved",
                             "onboarding_import_jobs", job_id,
                             ref="COMMITTED")
                    return {"result": "COMMITTED", "job_status": "POSTED"}
            elif int(roots) == 0 and int(archived) == 0:
                update(db, actor, "onboarding_import_jobs", job, {
                    "status": "POST_FAILED",
                    "posting_generation": job["posting_generation"] + 1,
                    "result_summary": _canonical(
                        {"post_unknown_resolution": "ROLLED_BACK"}),
                })
                audit106(db, actor, "g106.jobs.post_unknown_resolved",
                         "onboarding_import_jobs", job_id,
                         ref="ROLLED_BACK")
                return {"result": "ROLLED_BACK",
                        "job_status": "POST_FAILED"}
            # Judgement impossible: stay POST_UNKNOWN and escalate via
            # audit + result_summary (operation_cases is B6 scope).
            update(db, actor, "onboarding_import_jobs", job, {
                "result_summary": _canonical({
                    "post_unknown_escalation": True,
                    "receipt_present": receipt is not None,
                    "roots": int(roots), "archived": int(archived)}),
            })
            audit106(db, actor, "g106.jobs.post_unknown_escalated",
                     "onboarding_import_jobs", job_id, result="PENDING",
                     note="judgement impossible; operator escalation")
            return {"result": "undetermined", "job_status": "POST_UNKNOWN"}
        return write(operation)

    # -- templates (spec 3.1) -------------------------------------------
    template_write = require_roles("manager", "hq_finance", "executive")

    @router.post("/templates", status_code=201,
                 dependencies=[Depends(template_write)])
    def create_template(payload: dict, actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("template_code", "template_version", "sheet_kinds",
             "dictionary", "description"),
            required=("template_code", "template_version"))
        _check_str(values["template_code"], "template_code", 32)
        _check_str(str(values["template_version"]), "template_version", 32)
        if values.get("sheet_kinds") is not None \
                and not isinstance(values["sheet_kinds"], dict):
            invalid("sheet_kinds はオブジェクトで指定してください")
        if values.get("dictionary") is not None \
                and not isinstance(values["dictionary"], dict):
            invalid("dictionary はオブジェクトで指定してください")

        def operation(db):
            template_id = insert(db, actor, "import_templates", {
                "template_code": values["template_code"],
                "template_version": str(values["template_version"]),
                "eligibility": "ELIGIBLE",
                "sheet_kinds": (_canonical(values["sheet_kinds"])
                                if values.get("sheet_kinds") is not None
                                else None),
                "dictionary": (_canonical(values["dictionary"])
                               if values.get("dictionary") is not None
                               else None),
                "description": values.get("description"),
            })
            audit106(db, actor, "g106.templates.create",
                     "import_templates", template_id,
                     ref=values["template_code"])
            return present(get(db, "import_templates", template_id))
        return write(operation)

    @router.get("/templates", dependencies=[Depends(g106_read)])
    def list_templates(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM import_templates
                   WHERE tenant_id=? ORDER BY id""",
                (TENANT_ID,)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    @router.post("/templates/{template_id}/withdraw",
                 dependencies=[Depends(executive)])
    def withdraw_template(template_id: int, actor=Depends(require_actor)):
        def operation(db):
            template = get(db, "import_templates", template_id, lock=True)
            if template["eligibility"] != "ELIGIBLE":
                conflict("E-TRANSITION: WITHDRAWN 化できるのは "
                         "ELIGIBLE の模板のみです")
            update(db, actor, "import_templates", template,
                   {"eligibility": "WITHDRAWN"})
            audit106(db, actor, "g106.templates.withdraw",
                     "import_templates", template_id)
            return present(get(db, "import_templates", template_id))
        return write(operation)

    def find_template(db, template_code, template_version):
        return db.execute(
            """SELECT * FROM import_templates
               WHERE tenant_id=? AND template_code=?
                 AND template_version=?""",
            (TENANT_ID, template_code, str(template_version))).fetchone()

    # -- mapping profiles (spec 3.2) --------------------------------------
    @router.post("/mapping-profiles", status_code=201,
                 dependencies=[Depends(template_write)])
    def create_mapping_profile(payload: dict,
                               actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("profile_code", "template_code", "template_version",
             "mapping"),
            required=("profile_code", "template_code",
                      "template_version", "mapping"))
        _check_str(values["profile_code"], "profile_code", 32)
        if not isinstance(values["mapping"], dict):
            invalid("mapping はオブジェクトで指定してください")

        def operation(db):
            latest = db.execute(
                """SELECT COALESCE(MAX(version), 0) AS max_version
                   FROM mapping_profiles
                   WHERE tenant_id=? AND profile_code=? FOR UPDATE""",
                (TENANT_ID, values["profile_code"])).fetchone()
            new_version = int(latest["max_version"]) + 1
            db.execute(
                """UPDATE mapping_profiles SET status='SUPERSEDED'
                   WHERE tenant_id=? AND profile_code=?
                     AND status='ACTIVE'""",
                (TENANT_ID, values["profile_code"]))
            profile_id = insert(db, actor, "mapping_profiles", {
                "profile_code": values["profile_code"],
                "template_code": values["template_code"],
                "template_version": str(values["template_version"]),
                "mapping": _canonical(values["mapping"]),
                "version": new_version,
                "status": "ACTIVE",
            })
            audit106(db, actor, "g106.mapping_profiles.create",
                     "mapping_profiles", profile_id,
                     ref=f"{values['profile_code']} v{new_version}")
            return present(get(db, "mapping_profiles", profile_id))
        return write(operation)

    @router.get("/mapping-profiles", dependencies=[Depends(g106_read)])
    def list_mapping_profiles(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM mapping_profiles
                   WHERE tenant_id=? ORDER BY profile_code, version""",
                (TENANT_ID,)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- file intake (spec 3.3 / 3.4 / 3.7) --------------------------------
    FILE_SIZE_LIMIT = 20 * 1024 * 1024
    UNCOMPRESSED_LIMIT = 200 * 1024 * 1024
    TOTAL_CELLS_LIMIT = 2_000_000
    SHEET_ROWS_LIMIT = 50_000
    CELL_TEXT_LIMIT = 32_000
    SHEET_COUNT_LIMIT = 32
    CSV_WHITELIST = ({"M1", "M2", "M3", "M4", "M5", "M6"}
                     | {f"F{i}" for i in range(1, 12)})
    PARSEABLE_KINDS = {"M1", "M2", "M3", "M4"}

    def parse_xlsx(content):
        """Two-pass openpyxl read. Returns (meta, sheets, limits) where
        sheets is {sheet_kind: [{source_col: raw value}]} with formula
        cells preserved as {'formula': ..., 'cached': ...}; limits is
        a list of exceeded resource-limit labels."""
        import openpyxl
        limits = []
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            total_uncompressed = 0
            for info in archive.infolist():
                name = info.filename
                if name.startswith("/") or ".." in name.split("/"):
                    raise ValueError("E-TEMPLATE: ZIP のパスが不正です")
                if name.lower().endswith(
                        (".zip", ".gz", ".bz2", ".xz", ".7z", ".rar")):
                    raise ValueError(
                        "E-TEMPLATE: 嵌套压缩は受付できません")
                total_uncompressed += info.file_size
            if total_uncompressed > UNCOMPRESSED_LIMIT:
                limits.append("uncompressed_total")
        book_formula = openpyxl.load_workbook(
            io.BytesIO(content), data_only=False, read_only=True)
        book_cached = openpyxl.load_workbook(
            io.BytesIO(content), data_only=True, read_only=True)
        datemode = book_formula.epoch.year if book_formula.epoch else 1900
        datemode = 1 if datemode == 1904 else 0
        sheet_names = book_formula.sheetnames
        if len(sheet_names) > SHEET_COUNT_LIMIT:
            limits.append("sheet_count")
        meta = {}
        sheets = {}
        total_cells = 0
        for name in sheet_names:
            ws_formula = book_formula[name]
            ws_cached = book_cached[name]
            cached_rows = {}
            for row in ws_cached.iter_rows():
                cached_rows[row[0].row] = {
                    cell.column: cell.value for cell in row}
            parsed_rows = []
            for row in ws_formula.iter_rows():
                values = {}
                for cell in row:
                    total_cells += 1
                    value = cell.value
                    if isinstance(value, str) \
                            and len(value) > CELL_TEXT_LIMIT:
                        limits.append("cell_text")
                    if cell.data_type == "f":
                        cached_value = cached_rows.get(cell.row, {}).get(
                            cell.column)
                        values[cell.column] = {
                            "formula": value, "cached": cached_value}
                    else:
                        values[cell.column] = value
                parsed_rows.append(values)
                if len(parsed_rows) > SHEET_ROWS_LIMIT + 1:
                    limits.append("sheet_rows")
            if name == "__meta":
                for values in parsed_rows:
                    key = values.get(1)
                    if key in ("template_code", "template_version"):
                        meta[str(key)] = values.get(2)
                continue
            header = parsed_rows[0] if parsed_rows else {}
            columns = {col: header[col] for col in header
                       if header[col] is not None}
            data_rows = []
            for values in parsed_rows[1:]:
                record = {}
                for col, col_name in columns.items():
                    if col in values:
                        record[str(col_name)] = values[col]
                if any(v is not None and v != "" for v in record.values()):
                    data_rows.append(record)
            sheets[name] = data_rows
        if total_cells > TOTAL_CELLS_LIMIT:
            limits.append("total_cells")
        return meta, sheets, limits, datemode

    def parse_csv(content, manifest):
        text = content.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text))
        all_rows = list(reader)
        if not all_rows:
            return [], []
        header = all_rows[0]
        limits = []
        if len(all_rows) - 1 > SHEET_ROWS_LIMIT:
            limits.append("sheet_rows")
        records = []
        for raw_row in all_rows[1:]:
            record = {}
            for idx, col_name in enumerate(header):
                value = raw_row[idx] if idx < len(raw_row) else None
                if isinstance(value, str) and len(value) > CELL_TEXT_LIMIT:
                    limits.append("cell_text")
                record[col_name] = value
            if any(v not in (None, "") for v in record.values()):
                records.append(record)
        if manifest.get("product_generated"):
            for record in records:
                for col_name, value in list(record.items()):
                    if isinstance(value, str) and value.startswith("'"):
                        record[col_name] = value[1:]
        return records, limits

    def fail_job_parse(db, actor, job, code, message, detail=None):
        if job["status"] != "PARSE_FAILED":
            if job["status"] == "RECEIVED":
                transition_job(db, actor, job, "PARSING")
            transition_job(db, actor, job, "PARSE_FAILED",
                           note=code)
        record_import_error(db, actor, job["id"], None, code, "ERROR",
                            message, detail)

    @router.post("/jobs/{job_id}/files",
                 dependencies=[Depends(g106_write)])
    def upload_job_file(job_id: int, file: UploadFile = File(...),
                        manifest: str = Form(None),
                        actor=Depends(require_actor)):
        content = file.file.read()
        filename = file.filename or "upload"
        size = len(content)
        digest = hashlib.sha256(content).hexdigest()
        manifest_data = None
        if manifest:
            try:
                manifest_data = json.loads(manifest)
            except ValueError:
                invalid("manifest が JSON ではありません")

        # Phase 1: state + duplicate gate, file registration.
        def phase1(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] not in ("RECEIVED", "PARSE_FAILED",
                                     "VALIDATING"):
                conflict("E-FILE-STATE: 受付可能な job 状態では"
                         "ありません")
            existing = db.execute(
                """SELECT sf.id AS file_id FROM stored_files sf
                   JOIN file_links fl ON fl.tenant_id=sf.tenant_id
                     AND fl.file_id=sf.id
                     AND fl.entity_type='IMPORT_JOB'
                   WHERE sf.tenant_id=? AND sf.sha256=?
                   ORDER BY fl.id LIMIT 1""",
                (TENANT_ID, digest)).fetchone()
            if existing is not None:
                link = db.execute(
                    """SELECT entity_id FROM file_links
                       WHERE tenant_id=? AND file_id=?
                         AND entity_type='IMPORT_JOB' LIMIT 1""",
                    (TENANT_ID, existing["file_id"])).fetchone()
                return {"duplicate": True,
                        "existing_job_id": link["entity_id"],
                        "file_id": existing["file_id"]}
            seq_row = db.execute(
                """SELECT COUNT(*) AS n FROM file_links
                   WHERE tenant_id=? AND entity_type='IMPORT_JOB'
                     AND entity_id=?""",
                (TENANT_ID, job_id)).fetchone()
            file_seq = int(seq_row["n"]) + 1
            storage_dir = os.environ.get("ATTACHMENT_STORAGE_DIR") \
                or "/app/attachments"
            storage_key = (f"g106-imports/{job_id}/{file_seq}-"
                           f"{uuid.uuid4().hex[:8]}-"
                           f"{os.path.basename(filename)}")
            target = os.path.join(storage_dir, storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(content)
            mime = ("application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                    if filename.lower().endswith(".xlsx")
                    else "text/csv")
            file_id = insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name": filename[:255],
                "mime_type": mime,
                "size_bytes": size,
                "sha256": digest,
                "uploaded_by": actor.user_id,
                "status": "ACTIVE",
            })
            insert(db, actor, "file_links", {
                "file_id": file_id,
                "entity_type": "IMPORT_JOB",
                "entity_id": job_id,
                "link_role": "EVIDENCE",
                "visibility_class": "INTERNAL",
                "linked_by": actor.user_id,
            })
            audit106(db, actor, "g106.jobs.file_received",
                     "onboarding_import_jobs", job_id,
                     ref=f"file_seq={file_seq} sha256={digest[:12]}")
            return {"duplicate": False, "file_id": file_id,
                    "file_seq": file_seq}
        phase1_result = write(phase1)
        if phase1_result["duplicate"]:
            return {"duplicate": True,
                    "existing_job_id": phase1_result["existing_job_id"],
                    "file_id": phase1_result["file_id"]}
        file_seq = phase1_result["file_seq"]

        # Phase 2: parse (no DB writes).
        lower = filename.lower()
        parse_error = None
        sheets = {}
        datemode = 0
        template_ref = {}
        if size > FILE_SIZE_LIMIT:
            parse_error = ("E-RESOURCE", "file size が上限を超えています",
                           {"limit": "file_size"})
        elif lower.endswith(".xlsx"):
            try:
                meta, sheets, limits, datemode = parse_xlsx(content)
            except ValueError as error:
                parse_error = ("E-TEMPLATE", str(error), None)
            except Exception as error:  # unreadable workbook
                parse_error = ("E-TEMPLATE",
                               f"xlsx を解析できません: {error}", None)
            else:
                if limits:
                    parse_error = ("E-RESOURCE",
                                   "資源上限を超えています",
                                   {"limits": sorted(set(limits))})
                elif not meta.get("template_code") \
                        or meta.get("template_version") is None:
                    parse_error = ("E-TEMPLATE",
                                   "__meta の template_code / "
                                   "template_version がありません", None)
                else:
                    template_ref = {
                        "template_code": str(meta["template_code"]),
                        "template_version": str(meta["template_version"]),
                    }
                    for kind in sheets:
                        if kind not in CSV_WHITELIST:
                            parse_error = (
                                "E-TEMPLATE",
                                f"sheet 種別 {kind} は白名单外です", None)
                            break
                        if kind not in PARSEABLE_KINDS:
                            parse_error = (
                                "E-TEMPLATE",
                                f"sheet 種別 {kind} は本批未対応です", None)
                            break
        elif lower.endswith(".csv"):
            if manifest_data is None:
                parse_error = ("E-TEMPLATE",
                               "CSV には manifest が必須です", None)
            elif not manifest_data.get("template_code") \
                    or manifest_data.get("template_version") is None \
                    or not manifest_data.get("sheet_kind"):
                parse_error = ("E-TEMPLATE",
                               "manifest の template_code / "
                               "template_version / sheet_kind が"
                               "ありません", None)
            elif manifest_data["sheet_kind"] not in CSV_WHITELIST:
                return {"job_id": job_id, "file_seq": file_seq,
                        "accepted": False, "error_code": "E-TEMPLATE",
                        "detail": "sheet_kind が白名单外のため不受付です"}
            elif manifest_data["sheet_kind"] not in PARSEABLE_KINDS:
                return {"job_id": job_id, "file_seq": file_seq,
                        "accepted": False, "error_code": "E-TEMPLATE",
                        "detail": "sheet_kind は本批未対応です"}
            else:
                template_ref = {
                    "template_code": str(manifest_data["template_code"]),
                    "template_version":
                        str(manifest_data["template_version"]),
                }
                try:
                    records, limits = parse_csv(content, manifest_data)
                except (UnicodeDecodeError, csv.Error) as error:
                    parse_error = ("E-TEMPLATE",
                                   f"CSV を解析できません: {error}", None)
                else:
                    if limits:
                        parse_error = ("E-RESOURCE",
                                       "資源上限を超えています",
                                       {"limits": sorted(set(limits))})
                    else:
                        sheets = {manifest_data["sheet_kind"]: records}
        else:
            parse_error = ("E-TEMPLATE",
                           "受付できるのは .xlsx と白名单 .csv のみです",
                           None)

        # Phase 3: template eligibility, staging rows, validation.
        def phase3(db):
            job = job_or_404(db, job_id, lock=True)
            if parse_error is not None:
                code, message, detail = parse_error
                fail_job_parse(db, actor, job, code, message, detail)
                return {"job_id": job_id, "file_seq": file_seq,
                        "job_status": "PARSE_FAILED",
                        "error_code": code}
            template = find_template(db, template_ref["template_code"],
                                     template_ref["template_version"])
            if template is None or template["eligibility"] != "ELIGIBLE":
                fail_job_parse(
                    db, actor, job, "E-TEMPLATE",
                    "模板が存在しないか WITHDRAWN です",
                    {"template_code": template_ref["template_code"],
                     "template_version":
                         template_ref["template_version"]})
                return {"job_id": job_id, "file_seq": file_seq,
                        "job_status": "PARSE_FAILED",
                        "error_code": "E-TEMPLATE"}
            if job["status"] == "RECEIVED":
                transition_job(db, actor, job, "PARSING")
            sheet_kinds = _loads(template["sheet_kinds"]) or {}
            created_rows = 0
            for kind, records in sheets.items():
                category = sheet_kinds.get(kind) or KIND_CATEGORY[kind]
                mapping = job_mapping(db, job, kind)
                key_column = KEY_COLUMNS[kind]
                for index, record in enumerate(records, start=1):
                    source_key = record.get(key_column)
                    if source_key is not None:
                        source_key = str(source_key)
                    if not source_key and kind == "M4":
                        source_key = "{}+{}+{}".format(
                            record.get("部屋キー"), record.get("所有者キー"),
                            record.get("効力開始日"))
                    insert(db, actor, "import_staging_rows", {
                        "job_id": job_id,
                        "file_seq": file_seq,
                        "sheet_kind": kind,
                        "row_no": index,
                        "source_record_key": source_key or "",
                        "object_category": category,
                        "raw_payload": _canonical(record),
                        "normalized_payload": _canonical(record),
                        "payload_hash": _payload_hash(record),
                        "row_status": "RECEIVED",
                        "candidate_flag": 0,
                    })
                    created_rows += 1
            transition_job(db, actor, job, "VALIDATING")
            summary = validate_job_rows(db, actor, job, template)
            transition_job(db, actor, job, "VALIDATION_DONE")
            audit106(db, actor, "g106.jobs.file_validated",
                     "onboarding_import_jobs", job_id,
                     ref=f"rows={created_rows}")
            return {"job_id": job_id, "file_seq": file_seq,
                    "job_status": "VALIDATION_DONE",
                    "rows_created": created_rows,
                    "validation": summary}
        return write(phase3)

    @router.post("/jobs/{job_id}/validate",
                 dependencies=[Depends(g106_write)])
    def revalidate_job(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] not in ("VALIDATION_DONE", "VALIDATING",
                                     "PARSE_FAILED"):
                conflict("E-FILE-STATE: 再校验できる job 状態では"
                         "ありません")
            template = find_template(db, job["template_code"],
                                     job["template_version"])
            summary = validate_job_rows(db, actor, job, template)
            audit106(db, actor, "g106.jobs.revalidate",
                     "onboarding_import_jobs", job_id)
            return {"job_id": job_id, "validation": summary}
        return write(operation)

    # -- share gate evaluation (spec 5.3) -----------------------------------
    @router.post("/share-gate/evaluate",
                 dependencies=[Depends(g106_write)])
    def evaluate_share_gate(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("unit_id", "start_date", "end_date"),
                         required=("unit_id", "start_date"))
        if not _is_int(values["unit_id"]):
            invalid("unit_id は整数で指定してください")
        try:
            start = date.fromisoformat(str(values["start_date"])[:10])
            end = (date.fromisoformat(str(values["end_date"])[:10])
                   if values.get("end_date") else None)
        except ValueError:
            invalid("日付が正しくありません")

        def operation(db):
            unit = db.execute(
                "SELECT id FROM units WHERE tenant_id=? AND id=?",
                (TENANT_ID, values["unit_id"])).fetchone()
            if unit is None:
                raise HTTPException(404, "対象データが見つかりません")
            violations = share_gate_violations(
                db, TENANT_ID, values["unit_id"], start, end)
            return {"allowed": not violations, "violations": violations}
        return write(operation)


    app.include_router(router)
