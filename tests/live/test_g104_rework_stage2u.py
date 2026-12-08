"""RW-6 Stage 2 R5 sub-batch C: R5-03 + R5-04 (GPT ruling
SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208, pinpoint mandatory fixes).

R5-03-A (STAGE0-M20): the R4-03 anti-backdating guard in the ordinary
  legal-confirmation upsert only scanned ALREADY-REGISTERED governed
  explanation facts. GPT's five-step bypass remained open:
  (1) a historical period has no valid CONFIRMED coverage;
  (2) the phone explanation for that period is not yet registered;
  (3) an ordinary CONFIRMED backdates effective_from into that period;
  (4) the historical phone explanation is registered afterwards;
  (5) the system accepts COMPLETED under the backdated interval.
  The anti-backdating rule must be intrinsic to the upsert itself: an
  ordinary CONFIRMED version for a governed LQ must not create NEW
  coverage over an already-elapsed period -- the interval
  [effective_from, registration instant) must already be fully
  CONFIRMED-covered by pre-existing versions (correction-impugned
  coverage does not count). Future-effective registrations and
  non-backdating continuations over already-confirmed periods are
  unaffected. This suite registers NO explanation fact before the
  step-(3) attempts, exactly as in GPT's sequence.
R5-03-B (STAGE0-M20): a historical-review LEGITIMATE decision must not
  substitute for the record's own completion and understanding facts.
  It resolves only the historical legal-qualification dimension;
  READY still requires outcome == COMPLETED and
  understanding_confirmed == True on the record itself. (This corrects
  the former stage2n R4-03-04a positive expectation.)
R5-04-A (STAGE0-M20): the unified qualification predicate must verify
  the governed version qualification DIRECTLY at the fact time
  (lq_status_at semantics) for governed explanations -- an old
  COMPLETED record whose fact time has no covering CONFIRMED version
  does not qualify merely because no correction task was generated
  for it. A LEGITIMATE historical review cures the qualification
  dimension only (never completion/understanding); a fact falling
  inside a correction interval stays void even with a review.
R5-04-B (STAGE0-M20): the historical-review registration entry must
  apply the same physical evidence verification as the correction
  entry (R4-02): stored_files ACTIVE plus physical bytes whose
  SHA256 matches the registered hash. Metadata alone is not enough.

Run this suite on a FRESH g104test stack (it anchors the LQ-02
landscape itself, like stage2s). Fake-now on the test stack is
2026-11-30T12:00:00Z; the historical period used below is October
2026 and the legitimate future registrations are in December 2026.
"""
import json
import uuid

import g104harness as h

CHANGE = "EXPLANATION_CHANGE"
PHONE_CONDS = {"identity_verified": True, "materials_delivered": True,
               "qa_possible": True, "understanding": True}

NOW = "2026-11-30T12:00:00Z"


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path, *, client=None):
    return (client or manager).call("GET", f"{h.G104}{path}")


def is_client_error(status):
    return 400 <= status < 500


def tag():
    return "stage2u-" + uuid.uuid4().hex[:10]


def clone_pair(t):
    party = h.clone_party(t)
    contract = h.clone_contract(t, owner_party_id=party)
    return party, contract


def set_lq(status, effective_from, lq_id="LQ-02"):
    return post("/legal-confirmations", {
        "lq_id": lq_id, "status": status, "owner": "法務確認担当",
        "basis_ref": f"basis-{status}-{effective_from}",
        "scope": "変更説明の電話完了可否", "effective_from": effective_from,
    })


def make_instance(t, doc_type, ver_id):
    party, contract = clone_pair(t)
    inst = h.create_and_issue_doc(manager, executive, doc_type, ver_id,
                                  contract, party)
    return inst, contract, party


def explain(inst, party, ended_at, outcome="COMPLETED", method="PHONE",
            **extra):
    payload = {
        "instance_id": inst["id"], "party_id": party, "method": method,
        "method_conditions": PHONE_CONDS if method == "PHONE" else {},
        "started_at": ended_at, "ended_at": ended_at,
        "outcome": outcome, "understanding_confirmed": outcome == "COMPLETED",
    }
    if outcome != "COMPLETED":
        payload["incomplete_reason"] = "確認未了のため完了扱いにしない"
    payload.update(extra)
    return post("/explanations", payload)


