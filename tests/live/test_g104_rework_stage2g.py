"""RW-6 Stage 2 R3 sub-batch C: STAGE0-M13 verification correction model.

Frozen rule (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R2-20261207 s2.3):
  1. A later FAILED verification (insufficient new evidence) does NOT by
     itself overturn an existing PASSED conclusion.
  2. A formal INVALIDATE correction is an appended fact bound to the
     original verification id, the delivery/event identity, a reason,
     evidence, the authenticated correcting actor and the actual
     registration time. History is never deleted or overwritten.
  3. Completion / legality predicates consume only still-valid, fully
     bound PASSED verifications (RW4-M02 binding + not formally
     invalidated). When the sole basis is invalidated, completion and
     legality re-derive to incomplete and a corrective task is produced.
  4. Historical PASSED/FAILED coexistence without a correction record is
     NOT an automatic negation: it enters a manual review queue for an
     authorised actor to resolve by appending a correction.
"""
import uuid

import g104harness as h

EXPLANATION = "EXPLANATION_INITIAL"
OCC1 = "2026-10-03T00:00:00Z"


def unique_key(tag):
    return f"stage2g-{tag}-{uuid.uuid4().hex}"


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


def make_delivery(tag, n_events=1):
    """Manual PAPER_MAIL delivery with DELIVERED_BASIS event(s); returns
    (instance, delivery, events, evidence_file_id)."""
    party, contract = clone_pair(tag)
    inst = h.create_and_issue_doc(manager, executive, EXPLANATION,
                                  expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "郵送先"}
    evf, _ = h.make_stored_file(f"stage2g-{tag}")
    events = [{"event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
               "evidence_file_id": evf} for _ in range(n_events)]
    s, d = post("/deliveries/register-manual", {
        "instance_id": inst["id"], "method": "PAPER_MAIL",
        "destination_snapshot": dest,
        "execution_idempotency_key": unique_key("manual"),
        "occurred_at": OCC1, "events": events,
    })
    assert s == 201, (s, d)
    return inst, d, d["events"], evf


def verify(delivery_id, event_id, evf, result="PASSED", *, client=None):
    return post(f"/deliveries/{delivery_id}/verifications", {
        "event_id": event_id, "evidence_file_id": evf,
        "verification_result": result,
    }, client=client)


def attempt_of(inst, delivery_id):
    s, body = get(f"/instances/{inst['id']}/delivery-status")
    assert s == 200, (s, body)
    return [a for a in body["attempts"] if a["id"] == delivery_id][0], body


def correct(delivery_id, verification_id, *, client=None, **overrides):
    # R5-02: the fixture reason states the evidence itself belongs to
    # another delivery, so the category is declared explicitly as
    # EVIDENCE_ERROR.
    payload = {"correction_effect": "INVALIDATE",
               "reason": "証憑が別交付のものと判明したため原核査を失效する",
               "reason_category": "EVIDENCE_ERROR",
               "evidence_file_id": corr_evf}
    payload.update(overrides)
    return post(f"/deliveries/{delivery_id}/verifications/{verification_id}/corrections",
                payload, client=client)


def queue_event_ids():
    try:
        s, body = get("/verifications/review-queue")
    except Exception as exc:  # base tree: route missing / non-JSON fallback
        return set(), repr(exc)
    if s != 200 or not isinstance(body, list):
        return set(), body
    return {int(item["event_id"]) for item in body}, body


def tasks_for(delivery_id):
    try:
        s, body = get("/verifications/correction-tasks")
    except Exception:  # base tree: route missing / non-JSON fallback
        return []
    if s != 200 or not isinstance(body, list):
        return []
    return [t for t in body if int(t["delivery_id"]) == int(delivery_id)]


def sql_count(statement):
    try:
        return h.sql(statement)
    except RuntimeError:
        return "-1"


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive
finance = h.demo(3)      # user 3, hq_finance (read-only for g104 writes)
anon = h.Client()        # never logged in

