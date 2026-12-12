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

import hashlib
import json
import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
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


class _DupRoot(Exception):
    def __init__(self, source_identity_key, staging_row_id):
        super().__init__(source_identity_key)
        self.source_identity_key = source_identity_key
        self.staging_row_id = staging_row_id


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
            registered = 0
            idempotent = 0
            restored = 0
            for row in candidates:
                if (not row["object_category"]
                        or not row["target_entity_type"]
                        or row["target_entity_id"] is None):
                    raise HTTPException(
                        422, "E-POST-TARGET: 候補行に object_category / "
                             "target 回填がありません")
                key = (f"{job['source_system']}:{job['source_namespace']}:"
                       f"{row['object_category']}:"
                       f"{row['source_record_key']}")
                root = db.execute(
                    """SELECT * FROM master_source_registry
                       WHERE tenant_id=? AND source_identity_key=?
                       FOR UPDATE""",
                    (TENANT_ID, key)).fetchone()
                if root is None:
                    insert_append(db, actor, "master_source_registry", {
                        "source_identity_key": key,
                        "target_entity_type": row["target_entity_type"],
                        "target_entity_id": row["target_entity_id"],
                        "initial_payload_hash": row["payload_hash"],
                        "status": "ACTIVE",
                        "job_id": job_id,
                        "registered_at": datetime.utcnow().strftime(
                            "%Y-%m-%d %H:%M:%S.%f"),
                    })
                    registered += 1
                    continue
                current_hash = current_root_hash(db, root)
                same_target = (
                    root["target_entity_type"] == row["target_entity_type"]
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
                elif row["payload_hash"] == current_hash and same_target:
                    idempotent += 1
                else:
                    raise _DupRoot(key, row["id"])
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

    app.include_router(router)
