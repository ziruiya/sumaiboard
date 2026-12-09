"""RW-6 Stage 2 R4-02: STAGE0-M13 common-evidence error propagation.

GPT R3 ruling (SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R3-20261207 s2.3,
R3-M13-01, P1):
  1. Distinguish a verification JUDGEMENT error from a COMMON-EVIDENCE
     error. When the evidence itself is discredited, duplicate PASSED
     records that share the same event + same evidence file + same
     verifier do NOT restore credibility: invalidating one member of
     that equivalence class invalidates the class.
  2. A genuinely independent verification (different event, or a
     different verifier for the same event) keeps its effect.
     [R5-02 CORRECTION (R4 ruling, D-R4-3 REJECTED): point 2's
     "different verifier" limb is withdrawn -- verifier independence
     is not evidence independence. Scope now follows the correction's
     reason category; see the R4-02-02b correction below and the
     stage2t suite.]
  3. No "latest FAILED overturns PASSED" shortcut: PASSED/FAILED
     coexistence without a formal correction still only enters the
     manual review queue (R3 behaviour preserved).
  4. The correction entry point must verify the correction evidence
     physically: stored_files status must be ACTIVE and the physical
     file bytes must hash to the registered sha256 (same standard as
     the R2-03 registration path). A database-registered hash alone
     is not physical verification.

Disclosure vs stage2g: stage2g M13-03 encoded the defective premise
that two PASSED records with identical (event, evidence, verifier)
are "independent". Under the R3 ruling they are one evidence class;
stage2g M13-03 expectations are corrected accordingly in that suite.
"""
import subprocess
import uuid

import g104harness as h

EXPLANATION = "EXPLANATION_INITIAL"
OCC1 = "2026-10-03T00:00:00Z"


def unique_key(tag):
    return f"stage2m-{tag}-{uuid.uuid4().hex}"


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path, *, client=None):
    return (client or manager).call("GET", f"{h.G104}{path}")


def is_client_error(status):
    return 400 <= status < 500


def clone_pair(tag):
    party = h.clone_party(tag)
    contract = h.clone_contract(tag, owner_party_id=party)
    return party, contract


def make_delivery(tag, event_specs):
    """Manual PAPER_MAIL delivery; event_specs = [(occurred, evf), ...]."""
    party, contract = clone_pair(tag)
    inst = h.create_and_issue_doc(manager, executive, EXPLANATION,
                                  expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "郵送先"}
    events = [{"event_type": "DELIVERED_BASIS", "occurred_at": occ,
               "evidence_file_id": evf} for occ, evf in event_specs]
    s, d = post("/deliveries/register-manual", {
        "instance_id": inst["id"], "method": "PAPER_MAIL",
        "destination_snapshot": dest,
        "execution_idempotency_key": unique_key("manual"),
        "occurred_at": OCC1, "events": events,
    })
    assert s == 201, (s, d)
    return inst, d, d["events"]


def verify(delivery_id, event_id, evf, result="PASSED", *, client=None):
    return post(f"/deliveries/{delivery_id}/verifications", {
        "event_id": event_id, "evidence_file_id": evf,
        "verification_result": result,
    }, client=client)


def attempt_of(inst, delivery_id):
    s, body = get(f"/instances/{inst['id']}/delivery-status")
    assert s == 200, (s, body)
    return [a for a in body["attempts"] if a["id"] == delivery_id][0], body


def correct(delivery_id, verification_id, *, evf=None, client=None,
            category="EVIDENCE_ERROR",
            reason="証憑自体が別交付のものと判明したため原核査を失効する"):
    # R5-02: the fixture reason text states the EVIDENCE itself belongs
    # to another delivery, so the category is declared explicitly as
    # EVIDENCE_ERROR (the default); judgement-error scenes pass
    # category="JUDGMENT_ERROR" with a matching reason.
    return post(
        f"/deliveries/{delivery_id}/verifications/{verification_id}/corrections",
        {"correction_effect": "INVALIDATE",
         "reason": reason,
         "reason_category": category,
         "evidence_file_id": corr_evf if evf is None else evf},
        client=client)


