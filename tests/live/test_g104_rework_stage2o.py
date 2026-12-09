"""RW-6 Stage 2 R4-05: explanation/delivery REAL temporal relation and
the shared qualification predicate (GPT R3 ruling R3-R2-02-01, P1).

R3's fact-chain predicate (_explanation_and_delivery_at) only required
the explanation end and the bound delivery completion to each precede
the evaluation instant; it never compared the delivery completion time
against the explanation fact time, so a delivery that actually happened
AFTER the explanation ended could still be spliced into the earlier
explanation fact (the stage2c construction GPT named). IT_REMOTE's
materials_sent_beforehand condition could likewise be "satisfied" by a
delivery made during or after the explanation. And _report_valid_check
kept its own independent existence path (any completed delivery + any
COMPLETED explanation on the instance), never reusing the fact chain.

Frozen per-method temporal relations (delivery completion fact D vs
explanation interval [started_at S, ended_at/ended_on E]):
  IN_PERSON : D must not be after E (the document is handed over at or
              before the explanation it supports ends; D == E allowed).
  PHONE     : D must not be after E (materials_delivered cannot be
              supplied by a delivery completed after the phone
              explanation ended; D == E allowed).
  IT_REMOTE : D must be strictly before the explanation begins
              (materials_sent_beforehand): D < S when S is recorded,
              otherwise D < E. A delivery at/after the start, or after
              the end, never cures the beforehand condition.
DATE-precision facts use the R4-01 JST-day interval semantics: a DATE
end denotes the whole JST natural day. (Correction, R5-05-A ruling
SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208: "not after" requires
left.upper <= right.lower, so a delivery merely inside that day is
NOT proven not-after; only a delivery provably ending at or before
the day's start qualifies, and a delivery on a later day never does.
The original R4-05 sentence above this note, and the former R4-05-14
positive expectation, stated the superseded upper<=upper rule.)
Registration time is NOT a fact time: an explanation honestly recorded
after the fact, with independent materials evidence and truthful fact
times (D <= E), keeps its qualification path (guard case below).
"""
import json

import g104harness as h
import test_g104_rework_stage2b as fixtures
import test_g104_rework_stage2c as s2c

BEFORE = "2026-11-19T10:00:00Z"
AFTER = "2026-11-30T13:00:00Z"
IT_CONDS = {
    "bidirectional_av": True, "materials_confirmable": True,
    "materials_sent_beforehand": True, "environment_checked": True,
    "recovery_procedure": True,
}
PHONE_CONDS = {
    "identity_verified": True, "materials_delivered": True,
    "qa_possible": True, "understanding": True,
}


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def ready(contract, at=AFTER):
    body = fixtures.get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    return body["ready"]


def materials_for(inst):
    file_id, _ = h.make_stored_file(
        "stage2o-materials-" + fixtures.tag(),
        json.dumps(inst["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    return dict(materials_content_hash=inst["content_hash"],
                materials_evidence_file_id=file_id)


def manual_hand(inst, party, at):
    row = s2c.manual(inst, party, "HAND", "DELIVERED_BASIS", at=at)
    s2c.verify(row, row["events"][0])
    return row


def splice_in_person():
    # (1) GPT-named stage2c shape: explanation fact ended BEFORE, bound
    # HAND delivery only completed at execute time (2026-11-30T12:00Z).
    inst, contract, party = s2c.issued()
    mats = materials_for(inst)
    delivery = fixtures.hand(inst, party)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"], ended_at=BEFORE, **mats))
    h.check("R4-05-01 IN_PERSON explanation ended before its bound "
            "delivery completed does not qualify (post-hoc splice)",
            ready(contract) is False, repr(ready(contract)))

    # Same splice on the expl-compliant path (conclusion after both
    # facts, so only the D>E relation can block it).
    contract, party = fixtures.contract_fixture()
    terms, _, snapshot = fixtures.terms(contract, party, 2)
    ce = post("/conclusion-events", fixtures.event(
        contract, terms_version_id=terms,
        fact_at="2026-12-15T00:00:00Z", fact_precision="DATETIME"))
    payload = fixtures.draft("EXPLANATION_INITIAL", contract, party,
                             subject_refs={"conclusion_event_id": ce["id"]})
    payload["content_snapshot"]["explained_terms"] = snapshot
    inst = fixtures.issue(payload)
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    delivery = fixtures.hand(inst, party)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"], ended_at=BEFORE,
        **materials_for(inst)))
    actual = fixtures.get(
        f"/criteria/expl-compliant?contract_id={contract}"
        f"&conclusion_event_id={ce['id']}")
    h.check("R4-05-02 expl-compliant: explanation ended before its "
            "bound delivery completed is not compliant",
            actual["compliant"] is False, repr(actual))