def manual_delivery(inst, party, at):
    s, d = post("/deliveries/register-manual", {
        "instance_id": inst["id"], "method": "HAND",
        "destination_snapshot": {"party_id": party, "address": "手交"},
        "execution_idempotency_key": tag(), "occurred_at": at,
        "events": [dict(event_type="DELIVERED_BASIS",
                        evidence_file_id=evf)],
    })
    assert s in (200, 201), (s, d)
    s2, b2 = post(f"/deliveries/{d['id']}/verifications", {
        "event_id": d["events"][0]["id"], "evidence_file_id": evf,
        "verification_result": "PASSED"})
    assert s2 in (200, 201), (s2, b2)
    return d


def ready(contract, at):
    s, body = get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    assert s == 200, (s, body)
    return body.get("ready")


def at_status(at, lq_id="LQ-02"):
    s, body = get(f"/legal-confirmations/{lq_id}/at?at={at}")
    assert s == 200, (s, body)
    return body.get("status")


def review(lq_id, explanation_id, decision, evidence_file_id=None):
    return post(f"/legal-confirmations/{lq_id}/historical-reviews", {
        "explanation_id": explanation_id, "decision": decision,
        "evidence_file_id": evf if evidence_file_id is None
        else evidence_file_id,
        "reason": "証憑に基づく履歴審査",
    })


def legacy_completed(inst, party, delivery_id, ended_sql):
    """Insert a COMPLETED PHONE explanation row directly (legacy row
    from before the completion gate existed), bound to its delivery,
    with the instance's issued_at backdated so the fact chain is
    temporally coherent -- the stage2n R4-04-05 legacy-row pattern."""
    h.sql("UPDATE document_instances SET issued_at='2026-10-01 00:00:00' "
          f"WHERE id={int(inst['id'])}")
    conds_json = json.dumps(PHONE_CONDS, sort_keys=True)
    h.sql("INSERT INTO explanation_records (tenant_id, instance_id, "
          "delivery_id, party_id, explainer_user_id, method, "
          "method_conditions, started_at, ended_at, outcome, "
          "understanding_confirmed, recorded_by, created_by, updated_by) "
          f"VALUES (1, {int(inst['id'])}, {int(delivery_id)}, "
          f"{int(party)}, 2, 'PHONE', '{h.sql_escape(conds_json)}', "
          f"'{ended_sql}', '{ended_sql}', 'COMPLETED', 1, 2, 2, 2)")
    return int(h.sql(
        "SELECT id FROM explanation_records WHERE tenant_id=1 AND "
        f"instance_id={int(inst['id'])} AND outcome='COMPLETED' "
        "ORDER BY id DESC LIMIT 1"))


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive

_, _, chg_ver = h.ensure_active_template(manager, executive, CHANGE)
evf, ev_sha = h.make_stored_file("stage2u-evidence")

# Fresh-stack precondition: this suite anchors LQ-02 itself.
_s, _vers = get("/legal-confirmations/LQ-02/versions")
assert _s == 200 and isinstance(_vers, list) and len(_vers) == 0, (
    "stage2u requires a FRESH stack (LQ-02 must have no versions yet)",
    (_s, _vers))

# ---------------------------------------------------------------------------
# R5-03-A: GPT five-step bypass, with NO explanation fact registered
# before the backdating attempts (steps 1-3 first).
#   Step 1: October 2026 has no valid CONFIRMED coverage (no versions).
#   Step 2: no phone explanation for October is registered yet.
#   Step 3: ordinary CONFIRMED backdated into October must be refused
#           by the upsert's own intrinsic rule.
# ---------------------------------------------------------------------------
s, b = set_lq("CONFIRMED", "2026-10-01T00:00:00Z")
h.check("R5-03-A1 ordinary CONFIRMED backdated into an elapsed, "
        "never-covered period is rejected even with NO explanation "
        "fact registered (GPT five-step bypass, step 3)",
        is_client_error(s), repr((s, b)))
