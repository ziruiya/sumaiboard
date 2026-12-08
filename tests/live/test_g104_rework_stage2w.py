"""RW-6 Stage 2 R6-02-01: STAGE0-M13 EVIDENCE_ERROR invalidation must
propagate by EVIDENCE CONTENT identity within a delivery (GPT ruling
SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R5-20261208, R6-02-01, P1).

R5-02 keyed EVIDENCE_ERROR taint on (event_id, evidence_file_id,
evidence_sha256). Counterexample (R5 ruling): the SAME wrong physical
evidence (identical bytes, sha256 = H) re-registered under a NEW
evidence_file_id (301 vs 300) -- same delivery, same event -- was
treated as a different evidence class, so its PASSED kept the delivery
LEGAL/COMPLETED after the original evidence was invalidated as
EVIDENCE_ERROR. PAPER_MAIL etc. do not require a verification's
evidence file id to equal the event's original evidence file id in the
derivation, so the bypass is real.

R6-02-01 minimal fix (no scope expansion):
  * EVIDENCE_ERROR taint key becomes (delivery_id, evidence_sha256):
    within one delivery, ANY event / ANY file id whose verification
    depends on evidence whose content sha256 equals the corrected
    evidence's sha256 falls together. Re-uploading the same wrong
    file after correction (new file, new event) must NOT restore
    completion.
  * JUDGMENT_ERROR semantics unchanged: narrow (event, evidence file,
    evidence sha256, verifier) scope; judgement errors do NOT
    propagate by content.
  * Both derivations (completion via _verified_manual_events and the
    review queue) use the same keys and agree.
  * No cross-delivery / cross-tenant propagation; undeclared category
    still conservatively defaults to EVIDENCE_ERROR (R5-02); FAILED
    never auto-overturns; historical verification and correction
    facts stay immutable (only the derivation reading changes).

DISCLOSURE (sha256 source): a verification's evidence_sha256 is the
stored_files.sha256 registered for its evidence file at verification
creation time (create_manual_verification copies sf["sha256"]), and
the completion derivation additionally requires the CURRENT
stored_files.sha256 for that file id to equal the verification's
recorded sha256. The correction's own evidence file is physically
re-hashed at correction time (_physically_verified_evidence_file).
The taint key itself compares the recorded verification sha256
values, i.e. the registered-value lineage above -- not a fresh
re-hash of physical bytes at derivation time.

Acceptance matrix (R5 ruling, pinned row by row):
  W01 same event, same SHA, different file ID      -> all fall
  W02 same delivery, different event, same wrong SHA -> all fall
      (completion AND review-queue derivations)
  W03 re-upload of the same wrong file after correction
      (new file id, new event)                     -> no restore
  W04 genuinely independent evidence (different SHA) -> keeps effect
  W05 JUDGMENT_ERROR, other independent verifier   -> keeps effect
      (judgement errors do not propagate by content)
  W06 completion judgement and review queue        -> agree
  W07 historical verifications and corrections     -> immutable
"""
import uuid

import g104harness as h

EXPLANATION = "EXPLANATION_INITIAL"
OCC1 = "2026-10-03T00:00:00Z"
WRONG = b"stage2w wrong evidence bytes H\n"
GOOD = b"stage2w good evidence bytes G\n"


def unique_key(tag):
    return f"stage2w-{tag}-{uuid.uuid4().hex}"


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path, *, client=None):
    return (client or manager).call("GET", f"{h.G104}{path}")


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


def correct(delivery_id, verification_id, *, category="EVIDENCE_ERROR",
            reason="更正理由"):
    return post(
        f"/deliveries/{delivery_id}/verifications/{verification_id}/corrections",
        {"correction_effect": "INVALIDATE", "reason": reason,
         "evidence_file_id": corr_evf, "reason_category": category})


def queue_items():
    s, body = get("/verifications/review-queue")
    assert s == 200 and isinstance(body, list), (s, body)
    return body


def queue_event_ids():
    return {int(item["event_id"]) for item in queue_items()}


