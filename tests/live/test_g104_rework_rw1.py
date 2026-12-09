"""G1-04 RW-1 rework counterexample suite (GPT R1 M-01..M-09)"""

import uuid

import g104harness as h


EXPLANATION = "EXPLANATION_INITIAL"
CONCLUSION = "CONCLUSION_INITIAL"
REPORT = "PERIODIC_REPORT"
DELIVERY_AT = "2026-11-20T01:00:00Z"
PERIOD_START = "2026-04-01"
ANNUAL_END = "2027-03-31"
# RW-3 fixture alignment: the validating report must cover the
# independently resolved required set (classified baseline items).
DONE_ITEMS = {"implementation_items": [
    {"item": "item1", "status": "DONE"},
    {"item": "item2", "status": "DONE"},
    {"item": "item3", "status": "DONE"},
]}


def _s4a_inject_done_refs():
    # S4A fixture alignment (Q5, propositions unchanged): DONE items in
    # the suite's valid reports carry a reference to a real ACTIVE
    # stored evidence file.
    ev_id, _ = h.make_stored_file("rw1-report-evidence")
    for _it in DONE_ITEMS["implementation_items"]:
        _it["evidence_ref"] = f"stored_file:{ev_id}"


def unique_key(tag):
    return f"rw1-{tag}-{uuid.uuid4().hex}"


def client_error(status):
    return 400 <= status < 500


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path):
    return manager.call("GET", f"{h.G104}{path}")


def setup_ok(name, result, expected_status):
    status, body = result
    ok = status == expected_status
    if not ok:
        h.check(f"{name} setup", False, f"expected {expected_status}, got {status}: {body}")
    return ok


def run_section(name, section):
    try:
        return section()
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError, OSError) as exc:
        h.check(f"{name} setup", False, repr(exc))
        return None


def clone_pair(tag, **overrides):
    party = h.clone_party(tag)
    contract = h.clone_contract(tag, owner_party_id=party, extra_overrides=overrides)
    return party, contract


def issue_explanation(contract, party):
    return h.create_and_issue_doc(manager, exec1, EXPLANATION, expl_ver_id, contract, party)


def check_blocked_issue(name, payload, *, allow_create_rejection=False):
    created = post("/instances", payload)
    create_status, instance = created
    if allow_create_rejection and client_error(create_status):
        h.check(name, True)
        return True
    if not setup_ok(f"{name} create", created, 201):
        return False
    path = f"/instances/{instance['id']}"
    confirmed = post(f"{path}/second-confirm", {}, client=exec1)
    if not setup_ok(f"{name} second-confirm", confirmed, 200):
        return False
    issue_status, issue_body = post(f"{path}/issue", {})
    status, stored = get(path)
    h.check(name, client_error(issue_status) and status == 200 and stored.get("status") == "DRAFT",
            f"create={create_status} issue={issue_status} {issue_body}; read={status} {stored}")
    return True


def recipient_contract_binding():
    party_a, contract_a = clone_pair("RW1-A")
    party_b = h.clone_party("RW1-B")
    payload = {
        "document_type": EXPLANATION,
        "template_version_id": expl_ver_id,
        "management_contract_id": contract_a,
        "recipient_party_id": party_b,
        "business_root_key": unique_key("unrelated"),
        "applicability_mode": "FULL",
        "content_snapshot": h.build_snapshot_for_baseline(manager, "STATUTORY_EXPLANATION"),
    }
    if not check_blocked_issue(
        "RW1-M01 unrelated recipient rejected", payload, allow_create_rejection=True,
    ):
        return

    issued = issue_explanation(contract_a, party_a)
    h.check("RW1-M01 owner can receive issued document", issued["status"] == "ISSUED", str(issued))

    contract_a2 = h.clone_contract(
        "RW1-A2", owner_party_id=party_a, extra_overrides={"principal_party_id": str(party_b)},
    )
    issued = issue_explanation(contract_a2, party_b)
    h.check("RW1-M01 principal can receive issued document",
            issued["status"] == "ISSUED", str(issued))