_, _, expl_ver_id = h.ensure_active_template(manager, executive, EXPLANATION)
corr_evf, corr_sha = h.make_stored_file("stage2g-correction-evidence")

# ---------------------------------------------------------------------------
# M13-01: PASSED then appended FAILED does NOT overturn completion (rule 1,
# first case), and the conflict enters the manual review queue (rule 4).
# ---------------------------------------------------------------------------
inst1, d1, evs1, evf1 = make_delivery("M13-01")
ev1 = evs1[0]
s, v_pass = verify(d1["id"], ev1["id"], evf1, "PASSED")
h.check("M13-01 setup PASSED verification created", s == 201, repr((s, v_pass)))
att, status = attempt_of(inst1, d1["id"])
h.check("M13-01 PASSED completes delivery",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
s, v_fail = verify(d1["id"], ev1["id"], evf1, "FAILED")
h.check("M13-01 appended FAILED verification is recordable", s == 201,
        repr((s, v_fail)))
att, status = attempt_of(inst1, d1["id"])
h.check("M13-01 later FAILED does NOT overturn PASSED completion",
        att["completed"] is True and att["legality_assessment"] == "LEGAL"
        and status["delivered"] is True, repr(att))
q_ids, _q = queue_event_ids()
h.check("M13-01 PASSED/FAILED conflict enters manual review queue",
        int(ev1["id"]) in q_ids, repr(q_ids))

# ---------------------------------------------------------------------------
# M13-02: formal INVALIDATE re-derives completion/legality and produces a
# corrective task; the queue entry is resolved by the correction.
# ---------------------------------------------------------------------------
s, corr = correct(d1["id"], v_pass["id"])
h.check("M13-02 formal INVALIDATE correction is created (201)",
        s == 201, repr((s, corr)))
if s == 201:
    h.check("M13-02 correction binds original verification / delivery / event",
            int(corr["original_verification_id"]) == int(v_pass["id"])
            and int(corr["delivery_id"]) == int(d1["id"])
            and int(corr["event_id"]) == int(ev1["id"])
            and corr["correction_effect"] == "INVALIDATE",
            repr(corr))
    h.check("M13-02 correction binds reason / evidence / actor / time",
            bool(corr.get("reason")) and int(corr["evidence_file_id"]) == int(corr_evf)
            and corr.get("evidence_sha256") == corr_sha
            and corr.get("corrected_by") is not None
            and corr.get("corrected_at") is not None,
            repr(corr))
att, status = attempt_of(inst1, d1["id"])
h.check("M13-02 INVALIDATE re-derives completion to incomplete + UNVERIFIED",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))
tasks = tasks_for(d1["id"])
h.check("M13-02 corrective task produced for invalidated delivery",
        len(tasks) >= 1 and tasks[0]["status"] == "OPEN"
        and int(tasks[0]["correction_id"]) == int(corr["id"]),
        repr(tasks))
q_ids, _q = queue_event_ids()
h.check("M13-02 corrected conflict leaves the manual review queue",
        int(ev1["id"]) not in q_ids, repr(q_ids))
n_hist = sql_count("SELECT COUNT(*) FROM manual_delivery_verifications "
                   f"WHERE delivery_id={int(d1['id'])}")
h.check("M13-02 historical PASSED and FAILED rows are both preserved",
        n_hist == "2", repr(n_hist))

