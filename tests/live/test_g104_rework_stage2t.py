"""RW-6 Stage 2 R5-02: STAGE0-M13 invalidation scope must match the
correction REASON category (GPT ruling
SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208, R5-02, P1; disclosure
D-R4-3 REJECTED).

R4-02 treated a different verifier as an independent evidence basis:
"verifier independence = evidence independence". The R4 ruling rejects
that premise -- a second person looking at the SAME wrong evidence does
not make the evidence true. Invalidation scope is therefore driven by
WHY the verification is invalidated:

  | correction reason category            | invalidation scope        |
  |---------------------------------------|---------------------------|
  | JUDGMENT_ERROR (verifier misjudged;   | that verifier's records   |
  |  the evidence itself is sound)        | over the same evidence    |
  |                                       | (duplicates included)     |
  | EVIDENCE_ERROR (the shared evidence   | ALL PASSED records bound  |
  |  itself is discredited: it belongs to | to the same (event,       |
  |  another delivery / does not match    | evidence file, evidence   |
  |  the event, ...)                      | sha256), ANY verifier     |
  | other, genuinely independent evidence | untouched: keeps effect   |
  |  basis (different file/sha)           |                           |

Carrier (zero schema change): the correction endpoint accepts an
optional ``reason_category`` field (EVIDENCE_ERROR / JUDGMENT_ERROR)
and stores it as a leading structured token in the existing ``reason``
fact text ("[EVIDENCE_ERROR] <reason>"). Derivation parses the token.
CONSERVATIVE DEFAULT / DISCLOSURE: a correction whose category cannot
be determined -- field omitted at the API, or a legacy stored fact
whose reason carries no token -- is treated as EVIDENCE_ERROR (the
wider scope). Rationale: keeping LEGAL/COMPLETED on possibly
discredited evidence is the unsafe direction; a judgement-error
correction can always be re-filed explicitly.

FAILED records still never overturn a PASSED on their own (R4-02 /
R3 behaviour preserved).
"""
import uuid

import g104harness as h

EXPLANATION = "EXPLANATION_INITIAL"
OCC1 = "2026-10-03T00:00:00Z"


def unique_key(tag):
    return f"stage2t-{tag}-{uuid.uuid4().hex}"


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


def correct(delivery_id, verification_id, *, category="__omit__",
            reason="更正理由", client=None):
    payload = {"correction_effect": "INVALIDATE",
               "reason": reason,
               "evidence_file_id": corr_evf}
    if category != "__omit__":
        payload["reason_category"] = category
    return post(
        f"/deliveries/{delivery_id}/verifications/{verification_id}/corrections",
        payload, client=client)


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


def sql(statement):
    return h.sql(statement)


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive (also a verifying role)

_, _, expl_ver_id = h.ensure_active_template(manager, executive, EXPLANATION)
corr_evf, corr_sha = h.make_stored_file("stage2t-correction-evidence")

# ---------------------------------------------------------------------------
# R5-02-T01 (table row 1, same verifier + same evidence duplicates,
# JUDGMENT_ERROR): the invalidated verifier's duplicate PASSED records
# over the same evidence all fall.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2t-t01")
inst, d, evs = make_delivery("T01", [(OCC1, evf)])
ev = evs[0]
s, v1 = verify(d["id"], ev["id"], evf, "PASSED")
s2, v2 = verify(d["id"], ev["id"], evf, "PASSED")
h.check("R5-02-T01 setup two duplicate PASSED (same verifier/evidence)",
        s == 201 and s2 == 201 and v1["id"] != v2["id"],
        repr(((s, v1), (s2, v2))))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T01 duplicates complete delivery before correction",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
s, corr = correct(d["id"], v1["id"], category="JUDGMENT_ERROR",
                  reason="核査担当者の判断誤りのため失効する")
h.check("R5-02-T01 JUDGMENT_ERROR correction succeeds and stores its "
        "category token in the reason fact",
        s == 201 and str(corr.get("reason", "")).startswith("[JUDGMENT_ERROR]"),
        repr((s, corr)))
att, status = attempt_of(inst, d["id"])
h.check("R5-02-T01 same-verifier duplicates all fall on JUDGMENT_ERROR",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))
h.check("R5-02-T01 corrective task produced",
        len(tasks_for(d["id"])) >= 1, repr(tasks_for(d["id"])))

# ---------------------------------------------------------------------------
# R5-02-T02 (table row 2, different verifier + SAME evidence,
# EVIDENCE_ERROR): the discredited evidence taints EVERY PASSED bound
# to it, whoever verified. This is the R4 counterexample to the old
# stage2m R4-02-02b expectation (D-R4-3 REJECTED).
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2t-t02")
inst, d, evs = make_delivery("T02", [(OCC1, evf)])
ev = evs[0]
s, v_mgr = verify(d["id"], ev["id"], evf, "PASSED")
s2, v_exec = verify(d["id"], ev["id"], evf, "PASSED", client=executive)
h.check("R5-02-T02 setup PASSED by two verifiers on the SAME evidence",
        s == 201 and s2 == 201
        and int(v_mgr["verified_by"]) != int(v_exec["verified_by"]),
        repr(((s, v_mgr), (s2, v_exec))))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T02 delivery completed before correction",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