def it_remote_beforehand():
    # (2) IT_REMOTE: materials_sent_beforehand may not be cured by a
    # delivery during or after the explanation.
    def build(delivery_at, started, ended):
        inst, contract, party = s2c.issued()
        delivery = manual_hand(inst, party, delivery_at)
        post("/explanations", fixtures.explain(
            inst, party, delivery_id=delivery["id"], method="IT_REMOTE",
            method_conditions=IT_CONDS, started_at=started,
            ended_at=ended, **materials_for(inst)))
        return contract

    contract = build("2026-11-20T10:00:00Z",
                     "2026-11-19T09:00:00Z", "2026-11-19T10:00:00Z")
    h.check("R4-05-03 IT_REMOTE delivery after the explanation ended "
            "does not satisfy materials_sent_beforehand",
            ready(contract) is False)
    contract = build("2026-11-19T09:30:00Z",
                     "2026-11-19T09:00:00Z", "2026-11-19T10:00:00Z")
    h.check("R4-05-04 IT_REMOTE delivery during the explanation (after "
            "its start) does not satisfy materials_sent_beforehand",
            ready(contract) is False)
    contract = build("2026-11-19T09:00:00Z",
                     "2026-11-19T09:00:00Z", "2026-11-19T10:00:00Z")
    h.check("R4-05-05 IT_REMOTE delivery exactly at the explanation "
            "start is not 'beforehand'",
            ready(contract) is False)
    contract = build("2026-11-19T08:00:00Z",
                     "2026-11-19T09:00:00Z", "2026-11-19T10:00:00Z")
    h.check("R4-05-06 IT_REMOTE delivery strictly before the "
            "explanation start qualifies (guard)",
            ready(contract) is True)


def report_chain():
    # (3) _report_valid_check must consume the SAME fact-chain
    # predicate: a spliced explanation (fact times before the bound
    # delivery) cannot make a report valid, and an unrelated completed
    # delivery + unrelated COMPLETED explanation cannot either.
    _, _, rep_ver = h.ensure_active_template(
        fixtures.manager, fixtures.executive, "PERIODIC_REPORT")

    # R4-H fixture self-sufficiency: register THIS suite's own
    # STATUTORY_REPORT baseline (item1..3, exactly the items the
    # reports below submit) so the required set resolves against a
    # landscape this suite owns. In canonical order the latest ACTIVE
    # baseline at this point is inherited from rw3/rw4/rw5
    # (management.inspection / management.cleaning / ...), which made
    # the guard reports below invalid for an unrelated reason
    # (RW3-M04 missing items) and masked the R4-05 predicate under
    # test. Assertions unchanged.
    ver_num = h.next_baseline_version("STATUTORY_REPORT")
    s_b, base = fixtures.manager.call("POST", h.G104 + "/baselines", {
        "legal_class": "STATUTORY_REPORT",
        "law_source_ref": f"S2O-REPORT-v{ver_num}"[:32],
        "items": [
            {"item_key": "item1", "label": "項目1",
             "item_kind": "IMPLEMENTATION_ITEM"},
            {"item_key": "item2", "label": "項目2",
             "item_kind": "IMPLEMENTATION_ITEM"},
            {"item_key": "item3", "label": "項目3",
             "item_kind": "IMPLEMENTATION_ITEM"},
        ],
        "version": ver_num,
        "effective_from": "2026-01-01",
    })
    assert s_b == 201, (s_b, base)
    s_c, _ = fixtures.executive.call(
        "POST", h.G104 + f"/baselines/{base['id']}/confirm", {})
    assert s_c == 200, s_c

    def make_report():
        contract, party = fixtures.contract_fixture()
        # S4A fixture alignment (Q5, propositions unchanged): DONE
        # items carry a fact reference to a real ACTIVE stored
        # evidence file.
        ev_id, _ = h.make_stored_file("stage2o-report-evidence")
        ev_ref = f"stored_file:{ev_id}"
        snap = h.build_snapshot_for_baseline(
            fixtures.manager, "STATUTORY_REPORT", title="定期報告書",
            extra={"implementation_items": [
                {"item": "item1", "status": "DONE",
                 "evidence_ref": ev_ref},
                {"item": "item2", "status": "DONE",
                 "evidence_ref": ev_ref},
                {"item": "item3", "status": "DONE",
                 "evidence_ref": ev_ref},
            ]})
        inst = h.create_and_issue_doc(
            fixtures.manager, fixtures.executive, "PERIODIC_REPORT",
            rep_ver, contract, party, content_snapshot=snap,
            subject_refs={"period_start": "2026-04-01",
                          "period_end": "2027-03-31"})
        return inst, party

    def report_valid(inst):
        return fixtures.get(f"/criteria/report-valid?instance_id={inst['id']}")

    inst, party = make_report()
    delivery = fixtures.hand(inst, party)  # completes 2026-11-30T12:00Z
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"],
        started_at="2026-11-20T02:00:00Z",
        ended_at="2026-11-20T02:30:00Z"))
    body = report_valid(inst)
    h.check("R4-05-07 report-valid: explanation fact times before the "
            "bound delivery completion do not validate the report "
            "(shared predicate, no independent existence path)",
            body["valid"] is False, repr(body))
    at = delivery["events"][0]["occurred_at"]
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"],
        started_at=at, ended_at=at))
    body = report_valid(inst)
    h.check("R4-05-08 report-valid: explanation bound to the delivery "
            "at its completion time validates the report (guard)",
            body["valid"] is True, repr(body))

    # PHONE report explanation: same D<=E relation on the shared path.
    inst, party = make_report()
    delivery = fixtures.hand(inst, party)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"], method="PHONE",
        method_conditions=PHONE_CONDS,
        started_at="2026-11-20T02:00:00Z",
        ended_at="2026-11-20T02:30:00Z"))
    body = report_valid(inst)
    h.check("R4-05-09 report-valid: PHONE explanation ended before "
            "its bound delivery completed does not validate",
            body["valid"] is False, repr(body))
    at = delivery["events"][0]["occurred_at"]
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"], method="PHONE",
        method_conditions=PHONE_CONDS, started_at=at, ended_at=at))
    body = report_valid(inst)
    h.check("R4-05-10 report-valid: PHONE explanation at the bound "
            "delivery completion time validates (guard)",
            body["valid"] is True, repr(body))


