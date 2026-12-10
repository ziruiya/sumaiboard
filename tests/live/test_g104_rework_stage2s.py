"""RW-6 Stage 2 R5 sub-batch A: R5-01 + R5-05 (GPT ruling
SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208, pinpoint mandatory fixes).

R5-01-A (M27/COV02-M04/STAGE0-M19): a conclusion fact whose precision
  is UNKNOWN has NO determinate conclusion time. The compliance
  judgement must not substitute the stored fact_at instant to prove
  the statutory-recipients exemption (branch B) -- precision that
  cannot prove the time cannot prove compliance.
R5-01-B (M27/STAGE0-M19): the LQ correction affected-scan pre-filters
  explanation facts in SQL by COALESCE(ended_at, ended_on::datetime,
  started_at) against the correction window on the UTC-midnight axis.
  A DATE fact denotes the JST natural day [D-1 15:00Z, D 15:00Z), so
  GPT's frozen example -- correction window 2026-11-19T16:00Z..18:00Z
  vs DATE fact 2026-11-20 -- overlaps in truth yet was excluded by the
  pre-filter. The pre-filter must be widened past the JST day boundary
  and the precise overlap judgement made in code on _fact_interval.
R5-05-A (R2-02/COV02-M02/M03/M04/STAGE0-M19): "not after" must be
  proven on interval endpoints: left.upper <= right.lower. Comparing
  upper <= upper cannot prove order. Two same-day DATE facts can
  never prove an order between them (this also corrects the former
  stage2o R4-05-14 positive expectation).
R5-05-B: a MEDIA completion fact is the COMPOSITE of its necessary
  events' intervals (lower = max of lowers, upper = max of uppers),
  not the single event that happened to complete the set sorted by
  interval start.
R5-05-C: IT_REMOTE beforehand: a missing started_at means the
  pre-provision relation is UNVERIFIED; the end fact must not stand
  in for the start. GPT frozen example: real start 10:00, delivery
  10:30, end 11:00, started_at NOT registered -> not qualified.
R5-05-D: current-validity judgements (report-valid) must not credit
  explanation/delivery facts that have a time but have not yet
  happened at the query instant.

Run this suite on a FRESH g104test stack (it anchors LQ-02 and the
STATUTORY_REPORT baseline landscape itself).
"""
import json

import g104harness as h
import test_g104_rework_stage2b as fixtures
import test_g104_rework_stage2c as s2c

AFTER = "2026-11-30T13:00:00Z"
IT_CONDS = {
    "bidirectional_av": True, "materials_confirmable": True,
    "materials_sent_beforehand": True, "environment_checked": True,
    "recovery_procedure": True,
}
PHONE_CONDS = {"identity_verified": True, "materials_delivered": True,
               "qa_possible": True, "understanding": True}


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def get(path):
    return fixtures.get(path)


def ready(contract, at=AFTER):
    return get(f"/criteria/expl-ready?contract_id={contract}&at={at}")["ready"]


