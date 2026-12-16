"""G1-06 B1 live suite: import foundation (spec sections 1.2 / 1.3 /
2.1-2.5).

Coverage, per the B1 build brief section 2.3 check list:
- plan approval validation (four states of section 1.2);
- source namespace registration gate (unregistered / RETIRED / ok);
- job creation (duplicate job_code, OPENING date mismatch);
- the section 2.3 state machine: every legal edge exercised at least
  once, illegal edges sampled (RECEIVED->POSTED, POSTING->POSTED
  direct, cancel after POSTING, POSTED->POSTING, DRY_RUN_DONE->
  APPROVED skip), every transition audited;
- job_executions semantics (1.3): duplicate trigger returns the
  existing logical execution, attempts append without overwriting,
  (key, attempt) UNIQUE, single RUNNING per key, stale RUNNING swept
  to UNKNOWN;
- MASTER posting: roots + receipt + POSTED + evidence archive,
  idempotent re-import, payload conflict (full rollback, E-DUP-ROOT,
  POST_FAILED);
- IM-E01: REVOKED root re-imported with its original payload appends
  a RESTORE correction, never a second root;
- IM-E02: two jobs posting the same source key concurrently -- at
  most one registers the root, the other is an idempotent hit;
- IM-E03 + the 2.4 protocol: (a) COMMITTED after a post-commit crash
  fixture, (b) ROLLED_BACK with termination proof and no traces,
  (c) proof_pending while the termination proof cannot be established
  (execution still RUNNING; execution final but its worker connection
  still holds a live transaction), (d) fencing: the old attempt loses
  posting eligibility after the generation advances, (e) an
  established POSTED is never overwritten by resolve;
- POST_FAILED branches (unchanged input -> APPROVED, changed input ->
  APPROVAL_EXPIRED) and approval expiry on input change.

Self-assigned B1 error codes (section 8 catalogue is B5 scope) are
asserted by substring of the error detail.
"""
import json
import subprocess
import sys
import threading
import time
import uuid

sys.path.insert(0, ".")
import g104harness as h

G106 = "/api/rental/g106"

# Non-JSON error surfaces must surface as a failed check, not as a
# suite crash, so red runs can be counted in full (B5 calibre).
_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once


class _B(dict):
    """Response body whose missing keys read as None, so a red run
    records FAILs instead of crashing on absent endpoints."""

    def __missing__(self, key):
        return None


_orig_client_call = h.Client.call


def _wrapped_call(self, method, path, payload=None):
    status, body = _orig_client_call(self, method, path, payload)
    if isinstance(body, dict) and not isinstance(body, _B):
        body = _B(body)
    return status, body


h.Client.call = _wrapped_call

h.guard_environment()
manager = h.demo(2)          # user 2, manager
exec_c = h.guest()           # user 4, executive

TAG = uuid.uuid4().hex[:8]
SYSTEM = f"PREV-{TAG}"


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience: a missing
        return ""        # table / row reads as an empty result


def sql_ok(statement):
    try:
        h.sql(statement)
        return True
    except Exception:  # noqa: BLE001
        return False


def detail_of(body):
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("error") or "")
    return str(body)


def mk_plan(scopes=None, code=None):
    code = code or f"PLN-{TAG}-{uuid.uuid4().hex[:6]}"
    if scopes is None:
        scopes = {
            "BUILDING": {"status": "REQUIRED",
                         "identity_keys": ["BLD-1", "BLD-2"]},
            "OPENING_ACCOUNTS": {"status": "NOT_APPLICABLE",
                                 "reason": "no opening balances"},
        }
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "Fixture Customer KK",
        "cutoff_date": "2026-03-31", "first_open_month": "2026-04-01",
        "required_scopes": scopes})
    return body.get("id", -1) if isinstance(body, dict) else -1


def approve_plan(plan_id):
    return exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})


def good_plan():
    plan_id = mk_plan()
    approve_plan(plan_id)
    return plan_id


def mk_namespace(name):
    status, body = exec_c.call("POST", f"{G106}/source-namespaces", {
        "source_system": SYSTEM, "name": name,
        "description": "fixture namespace"})
    return body.get("id", -1) if isinstance(body, dict) else -1


def mk_job(plan_id, namespace, *, track="MASTER", code=None,
           declared=None, cutoff=None, first_month=None):
    code = code or f"IMP-20261212-{uuid.uuid4().hex[:6]}"
    payload = {
        "job_code": code, "plan_id": plan_id, "track": track,
        "source_system": SYSTEM, "source_namespace": namespace,
        "source_description": "fixture ledger 2026-12-12",
        "template_code": "STD", "template_version": 1,
        "file_set": {"files": [{"name": "fixture.xlsx", "rows": 3}]},
    }
    if declared is not None:
        payload["declared_totals"] = declared
    if cutoff is not None:
        payload["cutoff_date"] = cutoff
    if first_month is not None:
        payload["first_open_month"] = first_month
    return manager.call("POST", f"{G106}/jobs", payload)