def baseline_fail_closed():
    name = "RW1-M02"
    h.ensure_doc_type(manager, CONCLUSION)
    legal_class = "STATUTORY_CONCLUSION"
    active = get(f"/baselines?legal_class={legal_class}&status=ACTIVE")
    if not setup_ok(f"{name} list baselines", active, 200):
        return
    for baseline in active[1]:
        superseded = post(f"/baselines/{baseline['id']}/supersede", {})
        if not setup_ok(f"{name} supersede baseline {baseline['id']}", superseded, 200):
            return

    template = post("/templates", {
        "document_type": CONCLUSION,
        "template_name": unique_key("conclusion"),
    })
    if not setup_ok(f"{name} create template", template, 201):
        return
    version = post(f"/templates/{template[1]['id']}/versions", {
        "body_definition": {"title": "x", "items": []},
        "legal_source_refs": {},
        "planned_from": "2026-01-01",
    })
    if not setup_ok(f"{name} create version", version, 201):
        return
    ver_id = version[1]["id"]
    approved = post(f"/template-versions/{ver_id}/approve", {}, client=exec1)
    if not setup_ok(f"{name} approve version", approved, 200):
        return
    activated = post(f"/template-versions/{ver_id}/activate", {"activation_date": "2026-01-01"})
    if not setup_ok(f"{name} activate version", activated, 200):
        return

    party, contract = clone_pair("RW1-C")
    payload = {
        "document_type": CONCLUSION,
        "template_version_id": ver_id,
        "management_contract_id": contract,
        "recipient_party_id": party,
        "business_root_key": unique_key("no-baseline"),
        "applicability_mode": "FULL",
        "content_snapshot": {"title": "x", "items": {}},
    }
    if not check_blocked_issue(f"{name} missing active baseline blocks issue", payload):
        return

    # Baseline versions are unique per legal class, including superseded rows.
    baseline = post("/baselines", {
        "legal_class": legal_class,
        "law_source_ref": "LAW-RW1-ABN",
        "items": [{"label": "no-item-key"}],
        "version": max(9001, h.next_baseline_version(legal_class)),
        "effective_from": "2026-01-01",
    })
    if not setup_ok(f"{name} create abnormal baseline", baseline, 201):
        return
    baseline = post(f"/baselines/{baseline[1]['id']}/confirm", {}, client=exec1)
    if baseline[1].get("status") != "ACTIVE":
        h.check(f"{name} activate abnormal baseline setup", False, str(baseline[1]))
        return
    check_blocked_issue(f"{name} baseline without item keys blocks issue", {
        **payload, "business_root_key": unique_key("abnormal-baseline"),
    })


def activate_email_consent(name, party, presented_at, obtained_at):
    created = post("/consents", {
        "party_id": party,
        "scope_type": "ALL_STATUTORY",
        "method_types": ["EMAIL_SEND"],
        "record_format": "PDF",
        "presentation_snapshot": {"version": "v1", "presented_at": presented_at, "channel": "WEB"},
        "acquisition_channel": "WEB",
        "confirmer_evidence": "本人確認済",
        "evidence_file_id": ev_file,
        "consent_obtained_at": obtained_at,
    })
    if not setup_ok(f"{name} create consent", created, 201):
        return False
    active = post(f"/consents/{created[1]['id']}/activate", {}, client=exec1)
    if not setup_ok(f"{name} activate consent", active, 200):
        return False
    if active[1].get("status") != "ACTIVE":
        h.check(f"{name} active consent setup", False, str(active[1]))
        return False
    return True


def execute(instance, method, destination, **extra):
    return post("/deliveries/execute", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("execute"),
        **extra,
    })


def append_event(delivery, event_type):
    # RW2-M02 fixture alignment: system-executed completion events must
    # carry the execution receipt (evidence file) to count as facts.
    payload = {"event_type": event_type, "occurred_at": DELIVERY_AT}
    if event_type in ("RECORD_COMPLETED", "DELIVERED_BASIS",
                      "VIEW_AVAILABLE", "RECEIPT_CONFIRMED"):
        payload["evidence_file_id"] = ev_file
    return post(f"/deliveries/{delivery['id']}/events", payload)


def manual(instance, method, destination, event_type, occurred_at, **extra):
    return post("/deliveries/register-manual", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("manual"),
        "occurred_at": occurred_at,
        "events": [{"event_type": event_type, "occurred_at": occurred_at}],
        **extra,
    })


def delivery_fixture():
    party, contract = clone_pair("RW1-D")
    instance = issue_explanation(contract, party)
    if not activate_email_consent(
        "RW1-M03", party, "2026-11-09T01:00:00Z", "2026-11-10T01:00:00Z",
    ):
        return None
    return party, instance


