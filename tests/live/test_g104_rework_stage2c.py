"""RW-6 Stage 2 B counterexamples through the live G1-04 routes."""
import json

import g104harness as h
import test_g104_rework_stage2b as fixtures

BEFORE = "2026-11-19T10:00:00Z"
DURING = "2026-11-20T10:00:00Z"
RELEASE = "2026-11-30T12:00:00Z"
AFTER = "2026-11-30T13:00:00Z"


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def consent(party, methods=("EMAIL_SEND", "MEDIA"), **overrides):
    payload = dict(party_id=party, scope_type="SPECIFIC",
                   scope_types=["EXPLANATION_INITIAL"], method_types=list(methods),
                   record_format="PDF", acquisition_channel="WEB",
                   presentation_snapshot=dict(version="1", presented_at="2026-11-09T00:00:00Z",
                                              channel="WEB"),
                   consent_obtained_at="2026-11-10T00:00:00Z", confirmer_evidence="signed")
    row = post("/consents", dict(payload, **overrides))
    return post(f"/consents/{row['id']}/activate", {}, 200, client=fixtures.executive)


def issued():
    contract, party = fixtures.contract_fixture()
    return fixtures.issue(fixtures.draft("EXPLANATION_INITIAL", contract, party)), contract, party


def manual_payload(inst, party, method="HAND", at=BEFORE, events=(), **overrides):
    return dict(dict(instance_id=inst["id"], method=method, destination_snapshot={"party_id": party},
                     execution_idempotency_key=fixtures.tag(), occurred_at=at,
                     events=list(events)), **overrides)


def manual(inst, party, method, event_type, at=BEFORE, **overrides):
    return post("/deliveries/register-manual", manual_payload(
        inst, party, method, at, [dict(event_type=event_type, evidence_file_id=evidence)],
        **overrides))


def verify(row, event, status=201, reason=None, file_id=None):
    return post(f"/deliveries/{row['id']}/verifications",
                dict(event_id=event["id"], evidence_file_id=file_id or evidence,
                     verification_result="PASSED"), status, reason)


def attempt(inst, row):
    status = fixtures.get(f"/instances/{inst['id']}/delivery-status")
    return next(d for d in status["attempts"] if d["id"] == row["id"])


def completion(label, inst, row, legal, completed):
    actual = attempt(inst, row)
    h.check(label, (actual["legality_assessment"], actual["completed"]) == (legal, completed),
            repr((actual["legality_assessment"], actual["completed"])))