def materials_for(inst):
    file_id, _ = h.make_stored_file(
        "stage2s-materials-" + fixtures.tag(),
        json.dumps(inst["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    return dict(materials_content_hash=inst["content_hash"],
                materials_evidence_file_id=file_id)


def manual_hand(inst, party, at):
    row = s2c.manual(inst, party, "HAND", "DELIVERED_BASIS", at=at)
    s2c.verify(row, row["events"][0])
    return row


def issued_ready_inst():
    inst, contract, party = s2c.issued()
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    return inst, contract, party


# ---------------------------------------------------------------------------
# R5-01-A: UNKNOWN precision must not be substituted with fact_at.
# ---------------------------------------------------------------------------
def unknown_precision():
    def exemption_case(precision, mutate_unknown, expected, label):
        contract, party = fixtures.contract_fixture()
        row = post("/exemptions", dict(
            party_id=party, legal_basis="RULE30-1",
            qualification_evidence="proof"))
        post(f"/exemptions/{row['id']}/confirm",
             dict(valid_from="2026-11-01T00:00:00Z", valid_to=None), 200,
             client=fixtures.executive)
        ce = post("/conclusion-events", fixtures.event(
            contract, fact_at="2026-11-20T10:00:00Z",
            fact_precision=precision))
        if mutate_unknown:
            # The API only admits DATE/DATETIME; UNKNOWN-precision rows
            # exist from legacy/other writers and reach the compliance
            # judgement directly, so the row is set by SQL here.
            # PATCH-04-09 (G1-05 B1): an UNKNOWN-precision row is
            # only physically lawful with both fact values NULL.
            h.sql("UPDATE conclusion_events SET fact_precision='UNKNOWN', "
                  "fact_at=NULL, fact_date=NULL "
                  f"WHERE id={ce['id']}")
        actual = get(f"/criteria/expl-compliant?contract_id={contract}"
                     f"&conclusion_event_id={ce['id']}")
        h.check(label, actual["compliant"] is expected
                and (expected or actual.get("branch") is None),
                repr(actual))

    exemption_case("DATETIME", False, True,
                   "R5-01-A guard: DATETIME conclusion at an instant the "
                   "exemption covers is COMPLIANT via branch B")
    exemption_case("DATETIME", True, False,
                   "R5-01-A UNKNOWN precision: the stored fact_at instant "
                   "must not be substituted to prove the exemption; "
                   "compliance is not provable")


# ---------------------------------------------------------------------------
# R5-01-B: LQ correction scan must not pre-filter DATE facts on UTC midnight.
# ---------------------------------------------------------------------------
def lq_correction_jst():
    s, vers = fixtures.manager.call(
        "GET", h.G104 + "/legal-confirmations/LQ-02/versions")
    assert s == 200, (s, vers)
    if not vers:
        # R5 fixture correction (R5-03-A ruling, assertions
        # unchanged): the original registration backdated the first
        # CONFIRMED version to 2026-11-01 -- an elapsed, never-covered
        # period at registration time (test-stack now is 2026-11-30),
        # which is exactly the retroactive new-coverage registration
        # R5-03-A forbids in the upsert itself. The whole LQ section
        # is re-anchored to December 2026 below, preserving the
        # relative geometry of GPT's frozen example (correction
        # window inside the target DATE's JST natural day; the guard
        # DATE's JST day ends at 15:00Z before the window).
        s, b = fixtures.manager.call("POST", h.G104 + "/legal-confirmations", {
            "lq_id": "LQ-02", "status": "CONFIRMED", "owner": "法務確認担当",
            "basis_ref": "stage2s-lq02-confirmed",
            "scope": "変更説明の電話完了可否",
            "effective_from": "2026-12-01T00:00:00Z",
        })
        h.check("R5-01-B fixture: LQ-02 CONFIRMED from 2026-12-01 registered",
                s in (200, 201), repr((s, b)))
    _, _, chg_ver = h.ensure_active_template(
        fixtures.manager, fixtures.executive, "EXPLANATION_CHANGE")
    party = h.clone_party(fixtures.tag())
    contract = h.clone_contract(fixtures.tag(), owner_party_id=party)
    inst = h.create_and_issue_doc(fixtures.manager, fixtures.executive,
                                  "EXPLANATION_CHANGE", chg_ver,
                                  contract, party)

    def phone_explain(ended):
        s, b = fixtures.manager.call("POST", h.G104 + "/explanations", {
            "instance_id": inst["id"], "party_id": party, "method": "PHONE",
            "method_conditions": PHONE_CONDS,
            "started_at": ended, "ended_at": ended,
            "outcome": "COMPLETED", "understanding_confirmed": True,
        })
        assert s == 201, (s, b)
        return b

    target = phone_explain("2026-12-20")   # DATE fact, JST day 2026-12-20
    guard = phone_explain("2026-12-19")    # DATE fact, JST day 2026-12-19
    evf, _ = h.make_stored_file("stage2s-lq-evidence")
    s, b = fixtures.manager.call(
        "POST", h.G104 + "/legal-confirmations/LQ-02/corrections", {
            "correction_kind": "ORIGINAL_DETERMINATION_ERROR",
            "reason": "当初の法務確認判定が誤りであったことが判明した",
            "evidence_file_id": evf,
            "affected_from": "2026-12-19T16:00:00Z",
            "affected_to": "2026-12-19T18:00:00Z",
        })
    h.check("R5-01-B fixture: correction 2026-12-19T16:00Z..18:00Z registered",
            s == 201, repr((s, b)))
    s, tasks = fixtures.manager.call(
        "GET", h.G104 + "/legal-confirmations/LQ-02/correction-tasks")
    assert s == 200 and isinstance(tasks, list), (s, tasks)
    swept = {t["explanation_record_id"] for t in tasks}
    h.check("R5-01-B GPT example: correction window 2026-12-19 "
            "16:00Z-18:00Z overlaps the JST natural day of DATE "
            "2026-12-20, so its explanation is swept into correction "
            "tasks (UTC-midnight pre-filter must not lose it)",
            target["id"] in swept, repr(swept))
    h.check("R5-01-B guard: DATE 2026-12-19 (JST day ends "
            "2026-12-19T15:00Z, before the correction window) is NOT "
            "swept", guard["id"] not in swept, repr(swept))


# ---------------------------------------------------------------------------
# R5-05-A: order must be proven left.upper <= right.lower.
# ---------------------------------------------------------------------------
def endpoint_order():
    # GPT frozen example: delivery 2026-11-20 15:00 JST
    # (= 2026-11-20T06:00:00Z) vs explanation DATE 2026-11-20.
    inst, contract, party = issued_ready_inst()
    row = manual_hand(inst, party, "2026-11-20T06:00:00Z")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at="2026-11-20"))
    h.check("R5-05-A1 delivery at 2026-11-20 15:00 JST against a DATE "
            "2026-11-20 explanation end cannot prove D <= E",
            ready(contract) is False)

    # Two DATE facts on the same day never prove an order.
    inst, contract, party = issued_ready_inst()
    row = manual_hand(inst, party, "2026-11-20")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at="2026-11-20"))
    h.check("R5-05-A2 same-day DATE delivery and DATE explanation end "
            "do not prove an order (corrects former R4-05-14)",
            ready(contract) is False)

    # Guard: delivery instant on the previous JST day is provably
    # not after the DATE end.
    inst, contract, party = issued_ready_inst()
    row = manual_hand(inst, party, "2026-11-19T14:00:00Z")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"], ended_at="2026-11-20"))
    h.check("R5-05-A3 guard: delivery 2026-11-19T14:00:00Z (JST "
            "2026-11-19) is provably not after DATE 2026-11-20",
            ready(contract) is True)