def sql(statement):
    return h.sql(statement)


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive (also a verifying role)

_, _, expl_ver_id = h.ensure_active_template(manager, executive, EXPLANATION)
corr_evf, corr_sha = h.make_stored_file("stage2w-correction-evidence")

# ---------------------------------------------------------------------------
# W01 (matrix row 1): same event, same SHA, different file ID -> all fall.
# The event's evidence is re-registered under a new file id whose bytes
# are identical (same sha256); a second PASSED is bound to the new file
# id. EVIDENCE_ERROR on the first PASSED must taint the second too.
# ---------------------------------------------------------------------------
evf300, sha300 = h.make_stored_file("stage2w-w01-a", WRONG)
evf301, sha301 = h.make_stored_file("stage2w-w01-b", WRONG)
h.check("R6-02-01-W01 setup: re-registered file has a different file id "
        "but the SAME sha256 (same physical evidence)",
        evf300 != evf301 and sha300 == sha301,
        repr(((evf300, sha300), (evf301, sha301))))
inst, d, evs = make_delivery("W01", [(OCC1, evf300)])
ev = evs[0]
s, v1 = verify(d["id"], ev["id"], evf300, "PASSED")
# Re-register the same event's evidence under the new file id (the
# event now points at file 301, exactly the R5 counterexample shape).
sql(f"UPDATE delivery_events SET evidence_file_id={int(evf301)} "
    f"WHERE id={int(ev['id'])}")
s2, v2 = verify(d["id"], ev["id"], evf301, "PASSED", client=executive)
h.check("R6-02-01-W01 setup: two PASSED on the same event over the same "
        "content under two different file ids",
        s == 201 and s2 == 201 and v1["id"] != v2["id"]
        and int(v1["evidence_file_id"]) == evf300
        and int(v2["evidence_file_id"]) == evf301
        and v1["evidence_sha256"] == v2["evidence_sha256"],
        repr(((s, v1), (s2, v2))))