def tasks_for(delivery_id):
    try:
        s, body = get("/verifications/correction-tasks")
    except Exception:
        return []
    if s != 200 or not isinstance(body, list):
        return []
    return [t for t in body if int(t["delivery_id"]) == int(delivery_id)]


def queue_event_ids():
    try:
        s, body = get("/verifications/review-queue")
    except Exception as exc:
        return set(), repr(exc)
    if s != 200 or not isinstance(body, list):
        return set(), body
    return {int(item["event_id"]) for item in body}, body


def sql_count(statement):
    try:
        return h.sql(statement)
    except RuntimeError:
        return "-1"


def storage_key_of(file_id):
    return h.sql(f"SELECT storage_key FROM stored_files WHERE id={int(file_id)}")


def set_file_status(file_id, status):
    h.sql(f"UPDATE stored_files SET status='{status}' WHERE id={int(file_id)}")


def delete_physical(file_id):
    key = storage_key_of(file_id)
    out = subprocess.run(
        ["docker", "exec", h.APP_CONTAINER, "rm", "-f",
         f"/app/attachments/{key}"],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[:200]


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive (also a verifying role)
finance = h.demo(3)      # user 3, hq_finance

_, _, expl_ver_id = h.ensure_active_template(manager, executive, EXPLANATION)
corr_evf, corr_sha = h.make_stored_file("stage2m-correction-evidence")

# ---------------------------------------------------------------------------
# R4-02-01 (GPT counterexample): two PASSED records sharing the same
# event + same evidence file + same verifier are ONE evidence class.
# INVALIDATE of one must collapse the class: completion/legality fall,
# a corrective task is produced, and a fresh duplicate PASSED on the
# same discredited evidence must NOT restore completion.
# ---------------------------------------------------------------------------
evf1, _ = h.make_stored_file("stage2m-01")
inst1, d1, evs1 = make_delivery("R402-01", [(OCC1, evf1)])
ev1 = evs1[0]
s, v1a = verify(d1["id"], ev1["id"], evf1, "PASSED")
s2, v1b = verify(d1["id"], ev1["id"], evf1, "PASSED")
h.check("R4-02-01 setup two duplicate PASSED records (same event/evidence/verifier)",
        s == 201 and s2 == 201 and v1a["id"] != v1b["id"],
        repr(((s, v1a), (s2, v1b))))
att, _ = attempt_of(inst1, d1["id"])
h.check("R4-02-01 duplicate PASSED completes delivery before correction",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
s, corr1 = correct(d1["id"], v1a["id"])
h.check("R4-02-01 INVALIDATE of first duplicate succeeds", s == 201,
        repr((s, corr1)))
att, status1 = attempt_of(inst1, d1["id"])
h.check("R4-02-01 common-evidence INVALIDATE collapses the duplicate class "
        "(no independent completion remains)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status1["delivered"] is False, repr(att))
h.check("R4-02-01 corrective task produced after class collapse",
        len(tasks_for(d1["id"])) >= 1, repr(tasks_for(d1["id"])))
n_pass = sql_count("SELECT COUNT(*) FROM manual_delivery_verifications "
                   f"WHERE delivery_id={int(d1['id'])} AND verification_result='PASSED'")
h.check("R4-02-01 both historical PASSED rows are preserved (append-only)",
        n_pass == "2", repr(n_pass))
s, v1c = verify(d1["id"], ev1["id"], evf1, "PASSED")
h.check("R4-02-01 a fresh duplicate PASSED on the same evidence is recordable",
        s == 201, repr((s, v1c)))
att, _ = attempt_of(inst1, d1["id"])
h.check("R4-02-01 fresh duplicate PASSED does NOT restore completion "
        "(discredited evidence class stays invalid)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED",
        repr(att))

# ---------------------------------------------------------------------------
# R4-02-02: genuinely independent verifications keep their effect.
# (a) different event + different evidence file;
# R6-02-01 adjustment (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R5-
# 20261208): EVIDENCE_ERROR now propagates by evidence CONTENT identity
# (delivery, sha256), so "independent" requires a different sha256. The
# 02a fixture previously gave both files the harness default content
# (same sha256, different file ids only); the second file is corrected
# to genuinely distinct content/sha. Assertions unchanged.
# (b) CORRECTED by R5-02 (see below): same event + same evidence but a
#     DIFFERENT verifier is NOT an independent evidence basis.
# ---------------------------------------------------------------------------
evf2a, _ = h.make_stored_file("stage2m-02a")
evf2b, _ = h.make_stored_file("stage2m-02b",
                              b"%PDF-1.4 dummy 02b independent\n")  # R6-02-01: distinct content/sha (see note below)
inst2, d2, evs2 = make_delivery("R402-02", [(OCC1, evf2a), (OCC1, evf2b)])
ev2a, ev2b = evs2[0], evs2[1]
s, v2a = verify(d2["id"], ev2a["id"], evf2a, "PASSED")
s2, v2b = verify(d2["id"], ev2b["id"], evf2b, "PASSED")
h.check("R4-02-02a setup PASSED on two independent events",
        s == 201 and s2 == 201, repr(((s, v2a), (s2, v2b))))
s, _c = correct(d2["id"], v2a["id"])
h.check("R4-02-02a INVALIDATE of one independent verification succeeds",
        s == 201, repr((s, _c)))
att, _ = attempt_of(inst2, d2["id"])
h.check("R4-02-02a independent verification on another event/evidence "
        "keeps completion",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
h.check("R4-02-02a no corrective task while independent basis holds",
        tasks_for(d2["id"]) == [], repr(tasks_for(d2["id"])))

evf2c, _ = h.make_stored_file("stage2m-02c")
inst2b, d2b, evs2b = make_delivery("R402-02b", [(OCC1, evf2c)])
ev2c = evs2b[0]
s, v2c_mgr = verify(d2b["id"], ev2c["id"], evf2c, "PASSED")
s2, v2c_exec = verify(d2b["id"], ev2c["id"], evf2c, "PASSED", client=executive)
h.check("R4-02-02b setup PASSED by two different verifiers on same event",
        s == 201 and s2 == 201
        and int(v2c_mgr["verified_by"]) != int(v2c_exec["verified_by"]),
        repr(((s, v2c_mgr), (s2, v2c_exec))))
# R5-02 CORRECTION (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-
# 20261208, R5-02; disclosure D-R4-3 REJECTED): as written by R4-02,
# this scene expected the executive's PASSED to survive because a
# DIFFERENT verifier produced it. That premise is rejected: both
# verifiers judged the SAME evidence file, and the correction below
# is an EVIDENCE_ERROR (the fixture reason states the evidence itself
# belongs to another delivery) -- a second person reading the same
# wrong evidence does not make it true. Original expectation
# (completed=True / LEGAL) -> corrected expectation (completed=False /
# UNVERIFIED, corrective task produced).
s, _c = correct(d2b["id"], v2c_mgr["id"], category="EVIDENCE_ERROR")
h.check("R4-02-02b INVALIDATE of manager's verification succeeds",
        s == 201, repr((s, _c)))
att, status2b = attempt_of(inst2b, d2b["id"])
h.check("R4-02-02b CORRECTED (R5-02, D-R4-3 REJECTED): EVIDENCE_ERROR "
        "taints the other verifier's PASSED on the same evidence -- "
        "delivery must NOT stay LEGAL/COMPLETED",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status2b["delivered"] is False, repr(att))
h.check("R4-02-02b CORRECTED (R5-02): corrective task produced after "
        "evidence-class collapse",
        len(tasks_for(d2b["id"])) >= 1, repr(tasks_for(d2b["id"])))

# ---------------------------------------------------------------------------
# R4-02-03: judgement-error corrections keep R3 behaviour, and a later
# FAILED alone still does NOT overturn PASSED (no simple override rule).
# ---------------------------------------------------------------------------
evf3, _ = h.make_stored_file("stage2m-03")
inst3, d3, evs3 = make_delivery("R402-03", [(OCC1, evf3)])
ev3 = evs3[0]
s, v3 = verify(d3["id"], ev3["id"], evf3, "PASSED")
assert s == 201, (s, v3)
s, v3f = verify(d3["id"], ev3["id"], evf3, "FAILED")
h.check("R4-02-03 appended FAILED is recordable", s == 201, repr((s, v3f)))
att, _ = attempt_of(inst3, d3["id"])
h.check("R4-02-03 later FAILED does NOT overturn PASSED (no auto-override)",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
q_ids, _q = queue_event_ids()
h.check("R4-02-03 PASSED/FAILED conflict enters manual review queue",
        int(ev3["id"]) in q_ids, repr(q_ids))
s, _c = correct(d3["id"], v3["id"], category="JUDGMENT_ERROR",
                reason="核査担当者の判断誤りのため原核査を失効する")
h.check("R4-02-03 formal INVALIDATE (judgement error) succeeds", s == 201,
        repr((s, _c)))
att, status3 = attempt_of(inst3, d3["id"])
h.check("R4-02-03 INVALIDATE re-derives to incomplete + UNVERIFIED",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status3["delivered"] is False, repr(att))
h.check("R4-02-03 corrective task produced for judgement-error correction",
        len(tasks_for(d3["id"])) >= 1, repr(tasks_for(d3["id"])))

# ---------------------------------------------------------------------------
# R4-02-04: correction evidence must be physically verified.
# (a) non-ACTIVE stored file, (b) physical bytes diverge from the
# registered hash, (c) physical file missing -- all rejected and the
# target verification stays valid; (d) control: sound evidence works.
# ---------------------------------------------------------------------------
def fresh_target(tag):
    evf, _sha = h.make_stored_file(f"stage2m-04-{tag}")
    inst, d, evs = make_delivery(f"R402-04-{tag}", [(OCC1, evf)])
    s, v = verify(d["id"], evs[0]["id"], evf, "PASSED")
    assert s == 201, (s, v)
    return inst, d, v

# (a) status not ACTIVE
inst4a, d4a, v4a = fresh_target("a")
bad_a, _ = h.make_stored_file("stage2m-04-bad-a")
set_file_status(bad_a, "DELETED")
s, b = correct(d4a["id"], v4a["id"], evf=bad_a)
h.check("R4-02-04a correction with non-ACTIVE evidence file is rejected",
        is_client_error(s), repr((s, b)))
att, _ = attempt_of(inst4a, d4a["id"])
n_corr = sql_count("SELECT COUNT(*) FROM manual_verification_corrections "
                   f"WHERE original_verification_id={int(v4a['id'])}")
h.check("R4-02-04a rejected correction leaves verification valid, no row stored",
        att["completed"] is True and n_corr == "0", repr((att, n_corr)))

# (b) physical content hash mismatch
inst4b, d4b, v4b = fresh_target("b")
bad_b, _ = h.make_stored_file("stage2m-04-bad-b")
h.write_stored_file_physical(storage_key_of(bad_b),
                              b"tampered bytes, not the registered content")
s, b = correct(d4b["id"], v4b["id"], evf=bad_b)
h.check("R4-02-04b correction with physical-hash-mismatched evidence is rejected",
        is_client_error(s), repr((s, b)))
att, _ = attempt_of(inst4b, d4b["id"])
n_corr = sql_count("SELECT COUNT(*) FROM manual_verification_corrections "
                   f"WHERE original_verification_id={int(v4b['id'])}")
h.check("R4-02-04b rejected correction leaves verification valid, no row stored",
        att["completed"] is True and n_corr == "0", repr((att, n_corr)))

# (c) physical file missing
inst4c, d4c, v4c = fresh_target("c")
bad_c, _ = h.make_stored_file("stage2m-04-bad-c")
delete_physical(bad_c)
s, b = correct(d4c["id"], v4c["id"], evf=bad_c)
h.check("R4-02-04c correction with missing physical evidence file is rejected",
        is_client_error(s), repr((s, b)))
att, _ = attempt_of(inst4c, d4c["id"])
h.check("R4-02-04c rejected correction leaves verification valid",
        att["completed"] is True, repr(att))

# (d) control: ACTIVE + physically sound evidence is accepted
inst4d, d4d, v4d = fresh_target("d")
s, corr4d = correct(d4d["id"], v4d["id"])
h.check("R4-02-04d correction with sound physical evidence succeeds (201)",
        s == 201 and corr4d.get("evidence_sha256") == corr_sha,
        repr((s, corr4d)))
att, _ = attempt_of(inst4d, d4d["id"])
h.check("R4-02-04d accepted correction takes effect (incomplete)",
        att["completed"] is False, repr(att))

h.finish()