def consent_and_blocks():
    inst, _, party = issued()
    auth = consent(party)
    good = manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED", record_format="PDF")
    verify(good, good["events"][0])
    completion("M01 pre-withdrawal legal", inst, good, "LEGAL", True)
    withdrawal = f"/consents/{auth['id']}/withdraw"
    post(withdrawal, dict(withdrawal_channel="WEB", scope_document_types=[]), 422, "scope_document_types")
    post(withdrawal, dict(withdrawal_channel="WEB", scope_document_types=[{}]), 422, "scope_document_types")
    post(withdrawal, dict(withdrawal_channel="WEB", scope_document_types=["PERIODIC_REPORT"]),
         422, "scope_document_types")
    request = dict(withdrawal_channel="WEB", scope_document_types=["EXPLANATION_INITIAL"])
    done = post(withdrawal, request, 200)
    affected = [g["id"] for g in auth["grants"]]
    h.check("M07 real affected grants", done.get("affected_grant_ids") == affected, repr(done))
    retry = post(withdrawal, request, 200)
    h.check("M07 exact retry returns the same affected grants",
            retry.get("affected_grant_ids") == affected, repr(retry))
    post(withdrawal, dict(request, withdrawal_channel="PHONE"), 409, "撤回")
    completion("M01 later withdrawal preserves historical legality", inst, good, "LEGAL", True)
    ended = next(g["grant_valid_to"] for g in done["grants"] if g["method_type"] == "EMAIL_SEND")
    at_end = manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED", at=ended, record_format="PDF")
    verify(at_end, at_end["events"][0])
    completion("M01 grant end is exclusive", inst, at_end, "UNVERIFIED", False)
    h.sql(f"UPDATE consent_grants SET end_reason='ORIGINAL_ERROR' WHERE consent_id={auth['id']}")
    completion("M01 original error removes historical basis", inst, good, "UNVERIFIED", False)

    inst, _, party = issued()
    consent(party)
    block_payload = dict(party_id=party, received_at=DURING, source_note="oral stop")
    block = post("/provision-blocks", dict(block_payload, scope={"method_types": ["EMAIL_SEND"]}))
    for at, completed in ((BEFORE, True), (DURING, False)):
        row = manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED", at=at, record_format="PDF")
        verify(row, row["events"][0])
        completion("M02 active interval " + at, inst, row, "LEGAL" if completed else "UNVERIFIED", completed)
    stopped = row
    release = post(f"/provision-blocks/{block['id']}/release", {"confirmed": True}, 200)
    completion("M02 release preserves the stop interval", inst, stopped, "UNVERIFIED", False)
    h.check("M02 release persists its effective instant", release.get("ended_at") is not None, repr(release))
    row = manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                 at=release.get("ended_at", AFTER), record_format="PDF")
    verify(row, row["events"][0])
    completion("M02 post-release fact authorized", inst, row, "LEGAL", True)
    for bad in ({"document_types": 7}, {"method_types": ["HAND"]}, {"unknown": []},
                {"document_types": ["DOES_NOT_EXIST"]}, {"method_types": [None]}):
        post("/provision-blocks", dict(block_payload, scope=bad), 422, "scope")
    h.sql(f"UPDATE provision_blocks SET scope='{{\"method_types\":42}}' WHERE id={block['id']}")
    completion("M06 malformed persisted scope fails closed", inst, stopped, "UNVERIFIED", False)
    active = post("/provision-blocks", dict(block_payload, scope={"method_types": ["EMAIL_SEND"]}))
    bad_scope = json.dumps({"method_types": "MEDIA"})
    h.sql(f"UPDATE provision_blocks SET scope='{bad_scope}' WHERE id={active['id']}")
    post("/deliveries/execute", dict(instance_id=inst["id"], method="EMAIL_SEND", record_format="PDF",
                                     destination_snapshot={"party_id": party},
                                     execution_idempotency_key=fixtures.tag()), 422, "scope が不正")
    post(f"/provision-blocks/{active['id']}/formalize", {}, 422, "scope が不正")


def format_and_idempotency():
    inst, _, party = issued()
    consent(party)
    for fmt, expected in ((None, False), ("DOCX", False), ("PDF", True)):
        row = manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED", record_format=fmt)
        verify(row, row["events"][0])
        completion(f"COV01-M03 bound evidence with format {fmt!r}", inst, row,
                   "LEGAL" if expected else "UNVERIFIED", expected)

    payload = manual_payload(inst, party, events=[dict(event_type="DELIVERED_BASIS")])
    route = "/deliveries/register-manual"
    first = post(route, payload)
    h.check("M11 identical manual retry", post(route, payload).get("id") == first["id"])
    modified_dest = {"party_id": party, "address": "another location"}
    for changes in (dict(destination_snapshot=modified_dest), dict(record_format="PDF"),
                    dict(method_type="MEDIA"), dict(occurred_at=DURING),
                    dict(events=[dict(event_type="FAILED")])):
        post(route, dict(payload, **changes), 409, "execution_idempotency_key")
    post(route, dict(payload, execution_idempotency_key=fixtures.tag(), occurred_at=None),
         422, "occurred_at")
    post(route, dict(payload, execution_idempotency_key=fixtures.tag(), occurred_at=None, events=[]),
         422, "occurred_at")
    empty = post(route, dict(payload, execution_idempotency_key=fixtures.tag(), events=[]))
    h.check("M12 occurrence survives registration without events",
            empty.get("manual_occurred_at") == "2026-11-19T10:00:00" and not empty["completed"], repr(empty))
    event_only = dict(payload, execution_idempotency_key=fixtures.tag(), occurred_at=None,
                      events=[dict(event_type="DELIVERED_BASIS", occurred_at=BEFORE)])
    event_row = post(route, event_only)
    h.check("M12 explicit occurrence separate from registration",
            event_row["events"][0]["occurred_at"] == "2026-11-19T10:00:00"
            and event_row["initiated_at"] != event_row["events"][0]["occurred_at"], repr(event_row))
    exec_payload = dict(instance_id=inst["id"], method="EMAIL_SEND", record_format="PDF",
                        destination_snapshot={"party_id": party, "email": "a@example.test"},
                        execution_idempotency_key=fixtures.tag())
    first = post("/deliveries/execute", exec_payload)
    h.check("M11 identical execution retry", post("/deliveries/execute", exec_payload).get("id") == first["id"])
    for changes in (dict(destination_snapshot={"party_id": party, "email": "b@example.test"}),
                    dict(record_format="DOCX"), dict(method_type="MEDIA"),
                    dict(initial_event="DISPATCHED", occurred_at=DURING)):
        post("/deliveries/execute", dict(exec_payload, **changes), 409, "execution_idempotency_key")
    post(route, dict(payload, method="EMAIL_SEND", execution_idempotency_key=exec_payload["execution_idempotency_key"]),
         409, "execution_idempotency_key")