att, _ = attempt_of(inst, d["id"])
h.check("R6-02-01-W01 delivery completed before correction",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
s, corr = correct(d["id"], v1["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が誤りと判明したため失効する")
h.check("R6-02-01-W01 EVIDENCE_ERROR correction succeeds",
        s == 201, repr((s, corr)))
att, status = attempt_of(inst, d["id"])
h.check("R6-02-01-W01 same event / same SHA / different file id: ALL "
        "PASSED fall (delivery must NOT stay LEGAL/COMPLETED)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))

# ---------------------------------------------------------------------------
# W02 (matrix row 2): same delivery, different event, same wrong SHA ->
# all fall, in BOTH derivations (completion and review queue).
# ---------------------------------------------------------------------------
evf_a, sha_a = h.make_stored_file("stage2w-w02-a", WRONG)
evf_b, sha_b = h.make_stored_file("stage2w-w02-b", WRONG)
h.check("R6-02-01-W02 setup: two events carry the same wrong content "
        "(same sha256, different file ids)",
        evf_a != evf_b and sha_a == sha_b, repr(((evf_a, sha_a), (evf_b, sha_b))))
inst, d, evs = make_delivery("W02", [(OCC1, evf_a), (OCC1, evf_b)])
ev_a, ev_b = evs[0], evs[1]
s, v_a = verify(d["id"], ev_a["id"], evf_a, "PASSED")
s2, v_b = verify(d["id"], ev_b["id"], evf_b, "PASSED", client=executive)
s3, v_bf = verify(d["id"], ev_b["id"], evf_b, "FAILED")
assert s == 201 and s2 == 201 and s3 == 201, ((s, v_a), (s2, v_b), (s3, v_bf))
att, _ = attempt_of(inst, d["id"])
h.check("R6-02-01-W02 delivery completed before correction",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
h.check("R6-02-01-W02 review queue lists the second event's "
        "PASSED/FAILED conflict before correction",
        int(ev_b["id"]) in queue_event_ids(), repr(queue_event_ids()))
s, corr = correct(d["id"], v_a["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が誤りと判明したため失効する")
h.check("R6-02-01-W02 EVIDENCE_ERROR correction succeeds",
        s == 201, repr((s, corr)))
att, status = attempt_of(inst, d["id"])
h.check("R6-02-01-W02 same delivery / different event / same wrong SHA: "
        "ALL PASSED fall (completion derivation)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))
h.check("R6-02-01-W02 same taint in the review-queue derivation: the "
        "second event's PASSED no longer counts, so its conflict entry "
        "disappears",
        int(ev_b["id"]) not in queue_event_ids(), repr(queue_event_ids()))

# ---------------------------------------------------------------------------
# W03 (matrix row 3): after correction, re-uploading the same wrong file
# (new file id, new event) must NOT restore completion.
# ---------------------------------------------------------------------------
evf, sha_h = h.make_stored_file("stage2w-w03-a", WRONG)
inst, d, evs = make_delivery("W03", [(OCC1, evf)])
ev = evs[0]
s, v1 = verify(d["id"], ev["id"], evf, "PASSED")
assert s == 201, (s, v1)
att, _ = attempt_of(inst, d["id"])
h.check("R6-02-01-W03 delivery completed before correction",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
s, corr = correct(d["id"], v1["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が誤りと判明したため失効する")
att, _ = attempt_of(inst, d["id"])
h.check("R6-02-01-W03 EVIDENCE_ERROR correction collapses completion",
        s == 201 and att["completed"] is False
        and att["legality_assessment"] == "UNVERIFIED",
        repr(((s, corr), att)))
evf_new, sha_new = h.make_stored_file("stage2w-w03-b", WRONG)
s, appended = post(f"/deliveries/{d['id']}/events", {
    "event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
    "evidence_file_id": evf_new})
ev_new = appended["event"] if s == 201 else {}
s2, v_new = (verify(d["id"], ev_new["id"], evf_new, "PASSED")
             if s == 201 else (None, {}))
h.check("R6-02-01-W03 re-upload of the same wrong file (new file id, "
        "new event, same sha256) is recordable with a fresh PASSED",
        s == 201 and s2 == 201 and evf_new != evf and sha_new == sha_h,
        repr(((s, appended), (s2, v_new))))
att, status = attempt_of(inst, d["id"])
h.check("R6-02-01-W03 re-uploaded same wrong evidence does NOT restore "
        "completion",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))

# ---------------------------------------------------------------------------
# W04 (matrix row 4): genuinely independent evidence (different SHA)
# keeps its effect under EVIDENCE_ERROR.
# ---------------------------------------------------------------------------
evf_a, sha_a = h.make_stored_file("stage2w-w04-a", WRONG)
evf_b, sha_b = h.make_stored_file("stage2w-w04-b", GOOD)
h.check("R6-02-01-W04 setup: the independent evidence has a DIFFERENT "
        "sha256", sha_a != sha_b, repr((sha_a, sha_b)))
inst, d, evs = make_delivery("W04", [(OCC1, evf_a), (OCC1, evf_b)])
ev_a, ev_b = evs[0], evs[1]
s, v_a = verify(d["id"], ev_a["id"], evf_a, "PASSED")
s2, v_b = verify(d["id"], ev_b["id"], evf_b, "PASSED")
assert s == 201 and s2 == 201, ((s, v_a), (s2, v_b))
s, corr = correct(d["id"], v_a["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が誤りと判明したため失効する")
h.check("R6-02-01-W04 EVIDENCE_ERROR correction succeeds",
        s == 201, repr((s, corr)))
att, _ = attempt_of(inst, d["id"])
h.check("R6-02-01-W04 independent-evidence (different SHA) PASSED keeps "
        "completion",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))

# ---------------------------------------------------------------------------
# W05 (matrix row 5): JUDGMENT_ERROR does NOT propagate by content --
# another verifier's PASSED over the same SHA (even on a different
# event of the same delivery) stands.
# ---------------------------------------------------------------------------
evf_a, _ = h.make_stored_file("stage2w-w05-a", WRONG)
evf_b, _ = h.make_stored_file("stage2w-w05-b", WRONG)
inst, d, evs = make_delivery("W05", [(OCC1, evf_a), (OCC1, evf_b)])
ev_a, ev_b = evs[0], evs[1]
s, v_a = verify(d["id"], ev_a["id"], evf_a, "PASSED")
s2, v_b = verify(d["id"], ev_b["id"], evf_b, "PASSED", client=executive)
assert s == 201 and s2 == 201, ((s, v_a), (s2, v_b))
s, corr = correct(d["id"], v_a["id"], category="JUDGMENT_ERROR",
                  reason="核査担当者の判断誤りのため失効する")
h.check("R6-02-01-W05 JUDGMENT_ERROR correction succeeds",
        s == 201, repr((s, corr)))
att, _ = attempt_of(inst, d["id"])
h.check("R6-02-01-W05 other verifier's PASSED over the same SHA keeps "
        "completion (judgement errors do not propagate by content)",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))

# ---------------------------------------------------------------------------
# W06 (matrix row 6): completion judgement and review queue agree.
# Single event with a PASSED/FAILED conflict; EVIDENCE_ERROR on the
# PASSED must remove it in BOTH derivations at once.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2w-w06", WRONG)
inst, d, evs = make_delivery("W06", [(OCC1, evf)])
ev = evs[0]
s, v_p = verify(d["id"], ev["id"], evf, "PASSED")
s2, v_f = verify(d["id"], ev["id"], evf, "FAILED", client=executive)
assert s == 201 and s2 == 201, ((s, v_p), (s2, v_f))
h.check("R6-02-01-W06 setup: PASSED/FAILED conflict is in the review "
        "queue and the delivery is completed before correction",
        int(ev["id"]) in queue_event_ids()
        and attempt_of(inst, d["id"])[0]["completed"] is True,
        repr(queue_event_ids()))
s, corr = correct(d["id"], v_p["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が誤りと判明したため失効する")
att, _ = attempt_of(inst, d["id"])
in_queue = int(ev["id"]) in queue_event_ids()
h.check("R6-02-01-W06 completion judgement and review queue agree "
        "after EVIDENCE_ERROR: PASSED counts in neither derivation",
        s == 201 and att["completed"] is False
        and att["legality_assessment"] == "UNVERIFIED"
        and in_queue is False,
        repr(((s, corr), att, in_queue)))

# ---------------------------------------------------------------------------
# W07 (matrix row 7): historical verification and correction facts are
# immutable -- running both derivations changes no fact row.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2w-w07", WRONG)
inst, d, evs = make_delivery("W07", [(OCC1, evf)])
ev = evs[0]
s, v1 = verify(d["id"], ev["id"], evf, "PASSED")
assert s == 201, (s, v1)
s, corr = correct(d["id"], v1["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が誤りと判明したため失効する")
assert s == 201, (s, corr)


def fact_snapshot():
    vers = sql(
        "SELECT CONCAT_WS('|', id, delivery_id, event_id, evidence_file_id,"
        " evidence_sha256, verified_by, verification_result)"
        " FROM manual_delivery_verifications"
        f" WHERE delivery_id={int(d['id'])} ORDER BY id")
    corrs = sql(
        "SELECT CONCAT_WS('|', id, delivery_id, event_id,"
        " original_verification_id, correction_effect, reason,"
        " evidence_file_id, evidence_sha256, corrected_by)"
        " FROM manual_verification_corrections"
        f" WHERE delivery_id={int(d['id'])} ORDER BY id")
    return vers, corrs


before_v, before_c = fact_snapshot()
attempt_of(inst, d["id"])   # completion derivation
queue_items()               # review-queue derivation
after_v, after_c = fact_snapshot()
h.check("R6-02-01-W07 verification fact rows unchanged by derivations",
        before_v == after_v and before_v != "",
        repr((before_v, after_v)))
h.check("R6-02-01-W07 correction fact rows unchanged by derivations",
        before_c == after_c and before_c != "",
        repr((before_c, after_c)))

h.finish()