def good_job(plan_id, namespace, **kw):
    status, body = mk_job(plan_id, namespace, **kw)
    return body.get("id", -1) if isinstance(body, dict) else -1


def transition(job_id, to_status, client=None, **extra):
    payload = {"to_status": to_status}
    payload.update(extra)
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/transition", payload)


def walk(job_id, *states):
    for state in states:
        transition(job_id, state)


def walk_to_approved(job_id):
    walk(job_id, "PARSING", "VALIDATING", "VALIDATION_DONE",
         "DRY_RUNNING", "DRY_RUN_DONE", "APPROVAL_PENDING", "APPROVED")


def add_row(job_id, *, row_no, key, payload, category="BUILDING",
            target_type="BUILDING", target_id=101, candidate=True):
    status, body = manager.call(
        "POST", f"{G106}/jobs/{job_id}/staging-rows", {
            "file_seq": 1, "sheet_kind": "MASTER", "row_no": row_no,
            "source_record_key": key, "object_category": category,
            "raw_payload": payload, "candidate_flag": candidate,
            "target_entity_type": target_type,
            "target_entity_id": target_id,
            "row_status": "VALIDATED", "disposition": "POST"})
    return body.get("id", -1) if isinstance(body, dict) else -1


def job_status(job_id):
    return sql1("SELECT status FROM onboarding_import_jobs "
                f"WHERE tenant_id=1 AND id={job_id}")


def execute(job_id, client=None, **kw):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/execute-posting", kw)


def resolve(job_id):
    return manager.call(
        "POST", f"{G106}/jobs/{job_id}/resolve-post-unknown", {})


# ---------------------------------------------------------------- plans
plan_bad = mk_plan(scopes={
    "BUILDING": {"status": "REQUIRED", "control_count": 3,
                 "control_amount": 100000}})
status, body = approve_plan(plan_bad)
check("plan: REQUIRED scope with only counts/amounts is refused "
      "(E-PLAN-CRITERIA)", status == 422
      and "E-PLAN-CRITERIA" in detail_of(body), f"{status} {body}")
check("plan: refused plan stays DRAFT",
      sql1("SELECT status FROM onboarding_plans "
           f"WHERE id={plan_bad}") == "DRAFT")

plan_all_na = mk_plan(scopes={
    "BUILDING": {"status": "NOT_APPLICABLE", "reason": "none"},
    "PARTY": {"status": "NOT_APPLICABLE", "reason": "none"}})
status, body = approve_plan(plan_all_na)
check("plan: all-NOT_APPLICABLE plan cannot be approved (E-PLAN-ALL-NA)",
      status == 422 and "E-PLAN-ALL-NA" in detail_of(body),
      f"{status} {body}")

plan_na_noreason = mk_plan(scopes={
    "BUILDING": {"status": "REQUIRED", "identity_keys": ["B1"]},
    "PARTY": {"status": "NOT_APPLICABLE"}})
status, body = approve_plan(plan_na_noreason)
check("plan: NOT_APPLICABLE without reason is refused (E-PLAN-NA-REASON)",
      status == 422 and "E-PLAN-NA-REASON" in detail_of(body),
      f"{status} {body}")

plan_ok = mk_plan()
status, body = approve_plan(plan_ok)
check("plan: plan with identity criteria approves to IN_PROGRESS with "
      "approver recorded", status == 200
      and body["status"] == "IN_PROGRESS"
      and sql1("SELECT COUNT(*) FROM onboarding_plans WHERE "
               f"id={plan_ok} AND approved_by IS NOT NULL "
               "AND approved_at IS NOT NULL") == "1",
      f"{status} {body}")

# ------------------------------------------------------------ namespaces
status, body = mk_job(plan_ok, f"NS-UNKNOWN-{TAG}")
check("namespace: job with unregistered namespace is refused "
      "(E-NS-UNREGISTERED)", status == 422
      and "E-NS-UNREGISTERED" in detail_of(body), f"{status} {body}")

ns_retired = mk_namespace(f"NS-RET-{TAG}")
status, body = exec_c.call(
    "POST", f"{G106}/source-namespaces/{ns_retired}/retire", {})
status, body = mk_job(plan_ok, f"NS-RET-{TAG}")
check("namespace: job with RETIRED namespace is refused (E-NS-RETIRED)",
      status == 422 and "E-NS-RETIRED" in detail_of(body),
      f"{status} {body}")