def system_delivery_fact(party, instance):
    email = {"party_id": party, "email": "d@example.test"}
    status, body = execute(instance, "EMAIL_SEND", email,
                           initial_event="RECORD_COMPLETED", occurred_at=DELIVERY_AT)
    h.check("RW1-M03 EMAIL_SEND rejects initial completion event",
            client_error(status), f"{status} {body}")
    path = f"/instances/{instance['id']}/delivery-status"
    status, body = get(path)
    h.check("RW1-M03 rejected email attempt leaves document undelivered",
            status == 200 and body.get("delivered") is False, f"{status} {body}")

    status, body = execute(instance, "HAND", {"party_id": party},
                           initial_event="DELIVERED_BASIS", occurred_at=DELIVERY_AT)
    h.check("RW1-M03 HAND rejects initial completion event", client_error(status), f"{status} {body}")

    # RW-3 fixture alignment: a FAILED executor outcome starts (and
    # stays) incomplete; completion is the executor's receipt-bound
    # event, which callers cannot append.
    failed_dest = dict(email, simulated_result="FAILED")
    status, delivery = execute(instance, "EMAIL_SEND", failed_dest)
    h.check("RW1-M03 email execution starts incomplete",
            status == 201 and delivery.get("completed") is False, f"{status} {delivery}")
    if status != 201:
        return
    status, body = execute(instance, "EMAIL_SEND", email)
    read_status, delivery_status = get(path)
    h.check("RW1-M03 appended completion event completes email delivery",
            status == 201 and body.get("completed") is True
            and read_status == 200 and delivery_status.get("delivered") is True,
            f"execute={status} {body}; delivery-status={read_status} {delivery_status}")


def delivery_method_binding(party, instance):
    email = {"party_id": party, "email": "d@example.test"}
    for method, method_type, destination in (
        ("EMAIL_SEND", "MEDIA", email),
        ("MEDIA", "EMAIL_SEND", {"party_id": party, "media": "USB"}),
    ):
        status, body = execute(instance, method, destination, method_type=method_type)
        h.check(f"RW1-M04 rejects {method} with method_type {method_type}",
                client_error(status), f"{status} {body}")

    status, body = execute(instance, "EMAIL_SEND", email, method_type="EMAIL_SEND")
    h.check("RW1-M04 matching method and grant allow EMAIL_SEND", status == 201, f"{status} {body}")


def manual_legality_proof():
    party, contract = clone_pair("RW1-E")
    instance = issue_explanation(contract, party)
    email = {"party_id": party, "email": "e@example.test"}
    occurred_at = "2026-10-01T00:00:00Z"
    status, body = manual(instance, "EMAIL_SEND", email, "RECORD_COMPLETED", occurred_at,
                          record_format="PDF", legality_assessment="LEGAL")
    h.check("RW1-M05 caller-claimed legality cannot complete email without consent",
            status == 201 and "legality_assessment" in body
            and body["legality_assessment"] != "LEGAL" and body.get("completed") is False,
            f"{status} {body}")

    status, body = manual(instance, "HAND", {"party_id": party}, "DELIVERED_BASIS",
                          "2026-10-02T00:00:00Z", legality_assessment="ILLEGAL_RECORDED")
    h.check("RW1-M05 acknowledges illegal manual delivery without completing it",
            status == 201 and body.get("legality_assessment") == "ILLEGAL_RECORDED"
            and body.get("completed") is False, f"{status} {body}")

    if not activate_email_consent(
        "RW1-M05", party, "2026-09-01T01:00:00Z", "2026-09-02T01:00:00Z",
    ):
        return
    # RW-3 fixture alignment: LEGAL for a manual electronic delivery is
    # derived from a bound verification PLUS the historical consent gate
    # at occurred_at (supplement item 4).
    status, body = post("/deliveries/register-manual", {
        "instance_id": instance["id"],
        "method": "EMAIL_SEND",
        "record_format": "PDF",
        "destination_snapshot": email,
        "execution_idempotency_key": unique_key("manual"),
        "occurred_at": occurred_at,
        "events": [{"event_type": "RECORD_COMPLETED",
                    "occurred_at": occurred_at,
                    "evidence_file_id": ev_file}],
    })
    if status == 201:
        ev_id = body["events"][0]["id"]
        post(f"/deliveries/{body['id']}/verifications", {
            "event_id": ev_id,
            "evidence_file_id": ev_file,
            "verification_result": "PASSED",
        })
        _, dstat = get(f"/instances/{instance['id']}/delivery-status")
        body = [a for a in dstat["attempts"] if a["id"] == body["id"]][0]
    h.check("RW1-M05 historical consent proves legal completed manual email",
            status == 201 and body.get("legality_assessment") == "LEGAL"
            and body.get("completed") is True, f"{status} {body}")