s, corr = correct(d["id"], v_mgr["id"], category="EVIDENCE_ERROR",
                  reason="証憑自体が別交付のものと判明したため失効する")
h.check("R5-02-T02 EVIDENCE_ERROR correction succeeds and stores its "
        "category token in the reason fact",
        s == 201 and str(corr.get("reason", "")).startswith("[EVIDENCE_ERROR]"),
        repr((s, corr)))
att, status = attempt_of(inst, d["id"])
h.check("R5-02-T02 EVIDENCE_ERROR taints the other verifier's PASSED on "
        "the same evidence (delivery must NOT stay LEGAL/COMPLETED)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))
h.check("R5-02-T02 corrective task produced after evidence collapse",
        len(tasks_for(d["id"])) >= 1, repr(tasks_for(d["id"])))
s, v_new = verify(d["id"], ev["id"], evf, "PASSED", client=executive)
h.check("R5-02-T02 fresh PASSED on the discredited evidence is recordable",
        s == 201, repr((s, v_new)))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T02 fresh PASSED on discredited evidence does NOT restore "
        "completion (any verifier)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED",
        repr(att))

# ---------------------------------------------------------------------------
# R5-02-T03 (different verifier + SAME evidence, JUDGMENT_ERROR): only
# the misjudging verifier's own records fall; the other verifier's
# judgement over the (sound) evidence stands.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2t-t03")
inst, d, evs = make_delivery("T03", [(OCC1, evf)])
ev = evs[0]
s, v_mgr = verify(d["id"], ev["id"], evf, "PASSED")
s2, v_exec = verify(d["id"], ev["id"], evf, "PASSED", client=executive)
assert s == 201 and s2 == 201, ((s, v_mgr), (s2, v_exec))
s, _c = correct(d["id"], v_mgr["id"], category="JUDGMENT_ERROR",
                reason="核査担当者の判断誤りのため失効する")
h.check("R5-02-T03 JUDGMENT_ERROR correction of manager's record succeeds",
        s == 201, repr((s, _c)))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T03 other verifier's PASSED on sound evidence keeps "
        "completion under JUDGMENT_ERROR",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
h.check("R5-02-T03 no corrective task while independent judgement holds",
        tasks_for(d["id"]) == [], repr(tasks_for(d["id"])))

# ---------------------------------------------------------------------------
# R5-02-T04 (table row 3, independent evidence basis, EVIDENCE_ERROR):
# a PASSED bound to a DIFFERENT evidence file/sha keeps its effect even
# when another evidence basis is discredited.
# R6-02-01 adjustment: "independent" now requires a different sha256
# (content identity, ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R5-
# 20261208); the T04/T05 fixtures previously reused the harness default
# content for both files (same sha, different file id only) and are
# corrected below to use genuinely distinct content. Assertions are
# unchanged in strength.
# ---------------------------------------------------------------------------
evf_a, _ = h.make_stored_file("stage2t-t04-a")
evf_b, _ = h.make_stored_file("stage2t-t04-b",
                              b"%PDF-1.4 dummy t04-b independent\n")  # R6-02-01: distinct content/sha (see note above)
inst, d, evs = make_delivery("T04", [(OCC1, evf_a), (OCC1, evf_b)])
ev_a, ev_b = evs[0], evs[1]
s, v_a = verify(d["id"], ev_a["id"], evf_a, "PASSED")
s2, v_b = verify(d["id"], ev_b["id"], evf_b, "PASSED")
h.check("R5-02-T04 setup PASSED on two independent evidence bases",
        s == 201 and s2 == 201, repr(((s, v_a), (s2, v_b))))
s, _c = correct(d["id"], v_a["id"], category="EVIDENCE_ERROR",
                reason="証憑自体が別交付のものと判明したため失効する")
h.check("R5-02-T04 EVIDENCE_ERROR correction succeeds", s == 201,
        repr((s, _c)))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T04 independent-evidence PASSED keeps completion",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))

# ---------------------------------------------------------------------------
# R5-02-T05 (table row 3, independent evidence basis, JUDGMENT_ERROR):
# same independence under the other category.
# ---------------------------------------------------------------------------
evf_a, _ = h.make_stored_file("stage2t-t05-a")
evf_b, _ = h.make_stored_file("stage2t-t05-b",
                              b"%PDF-1.4 dummy t05-b independent\n")  # R6-02-01: distinct content/sha (see note above)