def honest_back_registration():
    # (4) Guard: a genuinely pre-delivery explanation, recorded later
    # with truthful fact times, keeps its qualification path. Only the
    # registration is late; the facts are not spliced.
    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    row = manual_hand(inst, party, BEFORE)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        started_at="2026-11-19T10:30:00Z",
        ended_at="2026-11-19T11:00:00Z"))
    h.check("R4-05-11 honestly back-registered pre-delivery explanation "
            "(truthful D<=E fact times) still qualifies (guard)",
            ready(contract) is True)


def boundaries():
    # (5) Per-method boundary cases.
    # IN_PERSON: D == E qualifies; D one second after E does not.
    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    row = manual_hand(inst, party, BEFORE)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at=BEFORE))
    h.check("R4-05-12 IN_PERSON delivery completed exactly at the "
            "explanation end qualifies (boundary, guard)",
            ready(contract) is True)

    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    row = manual_hand(inst, party, "2026-11-19T10:00:01Z")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at=BEFORE))
    h.check("R4-05-13 IN_PERSON delivery one second after the "
            "explanation end does not qualify (boundary)",
            ready(contract) is False)

    # DATE-precision end. CORRECTED EXPECTATION (R5-05-A, GPT ruling
    # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): the former
    # R4-05-14 positive expectation was an erroneous positive example.
    # "Not after" must be proven as left.upper <= right.lower; two
    # same-day DATE facts share the same JST-day interval, so no
    # order between them can be proven and the case must NOT qualify.
    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    row = manual_hand(inst, party, "2026-11-20")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at="2026-11-20"))
    h.check("R4-05-14 DATE end: delivery on the same DATE does NOT "
            "qualify (order unprovable; expectation corrected by "
            "R5-05-A ruling)", ready(contract) is False)

    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    row = manual_hand(inst, party, "2026-11-21")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at="2026-11-20"))
    h.check("R4-05-15 DATE end: delivery on the following DATE does "
            "not qualify (boundary)", ready(contract) is False)

    # Delivery-method variation: a bound EMAIL_SEND delivery completed
    # before the explanation end qualifies an IN_PERSON explanation.
    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    consent = s2c.consent(party)
    row = s2c.manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                     at=BEFORE, record_format="PDF")
    s2c.verify(row, row["events"][0])
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        ended_at="2026-11-19T11:00:00Z"))
    h.check("R4-05-16 EMAIL_SEND delivery completed before the "
            "IN_PERSON explanation end qualifies (guard)",
            ready(contract) is True)


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive = h.demo(2), h.guest()
    s2c.evidence, _ = h.make_stored_file("stage2o")
    for section in (splice_in_person, it_remote_beforehand, report_chain,
                    honest_back_registration, boundaries):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError,
                ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