def media():
    inst, _, party = issued()
    consent(party)
    route = "/deliveries/register-manual"
    for label, types, verified, legality, completed in (
        ("record only", ["RECORD_COMPLETED"], [0], None, False),
        ("actual receipt", ["RECORD_COMPLETED", "RECEIPT_CONFIRMED"], [0, 1], None, True),
        ("postal arrival", ["RECORD_COMPLETED", "DELIVERED_BASIS"], [0, 1], None, True),
        ("receipt only", ["RECEIPT_CONFIRMED"], [0], None, False),
        ("no verification", ["RECORD_COMPLETED", "DELIVERED_BASIS"], [], None, False),
        ("illegal", ["RECORD_COMPLETED", "DELIVERED_BASIS"], [0, 1], "ILLEGAL_RECORDED", False),
        ("invalidated receipt", ["RECORD_COMPLETED", "RECEIPT_CONFIRMED"], [0, 1], None, False),
    ):
        row = post(route, manual_payload(inst, party, "MEDIA", record_format="PDF",
                                        legality_assessment=legality,
                                        events=[dict(event_type=t, evidence_file_id=evidence) for t in types]))
        for idx in verified:
            verify(row, row["events"][idx])
        if label == "invalidated receipt":
            post(f"/deliveries/{row['id']}/events",
                 dict(event_type="CORRECTION", occurred_at=DURING, correction_effect="INVALIDATE",
                      corrects_event_id=row["events"][1]["id"]))
        completion("M14 " + label, inst, row,
                   legality or ("LEGAL" if 0 in verified and types[0] == "RECORD_COMPLETED" else "UNVERIFIED"),
                   completed)
    row = post(route, manual_payload(inst, party, "MEDIA", record_format="PDF",
                                    events=[dict(event_type="RECORD_COMPLETED", evidence_file_id=evidence),
                                            dict(event_type="RECEIPT_CONFIRMED")]))
    verify(row, row["events"][0])
    verify(row, row["events"][1], 422, "証憑")
    completion("M14 empty receipt evidence", inst, row, "LEGAL", False)
    receipt_file, _ = h.make_stored_file("stage2c-receipt", b"actual receipt evidence")
    event = post(f"/deliveries/{row['id']}/events", dict(event_type="RECEIPT_CONFIRMED",
                                                         occurred_at=DURING, evidence_file_id=receipt_file))
    verify(row, event["event"], 422, "対象イベントに紐付く証憑")
    verify(row, event["event"], file_id=receipt_file)
    completion("M14 object-bound receipt evidence", inst, row, "LEGAL", True)


def ready(contract, at, expected, label):
    actual = fixtures.get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    h.check(label, actual["ready"] is expected and (
        expected or (actual.get("branch") is None
                     and any("指定時点" in reason for reason in actual.get("reasons", [])))
    ), repr(actual))