def delivery_destination_binding():
    party, contract = clone_pair("RW1-DEST")
    instance = issue_explanation(contract, party)
    unrelated = h.clone_party("RW1-OTHER")
    for label, destination in (
        ("empty destination", {}),
        ("address without party", {"address": "somewhere"}),
        ("unrelated destination party", {"party_id": unrelated}),
    ):
        status, body = execute(instance, "HAND", destination)
        h.check(f"RW1-M06 execute HAND rejects {label}", client_error(status), f"{status} {body}")

    status, body = manual(instance, "HAND", {}, "DELIVERED_BASIS", DELIVERY_AT)
    h.check("RW1-M06 manual HAND without destination cannot complete",
            client_error(status) or (status == 201 and body.get("completed") is False),
            f"{status} {body}")


def make_report(contract, party, period_start, period_end, extra, *, check_name):
    snapshot = h.build_snapshot_for_baseline(manager, "STATUTORY_REPORT", extra=extra)
    instance = h.create_and_issue_doc(
        manager, exec1, REPORT, rep_ver_id, contract, party,
        content_snapshot=snapshot,
        subject_refs={"period_start": period_start, "period_end": period_end},
    )
    executed = execute(instance, "HAND", {"party_id": party, "address": "手交"})
    if not setup_ok(f"{check_name} execute HAND", executed, 201):
        return None
    # RW-3 fixture alignment: the executor's receipt-bound event at
    # execute time completes the delivery.
    if executed[1].get("completed") is not True:
        h.check(f"{check_name} complete HAND delivery setup", False, str(executed[1]))
        return None
    explained = post("/explanations", {
        "instance_id": instance["id"],
        "delivery_id": executed[1]["id"],
        "party_id": party,
        "method": "IN_PERSON",
        # R4-H fixture correction: the explanation is placed at the
        # bound delivery's completion time (was fixed 2026-11-20,
        # before the execute-time completion -- the R4-05 temporal
        # relation, same correction as sub-batch D). Assertions
        # unchanged.
        "started_at": executed[1]["events"][0]["occurred_at"],
        "ended_at": executed[1]["events"][0]["occurred_at"],
        "outcome": "COMPLETED",
        "understanding_confirmed": True,
    })
    if not setup_ok(f"{check_name} explain report", explained, 201):
        return None
    return instance


def report_required_items(check_name, extra, expected):
    party, contract = clone_pair("RW1-F", start_date="'2026-04-01'")
    instance = make_report(contract, party, PERIOD_START, ANNUAL_END, extra, check_name=check_name)
    if instance is None:
        return
    status, body = get(f"/criteria/report-valid?instance_id={instance['id']}")
    h.check(check_name, status == 200 and body.get("valid") is expected, f"{status} {body}")


def report_annual_limit(check_name, tag, period_end, expected):
    party, contract = clone_pair(tag, start_date="'2026-04-01'")
    instance = make_report(contract, party, PERIOD_START, period_end, DONE_ITEMS, check_name=check_name)
    if instance is None:
        return
    status, body = get(
        f"/criteria/report-complete?contract_id={contract}"
        f"&period_start={PERIOD_START}&period_end={period_end}",
    )
    h.check(check_name, status == 200 and body.get("complete") is expected, f"{status} {body}")


def register_receipt(file_id, file_hash, subject_type, subject_id, **extra):
    namespace = unique_key("receipt")
    status, body = post("/receipts", {
        "subject_type": subject_type,
        "subject_id": subject_id,
        "file_id": file_id,
        "returned_file_hash": file_hash,
        "service_name": "CloudSign",
        "external_namespace": namespace,
        "external_reference": unique_key("ref"),
        "obtained_at": DELIVERY_AT,
        **extra,
    })
    return status, body, namespace


def receipt_count(namespace, status, *, identity_mismatch=False):
    reason_filter = " AND void_reason='IDENTITY_MISMATCH'" if identity_mismatch else ""
    return int(h.sql(
        "SELECT COUNT(*) FROM external_document_receipts "
        f"WHERE tenant_id=1 AND external_namespace='{h.sql_escape(namespace)}' "
        f"AND status='{status}'{reason_filter}",
    ))