NS = f"NS-MAIN-{TAG}"
mk_namespace(NS)
status, body = mk_job(plan_ok, NS)
check("namespace: job with ACTIVE registered namespace is created "
      "in RECEIVED", status == 201 and body["status"] == "RECEIVED",
      f"{status} {body}")

# ------------------------------------------------------------------ jobs
dup_code = f"IMP-DUP-{TAG}"
status, _ = mk_job(plan_ok, NS, code=dup_code)
status, body = mk_job(plan_ok, NS, code=dup_code)
check("job: duplicate job_code is refused", status == 409,
      f"{status} {body}")

status, body = mk_job(plan_ok, NS, track="OPENING",
                      cutoff="2026-03-30", first_month="2026-04-01")
check("job: OPENING cutoff inconsistent with plan is refused "
      "(E-JOB-OPENING-DATES)", status == 422
      and "E-JOB-OPENING-DATES" in detail_of(body), f"{status} {body}")

# ---------------------------------------------------------- state machine
sm_job = good_job(plan_ok, NS)
legal_walk = ["PARSING", "VALIDATING", "VALIDATION_DONE", "DRY_RUNNING",
              "DRY_RUN_DONE", "VALIDATION_DONE", "DRY_RUNNING",
              "DRY_RUN_DONE", "APPROVAL_PENDING", "APPROVAL_REJECTED",
              "DRY_RUN_DONE", "APPROVAL_PENDING", "APPROVED"]
for target in legal_walk:
    status, body = transition(sm_job, target)
    check(f"state machine: legal edge -> {target} "
          f"(walk step {legal_walk.index(target) + 1})",
          status == 200 and body["status"] == target,
          f"{status} {body}")
audit_n = sql1(
    "SELECT COUNT(*) FROM audit_events WHERE "
    "action='g106.jobs.transition' AND object_id=" + str(sm_job))
check("state machine: every transition wrote an audit event",
      audit_n == str(len(legal_walk)), audit_n)

fresh_job = good_job(plan_ok, NS)
status, body = transition(fresh_job, "POSTED")
check("state machine: RECEIVED->POSTED is refused (E-POST-DIRECT)",
      status == 409 and "E-POST-DIRECT" in detail_of(body)
      and job_status(fresh_job) == "RECEIVED", f"{status} {body}")

status, body = transition(sm_job, "POSTING")
check("state machine: APPROVED->POSTING via generic transition is "
      "refused (E-POST-VIA-EXECUTE)", status == 409
      and "E-POST-VIA-EXECUTE" in detail_of(body)
      and job_status(sm_job) == "APPROVED", f"{status} {body}")

status, body = transition(sm_job, "VALIDATION_DONE")
check("state machine: APPROVED->VALIDATION_DONE is refused "
      "(E-TRANSITION)", status == 409
      and "E-TRANSITION" in detail_of(body)
      and job_status(sm_job) == "APPROVED", f"{status} {body}")

skip_job = good_job(plan_ok, NS)
walk(skip_job, "PARSING", "VALIDATING", "VALIDATION_DONE",
     "DRY_RUNNING", "DRY_RUN_DONE")
status, body = transition(skip_job, "APPROVED")
check("state machine: DRY_RUN_DONE->APPROVED skip is refused",
      status == 409 and job_status(skip_job) == "DRY_RUN_DONE",
      f"{status} {body}")

posting_job = good_job(plan_ok, NS)
sql1("UPDATE onboarding_import_jobs SET status='POSTING' "
     f"WHERE id={posting_job}")
status, body = transition(posting_job, "CANCELLED")
check("state machine: CANCELLED after POSTING is refused",
      status == 409 and job_status(posting_job) == "POSTING",
      f"{status} {body}")
status, body = transition(posting_job, "POSTED")
check("state machine: POSTING->POSTED direct transition is refused "
      "(E-POST-DIRECT)", status == 409
      and "E-POST-DIRECT" in detail_of(body)
      and job_status(posting_job) == "POSTING", f"{status} {body}")

# ---------------------------------------------------------- job_executions
key1 = f"exec-{TAG}-a"
status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-A",
    "idempotency_key": key1})
_ex1 = body.get("execution") or {}
check("executions: first acquire creates attempt 1 RUNNING",
      status == 200 and body["created"] is True
      and _ex1.get("attempt_no") == 1
      and _ex1.get("status") == "RUNNING", f"{status} {body}")
attempt1_id = (body.get("execution") or {}).get("id", -1)

status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-A",
    "idempotency_key": key1})