inst, d, evs = make_delivery("T05", [(OCC1, evf_a), (OCC1, evf_b)])
ev_a, ev_b = evs[0], evs[1]
s, v_a = verify(d["id"], ev_a["id"], evf_a, "PASSED")
s2, v_b = verify(d["id"], ev_b["id"], evf_b, "PASSED")
assert s == 201 and s2 == 201, ((s, v_a), (s2, v_b))
s, _c = correct(d["id"], v_a["id"], category="JUDGMENT_ERROR",
                reason="核査担当者の判断誤りのため失効する")
h.check("R5-02-T05 JUDGMENT_ERROR correction succeeds", s == 201,
        repr((s, _c)))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T05 independent-evidence PASSED keeps completion",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))

# ---------------------------------------------------------------------------
# R5-02-T06 (guard): a later FAILED never overturns a PASSED on its own,
# and a PASSED/FAILED conflict still only enters the review queue.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2t-t06")
inst, d, evs = make_delivery("T06", [(OCC1, evf)])
ev = evs[0]
s, v = verify(d["id"], ev["id"], evf, "PASSED")
assert s == 201, (s, v)
s, v_f = verify(d["id"], ev["id"], evf, "FAILED", client=executive)
h.check("R5-02-T06 appended FAILED (other verifier) is recordable",
        s == 201, repr((s, v_f)))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T06 FAILED does NOT overturn PASSED (no auto-override)",
        att["completed"] is True and att["legality_assessment"] == "LEGAL",
        repr(att))
q_ids, _q = queue_event_ids()
h.check("R5-02-T06 PASSED/FAILED conflict enters manual review queue",
        int(ev["id"]) in q_ids, repr(q_ids))

# ---------------------------------------------------------------------------
# R5-02-T07 (conservative default, DISCLOSURE): a correction filed
# WITHOUT reason_category is treated as EVIDENCE_ERROR -- the wider
# scope. An unknown category value is rejected.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2t-t07")
inst, d, evs = make_delivery("T07", [(OCC1, evf)])
ev = evs[0]
s, v_mgr = verify(d["id"], ev["id"], evf, "PASSED")
s2, v_exec = verify(d["id"], ev["id"], evf, "PASSED", client=executive)
assert s == 201 and s2 == 201, ((s, v_mgr), (s2, v_exec))
s, b = correct(d["id"], v_mgr["id"], category="SOMETHING_ELSE")
h.check("R5-02-T07 unknown reason_category value is rejected",
        is_client_error(s), repr((s, b)))
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T07 rejected correction leaves completion untouched",
        att["completed"] is True, repr(att))
s, corr = correct(d["id"], v_mgr["id"],
                  reason="理由のみで種別未指定の更正")
h.check("R5-02-T07 correction without category succeeds and is stored "
        "with the conservative EVIDENCE_ERROR token",
        s == 201 and str(corr.get("reason", "")).startswith("[EVIDENCE_ERROR]"),
        repr((s, corr)))
att, status = attempt_of(inst, d["id"])
h.check("R5-02-T07 uncategorised correction taints ALL PASSED on the "
        "same evidence (conservative EVIDENCE_ERROR scope)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))

# ---------------------------------------------------------------------------
# R5-02-T08 (legacy facts, DISCLOSURE): a stored correction fact whose
# reason carries NO category token (pre-R5-02 stock) derives as
# EVIDENCE_ERROR. Simulated by filing a JUDGMENT_ERROR correction (the
# other verifier's PASSED first survives) and then stripping the token
# from the stored fact, exactly as legacy rows look.
# ---------------------------------------------------------------------------
evf, _ = h.make_stored_file("stage2t-t08")
inst, d, evs = make_delivery("T08", [(OCC1, evf)])
ev = evs[0]
s, v_mgr = verify(d["id"], ev["id"], evf, "PASSED")
s2, v_exec = verify(d["id"], ev["id"], evf, "PASSED", client=executive)
assert s == 201 and s2 == 201, ((s, v_mgr), (s2, v_exec))
s, corr = correct(d["id"], v_mgr["id"], category="JUDGMENT_ERROR",
                  reason="核査担当者の判断誤りのため失効する")
assert s == 201, (s, corr)
att, _ = attempt_of(inst, d["id"])
h.check("R5-02-T08 setup: JUDGMENT_ERROR leaves other verifier standing",
        att["completed"] is True, repr(att))
sql("UPDATE manual_verification_corrections "
    "SET reason='種別情報を持たない従来形式の更正理由' "
    f"WHERE id={int(corr['id'])}")
att, status = attempt_of(inst, d["id"])
h.check("R5-02-T08 legacy unmarked correction fact derives as "
        "EVIDENCE_ERROR (all PASSED on the evidence fall)",
        att["completed"] is False and att["legality_assessment"] == "UNVERIFIED"
        and status["delivered"] is False, repr(att))

h.finish()