# ---------------------------------------------------------------------------
# M13-03: INVALIDATE of one PASSED leaves completion intact when another
# independent valid PASSED exists.
# R4-02 DISCLOSURE (R3 ruling R3-M13-01): as originally written, both
# PASSED records were created by the SAME verifier over the SAME event
# and SAME evidence file -- under the R3 ruling that is one common-
# evidence class, not two independent verifications, and INVALIDATE of
# one now correctly collapses both (see stage2m R4-02-01).
# R5-02 CORRECTION (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-
# 20261208, R5-02; disclosure D-R4-3 REJECTED): the R4-02 repair of
# this scene made the second PASSED "independent" merely by using a
# DIFFERENT verifier (executive) over the SAME evidence file. That
# premise is rejected -- verifier independence is not evidence
# independence. The scene is therefore rebuilt so the surviving PASSED
# rests on a genuinely independent EVIDENCE basis: a second event
# correction below is an
# EVIDENCE_ERROR against the first basis only. Assertions (independent
# PASSED keeps completion; no corrective task) are unchanged.
# R6-02-01 adjustment (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R5-
# 20261208): EVIDENCE_ERROR now propagates by evidence CONTENT identity
# (delivery, sha256). This scene's two files previously shared the
# harness default content (same sha256, different file ids only), so
# under the new key they were one evidence class, not two independent
# bases. The second file's fixture is corrected to genuinely distinct
# content/sha -- what this scene always asserted. Assertions unchanged.
# ---------------------------------------------------------------------------
party3, contract3 = clone_pair("M13-03")
inst3 = h.create_and_issue_doc(manager, executive, EXPLANATION,
                               expl_ver_id, contract3, party3)
evf3a, _ = h.make_stored_file("stage2g-M13-03-a")
evf3b, _ = h.make_stored_file("stage2g-M13-03-b",
                              b"%PDF-1.4 dummy M13-03-b independent\n")  # R6-02-01: distinct content/sha (see note below)
s, d3 = post("/deliveries/register-manual", {
    "instance_id": inst3["id"], "method": "PAPER_MAIL",
    "destination_snapshot": {"party_id": party3, "address": "郵送先"},
    "execution_idempotency_key": unique_key("manual"),
    "occurred_at": OCC1,
    "events": [
        {"event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
         "evidence_file_id": evf3a},
        {"event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
         "evidence_file_id": evf3b},
    ],
})
assert s == 201, (s, d3)
evs3 = d3["events"]
ev3a, ev3b = evs3[0], evs3[1]
s, v3a = verify(d3["id"], ev3a["id"], evf3a, "PASSED")
s2, v3b = verify(d3["id"], ev3b["id"], evf3b, "PASSED", client=executive)
h.check("M13-03 setup two PASSED verifications on independent evidence "
        "bases (different event + different evidence file)",
        s == 201 and s2 == 201 and v3a["id"] != v3b["id"]
        and int(v3a["evidence_file_id"]) != int(v3b["evidence_file_id"]),
        repr(((s, v3a), (s2, v3b))))
