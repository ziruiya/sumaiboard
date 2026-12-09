"""RW-6 Stage 2 A2 explanation, conclusion and book counterexamples."""
import hashlib
import json
import uuid

import g104harness as h


STATUTORY_ITEMS = (
    "rental_housing", "management_method", "contract_period", "remuneration",
    "renewal_termination", "manager_registration", "management_services",
    "subcontracting", "liability", "owner_reporting", "tenant_notification",
)


def tag():
    return "A2-" + uuid.uuid4().hex[:10]


def post(path, payload, status=201, reason=None, client=None):
    actual, body = (client or manager).call("POST", h.G104 + path, payload)
    h.check(f"{path} returns {status} {reason or ''}",
            actual == status and (reason is None or reason in str(body.get("detail"))),
            repr((actual, body)))
    return body


def get(path):
    status, body = manager.call("GET", h.G104 + path)
    assert status == 200, (path, status, body)
    return body


def contract_fixture():
    party = h.clone_party(tag())
    return h.clone_contract(tag(), owner_party_id=party), party


def terms(contract, party, version=1):
    explained_terms = {"owner_party_id": party, "fee": version}
    snapshot = json.dumps(explained_terms, sort_keys=True)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snapshot)}',"
          + ("'2026-01-01'," if version == 1 else "'2026-06-01',")
          + ("'2026-06-01')" if version == 1 else "NULL)"))
    row = h.sql(f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
                f"AND terms_version={version}")
    digest = hashlib.sha256(json.dumps(json.loads(snapshot), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return int(row), digest, explained_terms


def event(contract, **overrides):
    return dict(dict(contract_id=contract, event_kind="INITIAL", source="MANUAL",
                     fact_at="2026-12-15T00:00:00Z"), **overrides)


def draft(doc_type, contract, party, **overrides):
    _, _, version = h.ensure_active_template(manager, executive, doc_type)
    snap = h.build_snapshot_for_baseline(manager, h.LEGAL_CLASS_BY_DOC_TYPE[doc_type])
    payload = dict(document_type=doc_type, template_version_id=version,
                   management_contract_id=contract, recipient_party_id=party,
                   business_root_key=tag(), content_snapshot=snap, applicability_mode="FULL")
    return dict(payload, **overrides)


def issue(payload):
    row = post("/instances", payload)
    post(f"/instances/{row['id']}/second-confirm", {}, 200, client=executive)
    return post(f"/instances/{row['id']}/issue", {}, 200)


def hand(instance, party):
    return post("/deliveries/execute", {
        "instance_id": instance["id"], "method": "HAND",
        "destination_snapshot": {"party_id": party, "address": "手交"},
        "execution_idempotency_key": tag(),
    })


def explain(instance, party, **overrides):
    return dict(dict(instance_id=instance["id"], party_id=party,
                     outcome="COMPLETED", understanding_confirmed=True,
                     method="IN_PERSON", ended_at="2026-11-30T00:00:00Z"), **overrides)


def confirmation_types():
    contract, party = contract_fixture()
    cases = (
        ("EXPLANATION_INITIAL", "IT_REMOTE",
         ("bidirectional_av", "materials_confirmable", "materials_sent_beforehand",
          "environment_checked", "recovery_procedure")),
        ("PERIODIC_REPORT", "PHONE",
         ("identity_verified", "materials_delivered", "qa_possible", "understanding")),
    )
    for doc_type, method, keys in cases:
        inst = post("/instances", draft(doc_type, contract, party))
        valid = dict.fromkeys(keys, True)
        post("/explanations", explain(inst, party, method=method, method_conditions=valid))
        for value in ("false", 1, 0, {"confirmed": True}, {}, False):
            post("/explanations", explain(inst, party, method=method,
                 method_conditions=dict(valid, **{keys[0]: value})), 422, keys[0])
        post("/explanations", explain(inst, party, method=method,
             method_conditions={k: True for k in keys[1:]}), 422, keys[0])


def compliance_and_duty():
    contract, party = contract_fixture()
    tv, _, _ = terms(contract, party)
    other_tv, digest, explained_terms = terms(contract, party, 2)
    change = post("/conclusion-events", event(contract, event_kind="CHANGE",
                                              terms_version_id=other_tv, source_ref=tag()))
    path = (f"/criteria/expl-compliant?contract_id={contract}"
            f"&conclusion_event_id={change['id']}")
    old = issue(draft("EXPLANATION_INITIAL", contract, party))
    delivery = hand(old, party)
    post("/explanations", explain(old, party, delivery_id=delivery["id"]))
    result = get(path)
    h.check("COV02-M04 unrelated earlier explanation fails for change",
            result.get("compliant") is False and result.get("branch") is None
            and any("締結事実" in reason for reason in result.get("reasons", [])), repr(result))

    payload = draft("EXPLANATION_CHANGE", contract, party,
                    subject_refs={"conclusion_event_id": change["id"]})
    payload["content_snapshot"]["proposed_terms_hash"] = digest
    payload["content_snapshot"]["explained_terms"] = dict(explained_terms, fee=99)
    bad = issue(payload)
    delivery = hand(bad, party)
    post("/explanations", explain(bad, party, delivery_id=delivery["id"]))
    result = get(path)
    h.check("COV02-M04 matching event with different terms fails",
            result.get("compliant") is False and result.get("branch") is None
            and any("締結事実" in reason for reason in result.get("reasons", [])), repr(result))
    payload["business_root_key"] = tag()
    payload["content_snapshot"]["explained_terms"] = explained_terms
    good = issue(payload)
    delivery = hand(good, party)
    post("/explanations", explain(good, party, delivery_id=delivery["id"],
                                  ended_at="2026-12-15T00:00:00Z"))
    result = get(path)
    h.check("COV02-M04 explanation at the conclusion fact is too late",
            result.get("compliant") is False and result.get("branch") is None
            and any("締結事実" in reason for reason in result.get("reasons", [])), repr(result))
    post("/explanations", explain(good, party, delivery_id=delivery["id"],
                                  ended_at=delivery["events"][0]["occurred_at"]))
    result = get(path)
    h.check("COV02-M04 completed explanation of event terms passes",
            result.get("branch") == "A" and result.get("instance_id") == good["id"], repr(result))

    obligation = f"/criteria/conclusion-duty?conclusion_event_id={change['id']}"
    root = f"CONCL:{change['id']}"
    fake = issue(draft("CONCLUSION_CHANGE", contract, party, business_root_key=root))
    hand(fake, party)
    result = get(obligation)
    h.check("COV02-M08 root key alone does not prove event identity",
            result.get("exists") is False and result.get("complete") is False
            and "紐づく" in (result.get("reason") or ""), repr(result))
    for wrong_type, wrong_contract, wrong_party in (
        ("CONCLUSION_INITIAL", contract, party),
        ("CONCLUSION_CHANGE", *contract_fixture()),
    ):
        wrong = issue(draft(wrong_type, wrong_contract, wrong_party,
                            source_event_id=str(change["id"])))
        hand(wrong, wrong_party)
        result = get(obligation)
        h.check("COV02-M08 unrelated type or contract cannot discharge duty",
                result.get("exists") is False and result.get("complete") is False
                and "紐づく" in (result.get("reason") or ""), repr(result))
    final = issue(draft("CONCLUSION_CHANGE", contract, party,
                        source_event_id=str(change["id"])))
    result = get(obligation)
    h.check("COV02-M08 issued without delivery remains due",
            result.get("issued") is True and result.get("delivered") is False
            and result.get("complete") is False
            and "交付" in (result.get("reason") or ""), repr(result))
    hand(final, party)
    result = get(obligation)
    h.check("COV02-M08 event-bound completed delivery discharges duty",
            result.get("complete") is True, repr(result))
    foreign, _ = contract_fixture()
    post("/conclusion-events", event(foreign, terms_version_id=tv), 422, "contract_id")
    post("/conclusion-events", event(contract, terms_version_id=tv), 422, "適用期間")


def none_and_idempotency():
    contract, _ = contract_fixture()
    ref = tag()
    payload = event(contract, event_kind="CHANGE", source_ref=ref, equivalence_evidence="signed:17")
    change = post("/conclusion-events", payload)
    replay = post("/conclusion-events", payload)
    h.check("COV02-M12 exact retry returns original id", replay.get("id") == change["id"])
    for delta, field in (({"source": "MIGRATION"}, "source"),
                         ({"source_ref": tag()}, "source_ref"),
                         ({"fact_precision": "DATE"}, "fact_precision"),
                         ({"equivalence_evidence": "signed:18"}, "equivalence_evidence")):
        post("/conclusion-events", dict(payload, **delta), 409, field)
    det = post("/change-determinations", dict(contract_id=contract, amendment_ref=ref,
               mode="NONE", changed_items=[], basis="No changed disclosure terms"))
    path = f"/criteria/expl-compliant?contract_id={contract}&conclusion_event_id="
    result = get(path + str(change["id"]))
    h.check("COV02-M07 recorded NONE awaiting executive confirmation",
            result.get("compliant") is False and result.get("branch") is None
            and any("確認済みの免除" in reason for reason in result.get("reasons", [])), repr(result))
    post(f"/change-determinations/{det['id']}/confirm", {}, 403, "権限")
    post(f"/change-determinations/{det['id']}/confirm", {}, 200, client=executive)
    result = get(path + str(change["id"]))
    h.check("COV02-M07 executive-confirmed unique target passes",
            result.get("branch") == "C", repr(result))
    for other_ref in (None, ref):
        other = post("/conclusion-events", dict(payload, source_ref=other_ref,
                    fact_at="2026-12-16T00:00:00Z" if other_ref else "2026-12-17T00:00:00Z"))
        result = get(path + str(other["id"]))
        h.check("COV02-M07 missing or ambiguous change target cannot match",
                result.get("compliant") is False and result.get("branch") is None
                and "変更参照が未指定または一意ではありません" in result.get("reasons", []), repr(result))


def histories_and_qualification():
    contract, party = contract_fixture()
    file_id, _ = h.make_stored_file(tag())
    payload = dict(management_contract_id=contract, recipient_party_id=party,
                   file_id=file_id, applicability_mode="FULL")
    path = "/instances/accept-historical"
    post(path, dict(payload, item_checks={str(i): True for i in range(11)}),
         422, "rental_housing")
    checks = dict.fromkeys(STATUTORY_ITEMS, True)
    post(path, dict(payload, item_checks=dict(checks, rental_housing=1)), 422, "rental_housing")
    accepted = post(path, dict(payload, item_checks=checks))
    post(f"/instances/{accepted['id']}/accept-historical-confirm", {}, 200, client=executive)
    history = "/historical-explanations"
    for state in ("HISTORY_COMPLETED_WITH_EVIDENCE", "NOT_APPLICABLE_CONFIRMED"):
        fact = dict(contract_id=contract, history_status=state)
        post(history, fact, 422, "evidence_ref")
        post(history, dict(fact, evidence_ref="  "), 422, "evidence_ref")
        post(history, dict(fact, evidence_ref="stored_file:9223372036854775807"),
             422, "証拠ファイル")
        row = post(history, dict(fact, evidence_ref=f"stored_file:{file_id}"))
        h.check("COV02-M11 evidenced historical state retains reference",
                row.get("history_status") == state and
                row.get("basis", {}).get("evidence_ref") == f"stored_file:{file_id}", repr(row))
    for state in ("HISTORY_COMPLETED_UNVERIFIED", "HISTORY_UNKNOWN"):
        post(history, dict(contract_id=contract, history_status=state))
    h.sql("INSERT INTO applicability_determinations "
          "(tenant_id,contract_id,duty_kind,conclusion,basis,determined_by,determined_at,status) "
          f"VALUES (1,{contract},'EXPLANATION','HIST_WITH_EVIDENCE','{{}}',2,UTC_TIMESTAMP(),'ACTIVE')")
    legacy = get(f"/applicability?contract_id={contract}")[-1]
    h.check("COV02-M11 legacy evidence claim reads as unverified when the reference is absent",
            legacy.get("conclusion") == "HIST_UNVERIFIED"
            and json.loads(legacy.get("basis", "{}")).get("history_status") == "HISTORY_COMPLETED_UNVERIFIED",
            repr(legacy))
    exemption = dict(party_id=party, legal_basis="RULE30-6",
                     qualification_evidence={"reference": f"stored_file:{file_id}"})
    post("/exemptions", dict(exemption, entrustor_category=5), 422, "entrustor_category")
    post("/exemptions", dict(exemption, entrustor_category=1, qualification_evidence={}),
         422, "qualification_evidence")
    row = post("/exemptions", dict(exemption, entrustor_category=4))
    post(f"/exemptions/{row['id']}/confirm", {}, 200, client=executive)
    records = get(f"/exemptions?party_id={party}")
    h.check("COV02-M10 category and qualification basis survive confirmation",
            any(r["id"] == row["id"] and r.get("entrustor_category") == 4
                and r.get("qualification_evidence") == exemption["qualification_evidence"]
                and r.get("confirmed_by") for r in records), repr(records))


def full_terms(contract, party, version=7):
    # R4 fixture alignment (disclosed): a formal terms document
    # stating the six facts the book entries below record (M21
    # sources).  The legacy terms() helper keeps its marker snapshot
    # for the sections that exercise it.
    snapshot = json.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snapshot)}',"
          f"'2026-01-01',NULL)")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


