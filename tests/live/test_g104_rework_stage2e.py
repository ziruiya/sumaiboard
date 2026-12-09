"""RW-6 Stage 2 R3 sub-batch A: STAGE0-M25 audit protocol V2 counterexamples.

Frozen rule (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R2-20261207 s2.1):
the audit hash must cover the FINAL result/error_code; reject_audit must
write REJECTED once, in its own audit transaction, with the hash computed
over the final values -- never INSERT SUCCEEDED then UPDATE to REJECTED.

V2 hash field set (verified against the live schema/code):
  V1 fields: actor_id, actor_role, action, object_type, object_id,
             object_id_text (only when non-NULL), reason, event_at,
             previous_hash
  V2 adds:   event_type, result, error_code, request_id, before_hash,
             after_hash, hash_version (=2, bound into the hash itself)
event_type/result/error_code are populated by the writer today;
request_id/before_hash/after_hash are real audit_events columns exposed
by the audit detail API (evidence fields) that the writer leaves NULL --
V2 hashes them as NULL so any later population/tampering is detected.
Pure index/derived columns (id, chain head) are not hashed.

Version carrier: audit_events.hash_version TINYINT NOT NULL DEFAULT 1
(pre-existing rows stay V1 untouched; new rows are written as 2).
"""
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()
exec1 = h.guest()          # user 4, executive
manager = h.demo(2)        # user 2, manager

HAS_V2 = h.sql(
    "SELECT COUNT(*) FROM information_schema.COLUMNS "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='audit_events' "
    "AND COLUMN_NAME='hash_version'") == "1"


def chain_body():
    status, body = exec1.call("GET", "/api/operations/status")
    assert status == 200, (status, body)
    return body


def chain_ok():
    return chain_body().get("audit_chain") == "OK"


def get_col(event_id, column):
    value = h.sql(f"SELECT COALESCE(CAST(`{column}` AS CHAR), '<NULL>') "
                  f"FROM audit_events WHERE id={event_id}")
    return None if value == "<NULL>" else value


def set_col(event_id, column, value):
    if value is None:
        literal = "NULL"
    else:
        literal = f"'{h.sql_escape(value)}'"
    h.sql(f"UPDATE audit_events SET `{column}`={literal} WHERE id={event_id}")


def tamper_detected(event_id, column, bad_value):
    """Mutate one column directly in the DB; chain must break; restore."""
    original = get_col(event_id, column)
    set_col(event_id, column, bad_value)
    try:
        return not chain_ok()
    finally:
        set_col(event_id, column, original)


# ---------------------------------------------------------------------------
# 0. Baseline: chain healthy before probes.
# ---------------------------------------------------------------------------
h.check("M25-00 audit chain OK at start", chain_ok())

# A business-success audit written by the new writer must be V2.
guest_row = h.sql(
    "SELECT id FROM audit_events WHERE action='SAMPLE_GUEST_LOGIN' "
    "ORDER BY id DESC LIMIT 1")
h.check("M25-01 sample guest login audit exists", guest_row != "")
if HAS_V2 and guest_row:
    ver = h.sql(f"SELECT hash_version FROM audit_events WHERE id={guest_row}")
    res = h.sql(f"SELECT result FROM audit_events WHERE id={guest_row}")
    h.check("M25-02 success-path audit is V2 with result=SUCCEEDED",
            ver == "2" and res == "SUCCEEDED", f"ver={ver} result={res}")
else:
    h.check("M25-02 success-path audit is V2 with result=SUCCEEDED", False,
            "hash_version column missing (pre-V2 writer)")

# ---------------------------------------------------------------------------
# 1. Reject path: one row, final values at insert, V2.
#    Manager (not executive) activating a consent -> reject_audit.
# ---------------------------------------------------------------------------
before_max = int(h.sql("SELECT COALESCE(MAX(id),0) FROM audit_events"))
status, resp = manager.call(
    "POST", f"{h.G104}/consents/999999001/activate", {})
h.check("M25-03 manager consent activate is rejected (403)",
        status == 403, f"{status} {resp}")