s, b = set_lq("UNRESOLVED", "2026-10-01T00:00:00Z")
h.check("R5-03-A guard: a non-CONFIRMED version may still be "
        "registered for the period (it creates no coverage)",
        s in (200, 201), repr((s, b)))
s, b = set_lq("CONFIRMED", "2026-10-15T00:00:00Z")
h.check("R5-03-A2 ordinary CONFIRMED whose start is backdated over "
        "an elapsed UNRESOLVED-covered period is rejected (the "
        "[effective_from, now) interval was not CONFIRMED-covered)",
        is_client_error(s), repr((s, b)))
s, b = set_lq("CONFIRMED", "2026-12-05T00:00:00Z")
h.check("R5-03-A guard: future-effective CONFIRMED registration is "
        "accepted (legitimate future effect unaffected)",
        s in (200, 201), repr((s, b)))
h.check("R5-03-A guard: at-query for the October period is not "
        "CONFIRMED after the refused backdating attempts",
        at_status("2026-10-20T00:00:00Z") != "CONFIRMED",
        repr(at_status("2026-10-20T00:00:00Z")))

# Steps 4-5: the historical phone explanation registered afterwards
# must NOT obtain COMPLETED from any backdated interval.
inst_a, _ca, party_a = make_instance("R503-A", CHANGE, chg_ver)
s, b = explain(inst_a, party_a, "2026-10-20T10:00:00Z")
h.check("R5-03-A3 step 4-5: historical October PHONE explanation "
        "registered after the backdating attempts does not obtain "
        "COMPLETED", is_client_error(s), repr((s, b)))
s, inc_a = explain(inst_a, party_a, "2026-10-20T10:00:00Z",
                   outcome="INCOMPLETE")
h.check("R5-03-A guard: the October explanation is recorded "
        "INCOMPLETE (the only form it can take)",
        s == 201, repr((s, inc_a)))

# ---------------------------------------------------------------------------
# R5-03-B: LEGITIMATE must not substitute for the record's own
# outcome == COMPLETED and understanding_confirmed == True.
# Same shape as the former stage2n R4-03-04a positive example
# (INCOMPLETE + understanding not confirmed + LEGITIMATE), whose
# expectation the R5 ruling reverses: READY must be False.
# ---------------------------------------------------------------------------
inst_b, contract_b, party_b = make_instance("R503-B", CHANGE, chg_ver)
d_b = manual_delivery(inst_b, party_b, "2026-12-10T09:00:00Z")
mat_b, _ = h.make_stored_file(
    "stage2u-materials-b",
    json.dumps(inst_b["content_snapshot"], sort_keys=True,
               ensure_ascii=False).encode(), "application/json")
s, inc_b = explain(inst_b, party_b, "2026-12-10T10:00:00Z",
                   outcome="INCOMPLETE", delivery_id=d_b["id"],
                   materials_content_hash=inst_b["content_hash"],
                   materials_evidence_file_id=mat_b)
h.check("R5-03-B setup: INCOMPLETE explanation without confirmed "
        "understanding is recorded and bound to its delivery (guard)",
        s == 201 and inc_b.get("understanding_confirmed") is False,
        repr((s, inc_b)))
h.check("R5-03-B guard: the unreviewed INCOMPLETE explanation does "
        "not qualify", ready(contract_b, "2026-12-20T00:00:00Z") is False,
        repr(ready(contract_b, "2026-12-20T00:00:00Z")))
s, b = review("LQ-02", inc_b["id"], "LEGITIMATE")
h.check("R5-03-B guard: LEGITIMATE historical review is registered",
        s == 201, repr((s, b)))
h.check("R5-03-B LEGITIMATE does NOT substitute for outcome=COMPLETED "
        "and understanding_confirmed: READY stays False (corrects the "
        "former stage2n R4-03-04a expectation, per R5 ruling)",
        ready(contract_b, "2026-12-20T00:00:00Z") is False,
        repr(ready(contract_b, "2026-12-20T00:00:00Z")))