def book_and_complaints():
    contract, party = contract_fixture()
    foreign, former_owner = contract_fixture()
    branch = h.clone_branch(tag())
    if not any(r["fiscal_year"] == 2026 for r in get("/fiscal-years")):
        post("/fiscal-years", dict(fiscal_year=2026, start_date="2026-04-01",
                                   end_date="2027-03-31"))
    orig = dict(entry_kind="ORIGINAL", management_contract_id=contract, owner_party_id=party,
                recorded_branch_id=branch, recorded_fiscal_year=2026,
                statutory_items={
                    "委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
                    "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
                    "報酬の額": 50000, "特約・参考事項": "NONE_CONFIRMED",
                }, source_event_ref=tag(),
                terms_version_id=full_terms(contract, party))
    path = "/book-entries"
    foreign_tv, _, _ = terms(foreign, former_owner)
    post(path, dict(orig, owner_party_id=former_owner), 422, "owner_party_id", client=finance)
    post(path, dict(orig, terms_version_id=foreign_tv, source_event_ref=tag()),
         422, "terms_version_id", client=finance)
    original = post(path, dict(orig, source_event_ref=tag()), client=finance)
    same_owner_tv, _, _ = terms(foreign, former_owner, 2)
    # R4 fixture alignment (disclosed): the version-2 document states
    # the six facts the positive leg records (M21 sources); its
    # identity / effective range are unchanged.
    _snap_full = json.dumps(
        {"owner_party_id": former_owner, "fee_amount": 50000,
         "business": "維持管理", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql(f"UPDATE contract_terms_versions SET terms_snapshot="
          f"'{h.sql_escape(_snap_full)}' WHERE id={same_owner_tv}")
    archived = dict(orig, management_contract_id=foreign, owner_party_id=former_owner,
                    terms_version_id=foreign_tv, original_fact_date="2026-05-31",
                    source_event_ref=tag())
    post(path, archived, 422, "契約締結事実", client=finance)
    post(path, dict(archived, terms_version_id=same_owner_tv, original_fact_date="2026-06-01",
                    source_event_ref=tag()), client=finance)
    historical_tv, _, _ = terms(contract, former_owner)
    # R4 fixture alignment (disclosed): same full-facts statement for
    # the historical document bound by the CONCL success leg.
    h.sql(f"UPDATE contract_terms_versions SET terms_snapshot="
          f"'{h.sql_escape(_snap_full)}' WHERE id={historical_tv}")
    historical = dict(orig, owner_party_id=former_owner, terms_version_id=historical_tv,
                      original_fact_date="2026-05-31", source_event_ref=tag())
    post(path, dict(historical, original_fact_date="2026-06-01", source_event_ref=tag()),
         422, "terms_version_id", client=finance)
    post(path, historical, 422, "契約締結事実", client=finance)
    concluded = post("/conclusion-events", event(contract, terms_version_id=historical_tv,
                                                fact_at="2026-05-31T00:00:00Z"))
    post(path, dict(historical, source_event_ref=f"CONCL:{concluded['id']}"), client=finance)
    correction = dict(orig, entry_kind="CORRECTION", source_event_ref=tag(),
                      corrects_entry_id=original["id"], correction_reason="Corrected fee",
                      correction_event_ref=tag())
    post(path, dict(correction, executive_confirmer_id=4), 422,
         "executive_confirmer_id", client=finance)
    original_headers = finance.opener.addheaders
    finance.opener.addheaders = original_headers + [("X-Executive-Confirmer-Id", "4")]
    try:
        post(path, correction, 422, "X-Executive-Confirmer-Id", client=finance)
    finally:
        finance.opener.addheaders = original_headers
    post(path, dict(correction, management_contract_id=foreign, owner_party_id=former_owner),
         422, "corrects_entry_id", client=finance)
    for item in (correction, dict(orig, entry_kind="SUPPLEMENT", supplement_kind="OMISSION",
                                  original_fact_date="2026-05-31", source_event_ref=tag(),
                                  correction_reason="Omitted record")):
        post(path + "/confirm", item, 403, "権限", client=finance)
        post(path, item, 422, "役員確認", client=finance)
        post(path + "/confirm", item, 200, client=executive)
        post(path, item, 422, "別の役員確認", client=executive)
        post(path, dict(item, statutory_items=dict(
            item["statutory_items"], 報酬の額=99999)), 422, "役員確認", client=finance)
        post(path, item, client=finance)

    status, complaint = manager.call("POST", "/api/rental/complaints", {
        "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
        "description": tag(), "assigned_user_id": 2, "received_at": "2026-06-01T00:00:00Z",
    })
    assert status == 201, (status, complaint)
    cid = complaint["id"]
    post(f"/complaints/{cid}/classify", dict(statutory_class="UNCLASSIFIED",
         classification_note="Linked", management_contract_id=contract,
         occurred_at="2026-06-01T00:00:00Z"), 200)
    report = (f"/complaints/report-set?contract_id={contract}"
              "&period_start=2026-06-01&period_end=2026-06-30")
    generic = dict(contract_id=contract, duty_kind="REPORT", conclusion="NOT_APPLICABLE",
                   basis=json.dumps({"complaint_id": cid, "basis": "caller assertion"}))
    post("/applicability", generic, 422, "exclude-from-report")
    forged_basis = h.sql_escape(json.dumps({
        "complaint_id": cid, "contract_id": contract, "scope": "UNCLASSIFIED_REPORT_GATE",
        "basis": "legacy caller assertion",
    }))
    h.sql("INSERT INTO applicability_determinations "
          "(tenant_id,contract_id,duty_kind,conclusion,basis,determined_by,determined_at,status) "
          f"VALUES (1,{contract},'REPORT','NOT_APPLICABLE','{forged_basis}',4,UTC_TIMESTAMP(),'ACTIVE')")
    result = get(report)
    h.check("COV04-M08 complaint still blocks with caller-declared basis",
            any(f"complaint_id={cid}" in r for r in result["gate_blockers"]), repr(result))
    exclude = f"/complaints/{cid}/exclude-from-report"
    post(exclude, dict(contract_id=foreign, basis="Reviewed: outside entrusted service"),
         422, "contract_id", client=executive)
    post(exclude, dict(contract_id=contract, basis="Reviewed: outside entrusted service"),
         403, "権限", client=finance)
    # Frozen spec 14.2 (R2 correction): the exclusion conclusion belongs to
    # manager (reason mandatory); the manager dependency includes executive.
    post(exclude, dict(contract_id=contract, basis="Reviewed: outside entrusted service"))
    result = get(report)
    h.check("COV04-M08 trusted scoped determination clears complaint gate",
            all(f"complaint_id={cid}" not in r for r in result["gate_blockers"]), repr(result))


if __name__ == "__main__":
    h.guard_environment()
    manager, executive, finance = h.demo(2), h.guest(), h.demo(3)
    confirmation_types()
    compliance_and_duty()
    none_and_idempotency()
    histories_and_qualification()
    book_and_complaints()
    h.finish()