rej = h.sql(
    "SELECT id FROM audit_events "
    "WHERE action='g104.consents.activate_rejected' "
    "AND object_id=999999001 ORDER BY id DESC LIMIT 1")
h.check("M25-04 rejected audit row persisted", rej != "")
rej_id = int(rej)
count = int(h.sql(
    f"SELECT COUNT(*) FROM audit_events WHERE id>{before_max} "
    "AND action='g104.consents.activate_rejected' AND object_id=999999001"))
h.check("M25-05 reject path writes exactly one audit row (no intermediate "
        "SUCCEEDED row for the same rejection)", count == 1, f"count={count}")
h.check("M25-06 rejected row result is REJECTED at rest",
        get_col(rej_id, "result") == "REJECTED",
        f"result={get_col(rej_id, 'result')}")
h.check("M25-07 rejected row error_code is G104_CONSENTS_ACTIVATE_REJECTED",
        get_col(rej_id, "error_code") == "G104_CONSENTS_ACTIVATE_REJECTED",
        f"error_code={get_col(rej_id, 'error_code')}")
if HAS_V2:
    ver = h.sql(f"SELECT hash_version FROM audit_events WHERE id={rej_id}")
    h.check("M25-08 rejected row recorded as protocol V2", ver == "2",
            f"hash_version={ver}")
else:
    h.check("M25-08 rejected row recorded as protocol V2", False,
            "hash_version column missing (pre-V2 writer)")
# Chain still verifies with result=REJECTED stored: under V2 this is only
# possible if the hash was computed over the FINAL rejected values in the
# single insert (an insert-as-SUCCEEDED + UPDATE would leave a stale hash).
h.check("M25-09 chain verifies over final REJECTED values (single-write "
        "proof)", chain_ok())

# Audit detail API must expose the protocol version. (Sample-mode
# visibility restricts detail reads to security/seed/user objects, so
# probe the guest-login row, object_type='user'.)
status, detail = exec1.call("GET", f"/api/audit-events/{guest_row}")
h.check("M25-10 audit detail exposes hash_version=2 and result=SUCCEEDED",
        status == 200 and detail.get("hash_version") == 2
        and detail.get("result") == "SUCCEEDED",
        f"{status} {detail}")

# ---------------------------------------------------------------------------
# 2. THE DEFECT: rewriting result/error_code of a REJECTED record directly
#    in the DB must break chain verification.
# ---------------------------------------------------------------------------
h.check("M25-11 DEFECT: tampering result REJECTED->SUCCEEDED is detected",
        tamper_detected(rej_id, "result", "SUCCEEDED"))
h.check("M25-12 DEFECT: tampering error_code is detected",
        tamper_detected(rej_id, "error_code", "FORGED_CODE"))
h.check("M25-13 chain OK again after restores", chain_ok())

# ---------------------------------------------------------------------------
# 3. V2: tampering ANY hashed field of a V2 record must be detected.
# ---------------------------------------------------------------------------
bad_values = {
    "actor_id": "2" if get_col(rej_id, "actor_id") != "2" else "4",
    "actor_role": "forged_role",
    "action": "g104.consents.forged",
    "object_type": "forged_type",
    "object_id": "999999002",
    "object_id_text": "forged-text",
    "reason": "{\"result\": \"REJECTED\", \"reason\": \"forged\"}",
    "event_at": "2026-11-30 13:00:00",
    "event_type": "FORGED_EVENT_TYPE",
    "request_id": "123e4567-e89b-12d3-a456-426614174000",
    "before_hash": "b" * 64,
    "after_hash": "c" * 64,
    "previous_hash": "d" * 64,
    "event_hash": "e" * 64,
}
for idx, (column, bad) in enumerate(sorted(bad_values.items()), start=14):
    h.check(f"M25-{idx} V2 tamper of {column} is detected",
            tamper_detected(rej_id, column, bad))
if HAS_V2:
    h.check("M25-28 V2 tamper of hash_version (downgrade to 1) is detected",
            tamper_detected(rej_id, "hash_version", "1"))
else:
    h.check("M25-28 V2 tamper of hash_version (downgrade to 1) is detected",
            False, "hash_version column missing (pre-V2 writer)")
h.check("M25-29 chain OK again after full tamper loop", chain_ok())