s, _c = correct(d3["id"], v3a["id"])
h.check("M13-03 INVALIDATE of first PASSED succeeds", s == 201, repr((s, _c)))
att, _st = attempt_of(inst3, d3["id"])
h.check("M13-03 remaining valid PASSED keeps completion",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
h.check("M13-03 no corrective task while completion holds",
        tasks_for(d3["id"]) == [], repr(tasks_for(d3["id"])))

# ---------------------------------------------------------------------------
# M13-04: incomplete binding is rejected (missing original id / reason /
# evidence / effect; verification of another delivery).
# ---------------------------------------------------------------------------
inst4, d4, evs4, evf4 = make_delivery("M13-04")
ev4 = evs4[0]
s, v4 = verify(d4["id"], ev4["id"], evf4, "PASSED")
assert s == 201, (s, v4)
s, b = post(f"/deliveries/{d4['id']}/verifications/{v4['id']}/corrections",
            {"correction_effect": "INVALIDATE", "evidence_file_id": corr_evf})
h.check("M13-04 correction without reason is rejected",
        is_client_error(s), repr((s, b)))
s, b = correct(d4["id"], v4["id"], reason="   ")
h.check("M13-04 correction with blank reason is rejected",
        is_client_error(s), repr((s, b)))
s, b = post(f"/deliveries/{d4['id']}/verifications/{v4['id']}/corrections",
            {"correction_effect": "INVALIDATE", "reason": "理由あり"})
h.check("M13-04 correction without evidence is rejected",
        is_client_error(s), repr((s, b)))
s, b = post(f"/deliveries/{d4['id']}/verifications/{v4['id']}/corrections",
            {"reason": "理由あり", "evidence_file_id": corr_evf})
h.check("M13-04 correction without effect is rejected",
        is_client_error(s), repr((s, b)))
s, b = correct(d4["id"], 99999999)
h.check("M13-04 correction for nonexistent verification is rejected",
        is_client_error(s), repr((s, b)))
s, b = correct(d4["id"], v_pass["id"])
h.check("M13-04 correction naming another delivery's verification is rejected",
        is_client_error(s), repr((s, b)))
att, _st = attempt_of(inst4, d4["id"])
h.check("M13-04 rejected corrections leave completion untouched",
        att["completed"] is True, repr(att))

# ---------------------------------------------------------------------------
# M13-05: unauthenticated / unauthorised actors cannot correct.
# ---------------------------------------------------------------------------
s, b = correct(d4["id"], v4["id"], client=anon)
h.check("M13-05 unauthenticated actor cannot create a correction",
        s in (401, 403), repr((s, b)))
s, b = correct(d4["id"], v4["id"], client=finance)
h.check("M13-05 hq_finance (non-manager) cannot create a correction",
        s == 403, repr((s, b)))
att, _st = attempt_of(inst4, d4["id"])
h.check("M13-05 unauthorised attempts leave completion untouched",
        att["completed"] is True, repr(att))

# ---------------------------------------------------------------------------
# M13-06/M13-07: correction records are append-only facts: no delete /
# overwrite entry points, double INVALIDATE refused, history preserved,
# corrections listable per delivery.
# ---------------------------------------------------------------------------
s, b = correct(d4["id"], v4["id"])
h.check("M13-06 manager INVALIDATE succeeds for immutability checks",
        s == 201, repr((s, b)))
corr4 = b if s == 201 else {}
s2, b2 = correct(d4["id"], v4["id"])
h.check("M13-07 second INVALIDATE of same verification is refused",
        is_client_error(s2), repr((s2, b2)))
if corr4:
    s_del, b_del = manager.call(
        "DELETE", f"{h.G104}/deliveries/{d4['id']}/verification-corrections/{corr4['id']}")
    h.check("M13-07 correction record cannot be deleted (no entry / refused)",
            s_del in (404, 405), repr((s_del, b_del)))
    s_patch, b_patch = manager.call(
        "PATCH", f"{h.G104}/deliveries/{d4['id']}/verification-corrections/{corr4['id']}",
        {"reason": "書き換え試行"})
    h.check("M13-07 correction record cannot be overwritten (no entry / refused)",
            s_patch in (404, 405), repr((s_patch, b_patch)))
    try:
        s_list, rows = get(f"/deliveries/{d4['id']}/verification-corrections")
    except Exception as exc:  # base tree: route missing / non-JSON fallback
        s_list, rows = 0, repr(exc)
    mine = [r for r in rows if int(r["id"]) == int(corr4["id"])] \
        if s_list == 200 and isinstance(rows, list) else []
    h.check("M13-07 correction still listed unchanged after delete/patch attempts",
            len(mine) == 1 and mine[0]["reason"] == corr4["reason"],
            repr((s_list, rows)))
n_corr = sql_count("SELECT COUNT(*) FROM manual_verification_corrections "
                   f"WHERE original_verification_id={int(v4['id'])}")
h.check("M13-07 exactly one correction fact stored for the verification",
        n_corr == "1", repr(n_corr))
n_pass = sql_count("SELECT COUNT(*) FROM manual_delivery_verifications "
                   f"WHERE id={int(v4['id'])} AND verification_result='PASSED'")
h.check("M13-07 original PASSED row itself is preserved (not deleted/rewritten)",
        n_pass == "1", repr(n_pass))

h.finish()