# ---------------------------------------------------------------------------
# R5-05-B: MEDIA completion fact = composite of necessary-event intervals.
# ---------------------------------------------------------------------------
def media_composite():
    def media_delivery(inst, party, events):
        row = post("/deliveries/register-manual", s2c.manual_payload(
            inst, party, "MEDIA", record_format="PDF",
            events=[dict(event_type=t, evidence_file_id=s2c.evidence,
                         occurred_at=at) for t, at in events]))
        for event in row["events"]:
            s2c.verify(row, event)
        return row

    # RECORD_COMPLETED as DATE 2026-11-20 carries an upper of
    # 2026-11-20T15:00Z; RECEIPT_CONFIRMED at 2026-11-19T16:00Z is the
    # event that completes the set under start-order sorting. The
    # composite completion upper is 2026-11-20T15:00Z, so an
    # explanation ending 2026-11-19T17:00:00Z is NOT provably after
    # completion.
    inst, contract, party = issued_ready_inst()
    s2c.consent(party)
    row = media_delivery(inst, party, [
        ("RECORD_COMPLETED", "2026-11-20"),
        ("RECEIPT_CONFIRMED", "2026-11-19T16:00:00Z"),
    ])
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        ended_at="2026-11-19T17:00:00Z"))
    h.check("R5-05-B1 MEDIA completion keeps the DATE event's upper: "
            "explanation ended 2026-11-19T17:00:00Z cannot prove the "
            "composite completion (upper 2026-11-20T15:00Z) preceded it",
            ready(contract) is False)

    # Guard: explanation ending after the composite upper qualifies.
    inst, contract, party = issued_ready_inst()
    s2c.consent(party)
    row = media_delivery(inst, party, [
        ("RECORD_COMPLETED", "2026-11-20"),
        ("RECEIPT_CONFIRMED", "2026-11-19T16:00:00Z"),
    ])
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        ended_at="2026-11-21T00:00:00Z"))
    h.check("R5-05-B2 guard: explanation ended 2026-11-21T00:00:00Z "
            "is provably after the composite MEDIA completion",
            ready(contract) is True)

    # Guard: two instant events compose to the later instant.
    inst, contract, party = issued_ready_inst()
    s2c.consent(party)
    row = media_delivery(inst, party, [
        ("RECORD_COMPLETED", "2026-11-19T10:00:00Z"),
        ("RECEIPT_CONFIRMED", "2026-11-19T11:00:00Z"),
    ])
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        ended_at="2026-11-19T12:00:00Z"))
    h.check("R5-05-B3 guard: instant MEDIA events compose to the "
            "later instant and qualify an explanation ending after it",
            ready(contract) is True)