# ---------------------------------------------------------------------------
# 4. Mixed chain: a genuine V1 record (old algorithm, crafted in SQL)
#    stays verifiable, V2 records chain on top of it, the V1 coverage
#    limitation is flagged in the status output, and V1 hashed fields
#    remain protected. The V1 row's stored result deliberately disagrees
#    with its reason JSON: registered as an anomaly only, never rewritten.
# ---------------------------------------------------------------------------
head = h.sql("SELECT last_hash FROM audit_chain WHERE id=1")
v1_event = {
    "actor_id": 4,
    "actor_role": "executive",
    "action": "m25.legacy.probe",
    "object_type": "m25_probe",
    "object_id": None,
    "reason": json.dumps({"result": "SUCCEEDED", "note": "legacy"}),
    "event_at": "2026-11-30T12:00:00",
    "previous_hash": head,
}
v1_hash = hashlib.sha256(
    (head + json.dumps(v1_event, ensure_ascii=False, sort_keys=True))
    .encode("utf-8")).hexdigest()
version_col = ",hash_version" if HAS_V2 else ""
version_val = ",1" if HAS_V2 else ""
h.sql(
    "INSERT INTO audit_events(actor_id,actor_role,action,object_type,"
    "object_id,reason,event_at,previous_hash,event_hash,event_type,"
    f"result,error_code{version_col}) VALUES(4,'executive',"
    "'m25.legacy.probe','m25_probe',NULL,"
    f"'{h.sql_escape(v1_event['reason'])}','2026-11-30 12:00:00',"
    f"'{head}','{v1_hash}','M25_LEGACY_PROBE','REJECTED',"
    f"'LEGACY_CODE'{version_val})")
v1_id = int(h.sql("SELECT id FROM audit_events "
                  "WHERE action='m25.legacy.probe' ORDER BY id DESC LIMIT 1"))
h.sql(f"UPDATE audit_chain SET last_hash='{v1_hash}' WHERE id=1")

h.check("M25-30 mixed chain with V1 record still verifies "
        "(reason/result inconsistency registered, not rewritten)",
        chain_ok())
h.check("M25-31 V1 record left untouched (result still REJECTED, "
        "hash unchanged)",
        get_col(v1_id, "result") == "REJECTED"
        and get_col(v1_id, "event_hash") == v1_hash)
body = chain_body()
h.check("M25-32 status output flags V1 coverage limitation "
        "(v1 rows counted + note names result/error_code)",
        int(body.get("audit_chain_v1_rows", 0)) >= 1
        and "V1" in str(body.get("audit_chain_coverage_note", ""))
        and "result" in str(body.get("audit_chain_coverage_note", ""))
        and "error_code" in str(body.get("audit_chain_coverage_note", "")),
        str({k: body.get(k) for k in
             ("audit_chain_v1_rows", "audit_chain_coverage_note")}))
# Documented V1 limitation: the V1 hash does not cover result, so this
# tamper is NOT detectable -- the protection is the explicit flag above,
# never a rewrite of history.
set_col(v1_id, "result", "SUCCEEDED")
try:
    v1_result_uncovered = chain_ok()
finally:
    set_col(v1_id, "result", "REJECTED")
h.check("M25-33 documented V1 limitation: V1 result column is outside "
        "the V1 hash (flagged per M25-32, history not rewritten)",
        v1_result_uncovered)
h.check("M25-34 V1 hashed field (reason) tamper is still detected",
        tamper_detected(v1_id, "reason", "{\"result\": \"FORGED\"}"))

# A new V2 rejection chains directly onto the V1 head.
status, resp = manager.call(
    "POST", f"{h.G104}/consents/999999002/activate", {})
rej2 = h.sql(
    "SELECT id FROM audit_events "
    "WHERE action='g104.consents.activate_rejected' "
    "AND object_id=999999002 ORDER BY id DESC LIMIT 1")
h.check("M25-35 V2 record chains onto V1 head and mixed chain verifies",
        status == 403 and rej2 != ""
        and get_col(int(rej2), "previous_hash") == v1_hash and chain_ok(),
        f"status={status} rej2={rej2}")

h.finish()