check("executions: duplicate trigger returns the existing logical "
      "execution (no new attempt)", status == 200
      and body["created"] is False
      and (body.get("execution") or {}).get("id") == attempt1_id
      and sql1("SELECT COUNT(*) FROM job_executions WHERE "
               f"tenant_id=1 AND idempotency_key='{key1}'") == "1",
      f"{status} {body}")

status, body = manager.call(
    "POST", f"{G106}/executions/{attempt1_id}/finish",
    {"status": "FAILED"})
status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-A",
    "idempotency_key": key1})
check("executions: retry after FAILED appends attempt 2 and keeps "
      "attempt 1 untouched", status == 200 and body["created"] is True
      and (body.get("execution") or {}).get("attempt_no") == 2
      and sql1("SELECT status FROM job_executions "
               f"WHERE id={attempt1_id}") == "FAILED"
      and sql1("SELECT COUNT(*) FROM job_executions WHERE "
               f"tenant_id=1 AND idempotency_key='{key1}'") == "2",
      f"{status} {body}")

dup_ok = not sql_ok(
    "INSERT INTO job_executions (tenant_id, execution_id, "
    "job_kind, job_ref, idempotency_key, attempt_no, status) "
    f"VALUES (1, UUID(), 'IMPORT_POSTING', 'JOB-A', '{key1}', 2, "
    "'QUEUED')")
check("executions: UNIQUE(tenant, idempotency_key, attempt_no) holds "
      "at DB level", dup_ok)

key2 = f"exec-{TAG}-b"
status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-B",
    "idempotency_key": key2})
attempt_b = (body.get("execution") or {}).get("id", -1)
status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-B",
    "idempotency_key": key2})
check("executions: only one RUNNING attempt per key (second acquire "
      "returns the same attempt)", status == 200
      and body["created"] is False
      and (body.get("execution") or {}).get("id") == attempt_b,
      f"{status} {body}")

sql1("UPDATE job_executions SET started_at = UTC_TIMESTAMP() - "
     f"INTERVAL 1000 SECOND WHERE id={attempt_b}")
status, body = manager.call("POST", f"{G106}/executions/sweep-stale", {})
check("executions: stale RUNNING is swept to UNKNOWN with audit",
      status == 200 and attempt_b in (body.get("swept") or [])
      and sql1("SELECT status FROM job_executions "
               f"WHERE id={attempt_b}") == "UNKNOWN"
      and sql1("SELECT COUNT(*) FROM audit_events WHERE "
               "action='g106.executions.stale_unknown' AND "
               f"object_id={attempt_b}") == "1", f"{status} {body}")

# H-6 (G1-07 hygiene batch, O-B1-7): the recovery path after a sweep.
# The swept attempt is final (UNKNOWN; nothing auto-reruns, spec
# 1.3), but the logical execution must be re-acquirable as a NEW
# attempt so the work can be reprocessed, and a fresh RUNNING attempt
# must never be swept. Both directions were previously unchecked.
status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-B",
    "idempotency_key": key2})
check("executions: after sweep to UNKNOWN the key re-acquires as a "
      "new attempt (recovery path); swept attempt stays UNKNOWN",
      status == 200 and body["created"] is True
      and (body.get("execution") or {}).get("attempt_no") == 2
      and (body.get("execution") or {}).get("id") != attempt_b
      and sql1("SELECT status FROM job_executions "
               f"WHERE id={attempt_b}") == "UNKNOWN"
      and sql1("SELECT COUNT(*) FROM job_executions WHERE "
               f"tenant_id=1 AND idempotency_key='{key2}'") == "2",
      f"{status} {body}")
key3 = f"exec-{TAG}-c"
status, body = manager.call("POST", f"{G106}/executions/acquire", {
    "job_kind": "IMPORT_POSTING", "job_ref": "JOB-C",
    "idempotency_key": key3})
attempt_c = (body.get("execution") or {}).get("id", -1)
# Pin the attempt's start onto the sweep's own clock: the app writes
# started_at under FAKETIME while the sweep compares against MySQL
# UTC_TIMESTAMP(), so an unpinned row would look stale for clock-skew
# reasons alone. Setting started_at to the sweep clock's present
# makes the 900 s threshold itself the thing under test (the same
# SQL-aging technique the stale case above uses, in reverse).
sql1("UPDATE job_executions SET started_at = UTC_TIMESTAMP() "
     f"WHERE id={attempt_c}")
status, body = manager.call("POST", f"{G106}/executions/sweep-stale", {})
check("executions: a fresh RUNNING attempt is not swept (only stale "
      "attempts are)",
      status == 200 and attempt_c not in (body.get("swept") or [])
      and sql1("SELECT status FROM job_executions "
               f"WHERE id={attempt_c}") == "RUNNING",
      f"{status} {body}")