# ---------------------------------------------------------------------------
# R5-05-C: IT_REMOTE with started_at missing is unverified.
# ---------------------------------------------------------------------------
def it_remote_missing_start():
    def build(delivery_at, started, ended):
        inst, contract, party = issued_ready_inst()
        row = manual_hand(inst, party, delivery_at)
        payload = fixtures.explain(
            inst, party, delivery_id=row["id"], method="IT_REMOTE",
            method_conditions=IT_CONDS, ended_at=ended,
            **materials_for(inst))
        if started is not None:
            payload["started_at"] = started
        post("/explanations", payload)
        return contract

    # GPT frozen example: real start 10:00, delivery 10:30, end 11:00,
    # but started_at was never registered -> beforehand unverified.
    contract = build("2026-11-19T10:30:00Z", None, "2026-11-19T11:00:00Z")
    h.check("R5-05-C1 IT_REMOTE delivery 10:30 / end 11:00 with "
            "started_at NOT registered does not satisfy "
            "materials_sent_beforehand (end must not stand in for start)",
            ready(contract) is False)
    # Guard: registered start 10:00 with delivery strictly before it.
    contract = build("2026-11-19T09:30:00Z", "2026-11-19T10:00:00Z",
                     "2026-11-19T11:00:00Z")
    h.check("R5-05-C2 guard: IT_REMOTE delivery 09:30 strictly before "
            "the registered start 10:00 qualifies",
            ready(contract) is True)


# ---------------------------------------------------------------------------
# R5-05-D: report-valid must not credit future facts.
# ---------------------------------------------------------------------------
def report_future_facts():
    _, _, rep_ver = h.ensure_active_template(
        fixtures.manager, fixtures.executive, "PERIODIC_REPORT")
    ver_num = h.next_baseline_version("STATUTORY_REPORT")
    s_b, base = fixtures.manager.call("POST", h.G104 + "/baselines", {
        "legal_class": "STATUTORY_REPORT",
        "law_source_ref": f"S2S-REPORT-v{ver_num}"[:32],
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
        ev_id, _ = h.make_stored_file("stage2s-report-evidence")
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
        # The instance is issued at the app clock (2026-11-30); the
        # past-chain guard below needs issuance before its 2026-11-20
        # fact chain (materials validity binds issued_at <= begin).
        h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
              f"WHERE id={inst["id"]}")
        return inst, party

    def report_valid(inst):
        return get(f"/criteria/report-valid?instance_id={inst['id']}")

    # Facts dated AFTER the query instant (app clock 2026-11-30
    # 12:00Z): timed, but not yet happened -> not currently complete.
    inst, party = make_report()
    row = manual_hand(inst, party, "2026-12-05T10:00:00Z")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        started_at="2026-12-05T10:00:00Z",
        ended_at="2026-12-05T10:00:00Z"))
    body = report_valid(inst)
    h.check("R5-05-D1 report-valid: explanation/delivery facts at "
            "2026-12-05 (after the 2026-11-30 query instant) do not "
            "make the report currently valid",
            body["valid"] is False, repr(body))

    # Guard: the same chain completed in the past validates.
    inst, party = make_report()
    row = manual_hand(inst, party, "2026-11-20T10:00:00Z")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=row["id"],
        started_at="2026-11-20T10:00:00Z",
        ended_at="2026-11-20T10:00:00Z"))
    body = report_valid(inst)
    h.check("R5-05-D2 guard: explanation/delivery facts completed "
            "2026-11-20 (before the query instant) validate the report",
            body["valid"] is True, repr(body))


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive = h.demo(2), h.guest()
    s2c.evidence, _ = h.make_stored_file("stage2s")
    for section in (unknown_precision, lq_correction_jst, endpoint_order,
                    media_composite, it_remote_missing_start,
                    report_future_facts):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError,
                ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