def explanation():
    inst, contract, party = issued()
    row = fixtures.hand(inst, party)
    post("/explanations", fixtures.explain(inst, party, delivery_id=row["id"], ended_at=None))
    ready(contract, AFTER, False, "COV02-M03 unknown explanation timing")
    post("/explanations", fixtures.explain(inst, party, delivery_id=row["id"], ended_at=AFTER))
    ready(contract, BEFORE, False, "COV02-M03 future delivery and explanation")
    ready(contract, "2026-11-30T12:45:00Z", False, "COV02-M03 future explanation only")
    ready(contract, AFTER, True, "COV02-M03 established at the boundary")

    contract, party = fixtures.contract_fixture()
    payload = fixtures.draft("EXPLANATION_INITIAL", contract, party)
    inst = post("/instances", payload)
    post("/explanations", fixtures.explain(inst, party, ended_at=BEFORE))
    post(f"/instances/{inst['id']}/second-confirm", {}, 200, client=fixtures.executive)
    post(f"/instances/{inst['id']}/issue", {}, 200)
    fixtures.hand(inst, party)
    ready(contract, AFTER, False, "COV02-M02 draft explanation without materials binding")

    contract, party = fixtures.contract_fixture()
    inst = post("/instances", fixtures.draft("EXPLANATION_INITIAL", contract, party))
    materials_file, _ = h.make_stored_file(
        "stage2c-equivalent", json.dumps(inst["content_snapshot"], sort_keys=True,
                                        ensure_ascii=False).encode(), "application/json")
    materials = dict(materials_content_hash=inst["content_hash"], materials_evidence_file_id=materials_file)
    post("/explanations", fixtures.explain(inst, party, ended_at=BEFORE,
                                         **dict(materials, materials_content_hash="f" * 64)),
         422, "materials_content_hash")
    post("/explanations", fixtures.explain(inst, party, ended_at=BEFORE,
                                         **dict(materials, materials_evidence_file_id=evidence)),
         422, "materials_evidence_file_id の資料内容")
    post("/explanations", fixtures.explain(inst, party, ended_at=BEFORE, **materials))
    post(f"/instances/{inst['id']}/second-confirm", {}, 200, client=fixtures.executive)
    post(f"/instances/{inst['id']}/issue", {}, 200)
    delivery = fixtures.hand(inst, party)
    # R3 R2-02 construction correction (disclosed): equivalent materials
    # plus a merely coexisting, unbound delivery no longer qualifies --
    # the explanation must bind that delivery as its fact chain.
    ready(contract, AFTER, False, "COV02-M02 equivalent materials alone (unbound) do not qualify")
    # R4-05 construction correction (disclosed): GPT R3 named this very
    # positive -- a newly registered explanation with ended_at=BEFORE
    # bound to a HAND delivery that only completed afterwards (execute
    # time 2026-11-30T12:00Z) -- as a post-hoc splice. The bound
    # explanation's fact end is now the truthful 2026-11-30T12:30:00Z,
    # after the delivery it binds; the assertion target (equivalent
    # pre-issuance materials + bound delivery qualify) is unchanged.
    post("/explanations", fixtures.explain(inst, party, delivery_id=delivery["id"],
                                         ended_at="2026-11-30T12:30:00Z", **materials))
    ready(contract, AFTER, True, "COV02-M02 equivalent pre-issuance materials count after issuance when bound to the delivery")