# ------------------------------------------------------------ posting base
p1 = good_job(plan_ok, NS, declared={"candidate_rows": 2})
r1 = add_row(p1, row_no=1, key="BLD-001", payload={"name": "Alpha"})
r2 = add_row(p1, row_no=2, key="PTY-001", payload={"name": "Owner P"},
             category="PARTY", target_type="PARTY", target_id=201)
add_row(p1, row_no=3, key="BLD-999", payload={"name": "Draft"},
        candidate=False)
walk_to_approved(p1)
status, body = execute(p1)
check("posting: MASTER job posts (roots + receipt + POSTED)",
      status == 200 and body["registered"] == 2
      and job_status(p1) == "POSTED", f"{status} {body}")
root1 = sql1("SELECT id FROM master_source_registry WHERE tenant_id=1 "
             f"AND source_identity_key='{SYSTEM}:{NS}:BUILDING:BLD-001'")
check("posting: root registered with the staging row payload hash",
      root1 not in ("", "None")
      and sql1("SELECT initial_payload_hash FROM master_source_registry "
               f"WHERE id={root1}")
      == sql1(f"SELECT payload_hash FROM import_staging_rows WHERE id={r1}"))
check("posting: receipt written with counts and declared control totals",
      sql1("SELECT COUNT(*) FROM posting_receipts WHERE tenant_id=1 "
           f"AND job_id={p1} AND registered_count=2 AND total_count=2 "
           "AND idempotent_count=0") == "1")
check("posting: only candidate rows are archived as evidence",
      sql1("SELECT COUNT(*) FROM import_evidence_archive "
           f"WHERE tenant_id=1 AND job_id={p1}") == "2")
check("posting: attempt SUCCEEDED with the generation fixed at creation",
      sql1("SELECT COUNT(*) FROM job_executions WHERE tenant_id=1 "
           f"AND job_ref=(SELECT job_code FROM onboarding_import_jobs "
           f"WHERE id={p1}) AND status='SUCCEEDED' "
           "AND posting_generation=1") == "1")

p2 = good_job(plan_ok, NS, declared={"candidate_rows": 2})
add_row(p2, row_no=1, key="BLD-001", payload={"name": "Alpha"})
add_row(p2, row_no=2, key="PTY-001", payload={"name": "Owner P"},
        category="PARTY", target_type="PARTY", target_id=201)
walk_to_approved(p2)
status, body = execute(p2)
check("posting: same key + same payload + same target is an "
      "idempotent hit (no new roots)", status == 200
      and body["idempotent"] == 2 and body["registered"] == 0
      and sql1("SELECT COUNT(*) FROM master_source_registry "
               "WHERE tenant_id=1") == "2", f"{status} {body}")

p3 = good_job(plan_ok, NS, declared={"candidate_rows": 1})
add_row(p3, row_no=1, key="BLD-001", payload={"name": "CHANGED"})
walk_to_approved(p3)
status, body = execute(p3)
check("posting: same key + different payload is refused E-DUP-ROOT",
      status == 409 and "E-DUP-ROOT" in detail_of(body),
      f"{status} {body}")
check("posting: conflict rolls back fully (job POST_FAILED, no root / "
      "receipt / archive added)", job_status(p3) == "POST_FAILED"
      and sql1("SELECT COUNT(*) FROM master_source_registry "
               "WHERE tenant_id=1") == "2"
      and sql1("SELECT COUNT(*) FROM posting_receipts WHERE "
               f"tenant_id=1 AND job_id={p3}") == "0"
      and sql1("SELECT COUNT(*) FROM import_evidence_archive WHERE "
               f"tenant_id=1 AND job_id={p3}") == "0"
      and sql1("SELECT COUNT(*) FROM import_errors WHERE tenant_id=1 "
               f"AND job_id={p3} AND error_code='E-DUP-ROOT'") == "1")

status, body = transition(p3, "APPROVED")
check("posting: POST_FAILED -> APPROVED when the input is unchanged",
      status == 200 and body["status"] == "APPROVED", f"{status} {body}")
row3 = sql1("SELECT id FROM import_staging_rows WHERE "
            f"tenant_id=1 AND job_id={p3}")
status, body = manager.call(
    "POST", f"{G106}/jobs/{p3}/staging-rows/{row3}/revise",
    {"normalized_payload": {"name": "CHANGED-AGAIN"}})
status, body = execute(p3)
check("approval expiry: input change after approval blocks POSTING "
      "and expires the approval (E-APPROVAL-EXPIRED)",
      status == 409 and "E-APPROVAL-EXPIRED" in detail_of(body)
      and job_status(p3) == "APPROVAL_EXPIRED", f"{status} {body}")