# ---------------------------------------------------------------------------
# R5-04-A: the unified predicate verifies the governed version
# qualification DIRECTLY at the fact time. A legacy COMPLETED record
# whose fact time (2026-10-20) has no covering CONFIRMED version --
# and for which NO correction task was ever generated and NO review
# exists -- must not qualify.
# ---------------------------------------------------------------------------
inst_c, contract_c, party_c = make_instance("R504-A", CHANGE, chg_ver)
d_c = manual_delivery(inst_c, party_c, "2026-10-20T09:00:00Z")
legacy_c = legacy_completed(inst_c, party_c, d_c["id"],
                            "2026-10-20 10:00:00")
h.check("R5-04-A legacy COMPLETED record with no covering CONFIRMED "
        "version at its fact time and no correction task / review "
        "does NOT qualify (predicate checks lq_status_at directly)",
        ready(contract_c, "2026-11-25T00:00:00Z") is False,
        repr(ready(contract_c, "2026-11-25T00:00:00Z")))

# Guard + priority: for a genuinely COMPLETED, understanding-confirmed
# record, a LEGITIMATE review cures ONLY the qualification dimension,
# so the same shape of legacy record WITH a LEGITIMATE review does
# qualify (the review resolves its interval's qualification dispute).
inst_e, contract_e, party_e = make_instance("R504-A-guard", CHANGE,
                                            chg_ver)
d_e = manual_delivery(inst_e, party_e, "2026-10-22T09:00:00Z")
legacy_e = legacy_completed(inst_e, party_e, d_e["id"],
                            "2026-10-22 10:00:00")
h.check("R5-04-A guard: the same legacy COMPLETED record does not "
        "qualify before any review",
        ready(contract_e, "2026-11-25T00:00:00Z") is False,
        repr(ready(contract_e, "2026-11-25T00:00:00Z")))
s, b = review("LQ-02", legacy_e, "LEGITIMATE")
h.check("R5-04-A guard: LEGITIMATE review of the legacy COMPLETED "
        "record is registered", s == 201, repr((s, b)))
h.check("R5-04-A guard: LEGITIMATE cures the qualification dimension "
        "for a COMPLETED + understanding-confirmed record (READY)",
        ready(contract_e, "2026-11-25T00:00:00Z") is True,
        repr(ready(contract_e, "2026-11-25T00:00:00Z")))

# ---------------------------------------------------------------------------
# R5-04-B: historical-review registration must physically verify the
# evidence file (ACTIVE + physical bytes SHA256 == registered hash),
# the same standard as the correction entry (R4-02).
# ---------------------------------------------------------------------------
inst_d, _cd, party_d = make_instance("R504-B", CHANGE, chg_ver)
s, inc_d1 = explain(inst_d, party_d, "2026-12-12T10:00:00Z",
                    outcome="INCOMPLETE")
assert s == 201, (s, inc_d1)
bad_status_file, _ = h.make_stored_file("stage2u-evidence-inactive")
h.sql("UPDATE stored_files SET status='DELETED' "
      f"WHERE id={int(bad_status_file)}")
s, b = review("LQ-02", inc_d1["id"], "LEGITIMATE",
              evidence_file_id=bad_status_file)
h.check("R5-04-B1 historical review with a non-ACTIVE evidence file "
        "is rejected (physical verification, as for corrections)",
        is_client_error(s), repr((s, b)))

s, inc_d2 = explain(inst_d, party_d, "2026-12-13T10:00:00Z",
                    outcome="INCOMPLETE")
assert s == 201, (s, inc_d2)
bad_hash_file, _ = h.make_stored_file("stage2u-evidence-badhash")
h.sql("UPDATE stored_files SET sha256='" + "0" * 64 + "' "
      f"WHERE id={int(bad_hash_file)}")
s, b = review("LQ-02", inc_d2["id"], "LEGITIMATE",
              evidence_file_id=bad_hash_file)
h.check("R5-04-B2 historical review whose evidence file's physical "
        "bytes do not hash to the registered sha256 is rejected",
        is_client_error(s), repr((s, b)))

s, inc_d3 = explain(inst_d, party_d, "2026-12-14T10:00:00Z",
                    outcome="INCOMPLETE")
assert s == 201, (s, inc_d3)
s, b = review("LQ-02", inc_d3["id"], "LEGITIMATE")
h.check("R5-04-B guard: historical review with a genuine ACTIVE, "
        "hash-matching evidence file still registers",
        s == 201, repr((s, b)))


h.finish()