def receipt_source_hash_binding():
    party, contract = clone_pair("RW1-I")
    instance = issue_explanation(contract, party)
    instance_id = instance["id"]
    stored = get(f"/instances/{instance_id}")
    if not setup_ok("RW1-M09 read instance hash", stored, 200):
        return
    content_hash = stored[1].get("content_hash")
    if not content_hash:
        h.check("RW1-M09 issued instance has content hash setup", False, str(stored[1]))
        return
    file_id, file_hash = h.make_stored_file("rw1-receipt")

    status, body, namespace = register_receipt(
        file_id, file_hash, "MANAGEMENT_CONTRACT", contract,
        instance_id=instance_id, source_document_hash="b" * 64,
    )
    active = receipt_count(namespace, "ACTIVE")
    void = receipt_count(namespace, "VOID", identity_mismatch=True)
    h.check("RW1-M09 contract receipt with wrong source hash records identity mismatch",
            status == 409 and active == 0 and void >= 1,
            f"{status} {body}; active={active} identity_mismatch={void}")

    status, body, _ = register_receipt(
        file_id, file_hash, "MANAGEMENT_CONTRACT", contract,
        instance_id=instance_id, source_document_hash=content_hash,
    )
    h.check("RW1-M09 contract receipt with matching hash is active",
            status == 201 and body.get("status") == "ACTIVE", f"{status} {body}")

    lease_row = h.sql("SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1")
    if lease_row:
        status, body, namespace = register_receipt(
            file_id, file_hash, "LEASE", int(lease_row), instance_id=instance_id,
        )
        active = receipt_count(namespace, "ACTIVE")
        h.check("RW1-M09 rejects lease receipt when instance has no lease link",
                status == 409 and active == 0, f"{status} {body}; active={active}")
    else:
        h.check("RW1-M09 lease fixture setup", False, "tenant 1 has no lease")

    status, body, namespace = register_receipt(
        file_id, file_hash, "DOCUMENT_INSTANCE", instance_id, source_document_hash="c" * 64,
    )
    active = receipt_count(namespace, "ACTIVE")
    h.check("RW1-M09 checks subject instance hash without explicit instance_id",
            client_error(status) and active == 0, f"{status} {body}; active={active}")

    status, body, _ = register_receipt(
        file_id, file_hash, "DOCUMENT_INSTANCE", instance_id, source_document_hash=content_hash,
    )
    h.check("RW1-M09 matching subject instance hash is active without explicit instance_id",
            status == 201 and body.get("status") == "ACTIVE", f"{status} {body}")


if __name__ == "__main__":
    h.guard_environment()
    _s4a_inject_done_refs()
    exec1 = h.guest()
    manager = h.demo(2)

    explanation_template = run_section(
        "RW1-M01 explanation template", lambda: h.ensure_active_template(manager, exec1, EXPLANATION),
    )
    report_template = run_section(
        "RW1-M07 report template", lambda: h.ensure_active_template(manager, exec1, REPORT),
    )
    evidence_file = run_section("RW1-M03 consent evidence", lambda: h.make_stored_file("rw1-consent"))
    if explanation_template is not None:
        _, _, expl_ver_id = explanation_template
        run_section("RW1-M01", recipient_contract_binding)
        if evidence_file is not None:
            ev_file, _ = evidence_file
            fixture = run_section("RW1-M03", delivery_fixture)
            if fixture is not None:
                run_section("RW1-M03", lambda: system_delivery_fact(*fixture))
                run_section("RW1-M04", lambda: delivery_method_binding(*fixture))
            run_section("RW1-M05", manual_legality_proof)
        run_section("RW1-M06", delivery_destination_binding)
        run_section("RW1-M09", receipt_source_hash_binding)

    if report_template is not None:
        _, _, rep_ver_id = report_template
        for report_check, extra, expected in (
            ("RW1-M07 missing implementation items invalidate report", None, False),
            ("RW1-M07 empty implementation items invalidate report", {"implementation_items": []}, False),
            ("RW1-M07 string implementation items invalidate report",
             {"implementation_items": "bogus-string"}, False),
            ("RW1-M07 completed implementation item validates report", DONE_ITEMS, True),
        ):
            run_section(report_check, lambda: report_required_items(report_check, extra, expected))
        for report_check, tag, end, expected in (
            ("RW1-M08 three-year window is incomplete", "RW1-G", "2029-03-31", False),
            ("RW1-M08 exact annual window is complete", "RW1-H", ANNUAL_END, True),
        ):
            run_section(report_check, lambda: report_annual_limit(report_check, tag, end, expected))

    run_section("RW1-M02", baseline_fail_closed)
    h.finish()