p4 = good_job(plan_ok, NS, declared={"candidate_rows": 1})
r4 = add_row(p4, row_no=1, key="PTY-001", payload={"name": "DIFFERENT"},
             category="PARTY", target_type="PARTY", target_id=201)
walk_to_approved(p4)
status, body = execute(p4)
status, body = manager.call(
    "POST", f"{G106}/jobs/{p4}/staging-rows/{r4}/revise",
    {"normalized_payload": {"name": "DIFFERENT-2"}})
status, body = transition(p4, "APPROVED")
check("posting: POST_FAILED -> APPROVAL_EXPIRED when the input changed",
      status == 200 and body["status"] == "APPROVAL_EXPIRED",
      f"{status} {body}")

p5 = good_job(plan_ok, NS)
r5 = add_row(p5, row_no=1, key="BLD-555", payload={"name": "Pending"})
walk(p5, "PARSING", "VALIDATING", "VALIDATION_DONE", "DRY_RUNNING",
     "DRY_RUN_DONE", "APPROVAL_PENDING")
status, body = manager.call(
    "POST", f"{G106}/jobs/{p5}/staging-rows/{r5}/revise",
    {"normalized_payload": {"name": "Pending-Changed"}})
status, body = transition(p5, "APPROVED")
check("approval expiry: input change while APPROVAL_PENDING expires "
      "the approval instead of approving", status == 409
      and "E-APPROVAL-EXPIRED" in detail_of(body)
      and job_status(p5) == "APPROVAL_EXPIRED", f"{status} {body}")

# ------------------------------------------------------------- OPENING scope
o1 = good_job(plan_ok, NS, track="OPENING", cutoff="2026-03-31",
              first_month="2026-04-01", declared={"candidate_rows": 1})
add_row(o1, row_no=1, key="ACC-001", payload={"balance": 100},
        category="BUILDING", target_type="BUILDING", target_id=101)
walk_to_approved(o1)
status, body = execute(o1)
check("posting scope: OPENING job with candidate rows is refused "
      "E-DECLARATION-MISSING and stays APPROVED (B4 boundary check, "
      "expectation updated in B5 per the B4 verdict: the section 7.6 "
      "declaration gate now precedes the scope outcome)", status == 422
      and "E-DECLARATION-MISSING" in detail_of(body)
      and job_status(o1) == "APPROVED", f"{status} {body}")

o2 = good_job(plan_ok, NS, track="OPENING", cutoff="2026-03-31",
              first_month="2026-04-01", declared={"candidate_rows": 0})
walk_to_approved(o2)
status, body = execute(o2)
check("posting scope: zero-candidate OPENING job passes receipt + "
      "POSTED", status == 200 and job_status(o2) == "POSTED"
      and sql1("SELECT COUNT(*) FROM posting_receipts WHERE "
               f"tenant_id=1 AND job_id={o2} AND total_count=0") == "1",
      f"{status} {body}")

# ------------------------------------------------------------------ IM-E01
status, body = exec_c.call(
    "POST", f"{G106}/registry/roots/{root1}/revoke", {})
p6 = good_job(plan_ok, NS, declared={"candidate_rows": 1})
add_row(p6, row_no=1, key="BLD-001", payload={"name": "Alpha"})
walk_to_approved(p6)
status, body = execute(p6)
check("IM-E01: re-import after REVOKED restores the original root "
      "(no second root, RESTORE correction appended)",
      status == 200 and body["restored"] == 1
      and sql1("SELECT COUNT(*) FROM master_source_registry WHERE "
               "tenant_id=1 AND source_identity_key="
               f"'{SYSTEM}:{NS}:BUILDING:BLD-001'") == "1"
      and sql1("SELECT COUNT(*) FROM master_source_corrections WHERE "
               f"tenant_id=1 AND root_registry_id={root1} "
               "AND kind='RESTORE' AND after_payload_hash="
               "(SELECT initial_payload_hash FROM master_source_registry "
               f"WHERE id={root1})") == "1", f"{status} {body}")

# ------------------------------------------------------------------ IM-E02
p7a = good_job(plan_ok, NS, declared={"candidate_rows": 1})
add_row(p7a, row_no=1, key="BLD-777", payload={"name": "Race"})
walk_to_approved(p7a)
p7b = good_job(plan_ok, NS, declared={"candidate_rows": 1})
add_row(p7b, row_no=1, key="BLD-777", payload={"name": "Race"})
walk_to_approved(p7b)
results = {}