def precision_comparison():
    for material_at, conclusion_at, precision, expected in (
        ("2026-11-20", "2026-11-21", "DATE", True),
        # R4-01 (M27 residual): the DATE material day is the JST natural
        # day [2026-11-19T15:00Z, 2026-11-20T15:00Z), so it fully
        # precedes a conclusion instant at its JST day end. The pre-R4
        # expectation (False) encoded the old UTC-midnight day boundary.
        ("2026-11-20", "2026-11-20T15:00:00Z", "DATETIME", True),
        ("2026-11-20T10:00:00Z", "2026-11-20", "DATE", False),
        ("2026-11-20T10:00:00Z", "2026-11-20T15:00:00Z", "DATETIME", True),
        ("2026-11-20T15:00:00Z", "2026-11-20T15:00:00Z", "DATETIME", False),
        (None, "2026-11-20T15:00:00Z", "DATETIME", False),
    ):
        contract, party = fixtures.contract_fixture()
        terms, _, snapshot = fixtures.terms(contract, party, 2)
        ce = post("/conclusion-events", fixtures.event(contract, terms_version_id=terms,
                                                        fact_at=conclusion_at, fact_precision=precision))
        payload = fixtures.draft("EXPLANATION_INITIAL", contract, party,
                                 subject_refs={"conclusion_event_id": ce["id"]})
        payload["content_snapshot"]["explained_terms"] = snapshot
        inst = fixtures.issue(payload)
        # Date-only seeded issue attribution is out of scope. Use an exact historical issuance.
        h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' WHERE id={inst['id']}")
        # R5 fixture repair (R5-05-A ruling, assertions unchanged):
        # for a DATE material fact, a bound delivery completed on the
        # SAME DATE cannot prove D <= E (left.upper <= right.lower
        # fails for two same-day DATE facts), which would mask the
        # explanation-vs-conclusion comparison under test. The
        # delivery is therefore placed on the previous DATE, whose
        # interval provably precedes the explanation day.
        delivery_at = material_at
        if material_at == "2026-11-20":
            delivery_at = "2026-11-19"
        delivery = manual(inst, party, "HAND", "DELIVERED_BASIS", at=delivery_at or BEFORE)
        verify(delivery, delivery["events"][0])
        explanation = post("/explanations", fixtures.explain(inst, party, delivery_id=delivery["id"],
                                                            ended_at=material_at))
        if material_at == "2026-11-20":
            event = delivery["events"][0]
            h.check("M19 DATE facts have no invented timestamp",
                    event.get("occurred_on") == delivery_at and event["occurred_at"] is None
                    and explanation.get("ended_on") == material_at and explanation["ended_at"] is None,
                    repr((event, explanation)))
        actual = fixtures.get(f"/criteria/expl-compliant?contract_id={contract}&conclusion_event_id={ce['id']}")
        h.check(f"M19 {material_at!r} precedes {conclusion_at!r}", actual["compliant"] is expected
                and (expected or any("事前" in reason for reason in actual.get("reasons", []))), repr(actual))
        if expected and precision == "DATETIME":
            h.sql(f"UPDATE conclusion_events SET fact_precision='UNKNOWN', fact_at=NULL, fact_date=NULL WHERE id={ce['id']}")
            result = fixtures.get(f"/criteria/expl-compliant?contract_id={contract}&conclusion_event_id={ce['id']}")
            h.check("M19 known facts cannot precede an unknown conclusion time",
                    result["compliant"] is False and any("事前" in reason for reason in result["reasons"]),
                    repr(result))


def exemptions():
    for kind, default_end, proposed_end, cases in (
        ("EXPIRY_NATURAL", None, None, [(AFTER, True)]),
        ("EXPIRY_NATURAL", DURING, None, [(BEFORE, True), (DURING, False)]),
        ("FUTURE_REVOCATION", None, AFTER, [(RELEASE, True), (AFTER, False)]),
        ("ORIGINAL_ERROR", None, None, [(BEFORE, False), (AFTER, False)]),
    ):
        contract, party = fixtures.contract_fixture()
        row = post("/exemptions", dict(party_id=party, legal_basis="RULE30-1", qualification_evidence="proof"))
        path = f"/exemptions/{row['id']}"
        post(path + "/confirm", dict(valid_from="2026-11-01T00:00:00Z", valid_to=default_end),
             200, client=fixtures.executive)
        if kind == "EXPIRY_NATURAL" and default_end is None:
            post(path + "/end", dict(end_kind=kind, end_reason="test"), 422, "valid_to")
        else:
            if kind == "FUTURE_REVOCATION":
                post(path + "/end", dict(end_kind=kind, valid_to=BEFORE, end_reason="test"),
                     422, "valid_to")
            post(path + "/end", dict(end_kind=kind, valid_to=proposed_end, end_reason="test"), 200)
        for at, expected in cases:
            ready(contract, at, expected, f"COV02-M06 {kind} at {at}")


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive = h.demo(2), h.guest()
    evidence, _ = h.make_stored_file("stage2c")
    for section in (consent_and_blocks, format_and_idempotency, media, explanation, precision_comparison, exemptions):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError, ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