def run_execute(tag, job_id):
    try:
        client = h.demo(2)
        results[tag] = execute(job_id, client=client)
    except Exception as exc:  # noqa: BLE001 - red-run resilience
        results[tag] = (0, {"error": str(exc)})

threads = [threading.Thread(target=run_execute, args=("a", p7a)),
           threading.Thread(target=run_execute, args=("b", p7b))]
for t in threads:
    t.start()
for t in threads:
    t.join(h.THREAD_JOIN_TIMEOUT)
check("IM-E02: concurrent posting of one source key registers exactly "
      "one root", sql1("SELECT COUNT(*) FROM master_source_registry "
                       "WHERE tenant_id=1 AND source_identity_key="
                       f"'{SYSTEM}:{NS}:BUILDING:BLD-777'") == "1")
check("IM-E02: both jobs settle (one registered, the other idempotent)",
      results.get("a", (0, {}))[0] == 200
      and results.get("b", (0, {}))[0] == 200
      and sorted([(results.get("a", (0, {}))[1] or {}).get(
                      "registered", -1),
                  (results.get("b", (0, {}))[1] or {}).get(
                      "registered", -1)]) == [0, 1]
      and job_status(p7a) == "POSTED" and job_status(p7b) == "POSTED",
      f"{results}")

# ------------------------------------------------------------------ IM-E03
# (a) COMMITTED: p1 committed (receipt + roots + SUCCEEDED attempt);
# fixture the job back to POST_UNKNOWN as a crash observer would see it.
sql1(f"UPDATE onboarding_import_jobs SET status='POST_UNKNOWN' WHERE id={p1}")
status, body = resolve(p1)
check("IM-E03a: resolve identifies COMMITTED from the receipt and "
      "restores POSTED without double posting",
      status == 200 and body["result"] == "COMMITTED"
      and job_status(p1) == "POSTED"
      and sql1("SELECT COUNT(*) FROM posting_receipts WHERE "
               f"tenant_id=1 AND job_id={p1}") == "1"
      and sql1("SELECT posting_generation FROM onboarding_import_jobs "
               f"WHERE id={p1}") == "2", f"{status} {body}")

# (e) resolve never overwrites an established POSTED.
status, body = resolve(p2)
check("IM-E03e: resolve on a POSTED job is a no-op",
      status == 200 and body["result"] == "not_applicable"
      and job_status(p2) == "POSTED"
      and sql1("SELECT posting_generation FROM onboarding_import_jobs "
               f"WHERE id={p2}") == "1", f"{status} {body}")

# (b) ROLLED_BACK: final execution record, no receipt / roots / archive.
u2 = good_job(plan_ok, NS, declared={"candidate_rows": 0})
walk_to_approved(u2)
u2_hash = sql1("SELECT approval_package_hash FROM onboarding_import_jobs "
               f"WHERE id={u2}")
u2_code = sql1(f"SELECT job_code FROM onboarding_import_jobs WHERE id={u2}")
sql1(f"UPDATE onboarding_import_jobs SET status='POST_UNKNOWN' WHERE id={u2}")
sql1("INSERT INTO job_executions (tenant_id, execution_id, job_kind, "
     "job_ref, idempotency_key, attempt_no, status, started_at, "
     "finished_at, posting_generation, worker_connection_id) VALUES "
     f"(1, UUID(), 'IMPORT_POSTING', '{u2_code}', '{u2_code}:{u2_hash}', "
     "1, 'FAILED', UTC_TIMESTAMP(), UTC_TIMESTAMP(), 1, 999999001)")
u2_attempt = sql1("SELECT id FROM job_executions WHERE tenant_id=1 "
                  f"AND idempotency_key='{u2_code}:{u2_hash}'")
status, body = resolve(u2)
check("IM-E03b: resolve with termination proof and no traces judges "
      "ROLLED_BACK -> POST_FAILED, generation advances",
      status == 200 and body["result"] == "ROLLED_BACK"
      and job_status(u2) == "POST_FAILED"
      and sql1("SELECT posting_generation FROM onboarding_import_jobs "
               f"WHERE id={u2}") == "2", f"{status} {body}")

# (d) fencing: the old attempt (fixed generation 1) has lost eligibility.
status, body = execute(u2, attempt_id=int(u2_attempt)
                       if str(u2_attempt).isdigit() else -1)
check("IM-E03d: old attempt is fenced out after the generation "
      "advanced (E-FENCED)", status == 409
      and "E-FENCED" in detail_of(body)
      and job_status(u2) == "POST_FAILED", f"{status} {body}")

# (c1) proof_pending: execution record still RUNNING.
u3 = good_job(plan_ok, NS, declared={"candidate_rows": 0})
walk_to_approved(u3)
u3_hash = sql1("SELECT approval_package_hash FROM onboarding_import_jobs "
               f"WHERE id={u3}")
u3_code = sql1(f"SELECT job_code FROM onboarding_import_jobs WHERE id={u3}")
sql1(f"UPDATE onboarding_import_jobs SET status='POST_UNKNOWN' WHERE id={u3}")
sql1("INSERT INTO job_executions (tenant_id, execution_id, job_kind, "
     "job_ref, idempotency_key, attempt_no, status, started_at, "
     "posting_generation, worker_connection_id) VALUES "
     f"(1, UUID(), 'IMPORT_POSTING', '{u3_code}', '{u3_code}:{u3_hash}', "
     "1, 'RUNNING', UTC_TIMESTAMP(), 1, 999999002)")
status, body = resolve(u3)
check("IM-E03c: RUNNING execution record means no termination proof "
      "(proof_pending, job stays POST_UNKNOWN, no auto retry)",
      status == 200 and body["result"] == "proof_pending"
      and job_status(u3) == "POST_UNKNOWN", f"{status} {body}")

# (c2) proof_pending: execution final but its worker connection still
# holds a live transaction.
u4 = good_job(plan_ok, NS, declared={"candidate_rows": 0})
walk_to_approved(u4)
u4_hash = sql1("SELECT approval_package_hash FROM "
               f"onboarding_import_jobs WHERE id={u4}")
u4_code = sql1("SELECT job_code FROM onboarding_import_jobs "
               f"WHERE id={u4}")
sleeper = subprocess.Popen(
    ["docker", "exec", h.MYSQL_CONTAINER, "mysql",
     f"-u{h.DB_USER}", f"-p{h.DB_PASS}", h.DB_NAME, "-e",
     "START TRANSACTION; INSERT INTO import_errors (tenant_id, job_id, "
     f"error_code, message) VALUES (1, {u4}, 'FIXTURE', 'sleeper'); "
     "SELECT SLEEP(60)"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
live_tid = ""
try:
    deadline = time.time() + 30
    while time.time() < deadline:
        live_tid = sql1(
            "SELECT trx_mysql_thread_id FROM "
            "information_schema.innodb_trx ORDER BY trx_started LIMIT 1")
        if live_tid:
            break
        time.sleep(1)
    sql1("UPDATE onboarding_import_jobs SET status='POST_UNKNOWN' "
         f"WHERE id={u4}")
    sql1("INSERT INTO job_executions (tenant_id, execution_id, job_kind, "
         "job_ref, idempotency_key, attempt_no, status, started_at, "
         "finished_at, posting_generation, worker_connection_id) VALUES "
         f"(1, UUID(), 'IMPORT_POSTING', '{u4_code}', "
         f"'{u4_code}:{u4_hash}', 1, 'SUCCEEDED', UTC_TIMESTAMP(), "
         f"UTC_TIMESTAMP(), 1, {live_tid or 999999003})")
    status, body = resolve(u4)
    check("IM-E03c2: final record but live worker transaction means no "
          "termination proof (proof_pending)", status == 200
          and body["result"] == "proof_pending"
          and job_status(u4) == "POST_UNKNOWN"
          and live_tid not in ("", "None"), f"{status} {body} tid={live_tid}")
finally:
    if live_tid:
        try:
            sql1(f"KILL {live_tid}")
        except Exception:  # noqa: BLE001 - sleeper may already be gone
            pass
    sleeper.terminate()

# -------------------------------------------- POSTED-state illegal edges
status, body = transition(p2, "POSTING")
check("state machine: POSTED->POSTING is refused", status == 409
      and job_status(p2) == "POSTED", f"{status} {body}")
status, body = transition(p2, "VALIDATION_DONE")
check("state machine: POSTED->VALIDATION_DONE is refused",
      status == 409 and job_status(p2) == "POSTED", f"{status} {body}")

# ------------------------------------------------------------- schema pins
check("schema: table count is 261 after v36",
      sql1("SELECT COUNT(*) FROM information_schema.TABLES WHERE "
           "TABLE_SCHEMA=DATABASE() AND TABLE_NAME<>'sc_m05_probe'")
      == "261")
check("schema: migration registry is exactly {1..36}",
      sql1("SELECT GROUP_CONCAT(version ORDER BY version) FROM "
           "rental_schema_migrations")
      == ",".join(str(i) for i in range(1, 37)))

print(f"SUMMARY pass={h.PASS_COUNT} fail={len(h.FAILURES)}")
if h.FAILURES:
    print("FAILURES: " + ", ".join(h.FAILURES))
    sys.exit(1)
