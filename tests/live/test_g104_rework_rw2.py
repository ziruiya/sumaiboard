"""G1-04 RW-2 rework counterexample suite (GPT R2 RW2-M01..M06).

Backend checks for RW2-M01..M05 live here; RW2-M06 is a frontend
alignment item verified by source inspection (registered in the
acceptance record), not by this live suite.
"""

import uuid

import g104harness as h


EXPLANATION = "EXPLANATION_INITIAL"
REPORT = "PERIODIC_REPORT"
DELIVERY_AT = "2026-11-20T01:00:00Z"
PERIOD_START = "2026-04-01"
ANNUAL_END = "2027-03-31"


def unique_key(tag):
    return f"rw2-{tag}-{uuid.uuid4().hex}"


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


def expl_payload(contract, party, **extra):
    payload = {
        "document_type": EXPLANATION,
        "template_version_id": expl_ver_id,
        "management_contract_id": contract,
        "recipient_party_id": party,
        "business_root_key": unique_key("expl"),
        "applicability_mode": "FULL",
        "content_snapshot": h.build_snapshot_for_baseline(manager, "STATUTORY_EXPLANATION"),
    }
    payload.update(extra)
    return payload


# ---------------------------------------------------------------- M01
def recipient_relation_proof():
    party_a, contract_a = clone_pair("RW2-A")
    party_b = h.clone_party("RW2-B")

    # Self-declared agent in the document's own subject_refs must NOT
    # establish issue eligibility (RW2-M01).
    if not check_blocked_issue(
        "RW2-M01 subject_refs self-declared agent rejected",
        expl_payload(contract_a, party_b, subject_refs={"agent_party_id": party_b}),
        allow_create_rejection=True,
    ):
        return
    if not check_blocked_issue(
        "RW2-M01 subject_refs self-declared additional recipient rejected",
        expl_payload(contract_a, party_b,
                     subject_refs={"additional_recipient_party_ids": [party_b]}),
        allow_create_rejection=True,
    ):
        return

    # Established relation: party_b is registered as principal of another
    # management contract whose owner is party_a (pre-existing contract
    # registration in the system, independent of this document).
    # RW-3 SUPERSESSION (GPT R3 ruling, T15): cross-contract inheritance
    # of recipient eligibility is prohibited; this former positive
    # example is now judged negative.
    h.clone_contract("RW2-REL", owner_party_id=party_a,
                     extra_overrides={"principal_party_id": str(party_b)})
    if not check_blocked_issue(
        "RW2-M01 cross-contract relation no longer establishes eligibility (RW3-M01)",
        expl_payload(contract_a, party_b),
        allow_create_rejection=True,
    ):
        return

    issued = issue_explanation(contract_a, party_a)
    h.check("RW2-M01 contract owner path still issues",
            issued["status"] == "ISSUED", str(issued))


# ---------------------------------------------------------------- M02/M03 helpers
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
    return active[1].get("status") == "ACTIVE"


def execute(instance, method, destination, **extra):
    return post("/deliveries/execute", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("execute"),
        **extra,
    })


def append_event(delivery, event_type, *, evidence=False):
    payload = {"event_type": event_type, "occurred_at": DELIVERY_AT}
    if evidence:
        payload["evidence_file_id"] = ev_file
    return post(f"/deliveries/{delivery['id']}/events", payload)


def delivery_completed_flag(instance):
    status, body = get(f"/instances/{instance['id']}/delivery-status")
    return status == 200 and body.get("delivered") is True


def delivery_not_completed_strict(instance):
    """COV09-M14: 'not completed' is proven ONLY by HTTP 200 with an
    explicit delivered is False.  A 403/500 or a missing field is a
    failed check, never a pass."""
    status, body = get(f"/instances/{instance['id']}/delivery-status")
    return status == 200 and body.get("delivered") is False


def delivery_event_provenance():
    party, contract = clone_pair("RW2-D")
    instance = issue_explanation(contract, party)
    if not activate_email_consent("RW2-M02", party, "2026-11-09T01:00:00Z",
                                  "2026-11-10T01:00:00Z"):
        return
    email = {"party_id": party, "email": "d@example.test"}

    # RW-3 fixture alignment: system completion is the executor's
    # receipt-bound event. A FAILED outcome cannot be completed by a
    # caller-appended event (with or without a file); a SUCCESS outcome
    # completes at execute time.
    status, delivery = execute(instance, "EMAIL_SEND",
                               dict(email, simulated_result="FAILED"))
    if not setup_ok("RW2-M02 execute email", (status, delivery), 201):
        return
    status, body = append_event(delivery, "RECORD_COMPLETED")
    h.check("RW2-M02 caller-appended RECORD_COMPLETED without execution receipt does not complete",
            delivery_not_completed_strict(instance),
            f"append={status} {body}")

    status, body = execute(instance, "EMAIL_SEND", email)
    h.check("RW2-M02 RECORD_COMPLETED with execution receipt evidence completes",
            status == 201 and body.get("completed") is True
            and delivery_completed_flag(instance),
            f"execute={status} {body}")

    # Fresh instance: HAND system execution follows the same provenance rule.
    instance2 = issue_explanation(contract, party)
    status, delivery2 = execute(instance2, "HAND",
                                {"party_id": party, "simulated_result": "FAILED"})
    if not setup_ok("RW2-M02 execute hand", (status, delivery2), 201):
        return
    append_event(delivery2, "DELIVERED_BASIS")
    h.check("RW2-M02 caller-appended DELIVERED_BASIS without receipt does not complete HAND",
            delivery_not_completed_strict(instance2), "")
    status, body = execute(instance2, "HAND", {"party_id": party})
    h.check("RW2-M02 DELIVERED_BASIS with receipt evidence completes HAND",
            status == 201 and body.get("completed") is True
            and delivery_completed_flag(instance2),
            f"execute={status} {body}")


def manual(instance, method, destination, events, occurred_at, **extra):
    return post("/deliveries/register-manual", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("manual"),
        "occurred_at": occurred_at,
        "events": events,
        **extra,
    })


def manual_legality_preservation():
    party, contract = clone_pair("RW2-E")
    instance = issue_explanation(contract, party)
    email = {"party_id": party, "email": "e@example.test"}
    occurred_at = "2026-10-01T00:00:00Z"
    if not activate_email_consent("RW2-M03", party, "2026-09-01T01:00:00Z",
                                  "2026-09-02T01:00:00Z"):
        return
    # Grant coverage exists, but an explicitly recorded illegal delivery
    # must stay ILLEGAL_RECORDED (RW2-M03-1).
    status, body = manual(
        instance, "EMAIL_SEND", email,
        [{"event_type": "RECORD_COMPLETED", "occurred_at": occurred_at}],
        occurred_at, legality_assessment="ILLEGAL_RECORDED",
    )
    h.check("RW2-M03 ILLEGAL_RECORDED is not upgraded to LEGAL by grant coverage",
            status == 201 and body.get("legality_assessment") == "ILLEGAL_RECORDED"
            and body.get("completed") is False, f"{status} {body}")

    # Paper manual delivery with verified delivery evidence can reach
    # LEGAL without any electronic grant (RW2-M03-2 positive path).
    # RW-3 fixture alignment: LEGAL is derived from a bound verification
    # record (RW3-M03), so the registration is verified first and the
    # attempt is then read back.
    party2, contract2 = clone_pair("RW2-PAPER")
    instance2 = issue_explanation(contract2, party2)
    status, body = manual(
        instance2, "PAPER_MAIL", {"party_id": party2, "address": "郵送先"},
        [{"event_type": "DELIVERED_BASIS", "occurred_at": "2026-10-03T00:00:00Z",
          "evidence_file_id": ev_file}],
        "2026-10-03T00:00:00Z",
    )
    if status == 201:
        post(f"/deliveries/{body['id']}/verifications", {
            "event_id": body["events"][0]["id"],
            "evidence_file_id": ev_file,
            "verification_result": "PASSED",
        })
        _, dstat = get(f"/instances/{instance2['id']}/delivery-status")
        body = [a for a in dstat["attempts"] if a["id"] == body["id"]][0]
    h.check("RW2-M03 paper manual delivery with evidence reaches LEGAL and completes",
            status == 201 and body.get("legality_assessment") == "LEGAL"
            and body.get("completed") is True, f"{status} {body}")

    # Same paper path without evidence must not become LEGAL.
    status, body = manual(
        instance2, "PAPER_MAIL", {"party_id": party2, "address": "郵送先"},
        [{"event_type": "DELIVERED_BASIS", "occurred_at": "2026-10-04T00:00:00Z"}],
        "2026-10-04T00:00:00Z",
    )
    h.check("RW2-M03 paper manual delivery without evidence is not LEGAL",
            status == 201 and body.get("legality_assessment") != "LEGAL"
            and body.get("completed") is False, f"{status} {body}")


# ---------------------------------------------------------------- M04
def make_report(contract, party, extra, *, check_name):
    snapshot = h.build_snapshot_for_baseline(manager, "STATUTORY_REPORT", extra=extra)
    instance = h.create_and_issue_doc(
        manager, exec1, REPORT, rep_ver_id, contract, party,
        content_snapshot=snapshot,
        subject_refs={"period_start": PERIOD_START, "period_end": ANNUAL_END},
    )
    executed = execute(instance, "HAND", {"party_id": party, "address": "手交"})
    if not setup_ok(f"{check_name} execute HAND", executed, 201):
        return None
    # RW-3 fixture alignment: executor completion at execute time.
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


def report_validity(extra):
    party, contract = clone_pair("RW2-F", start_date="'2026-04-01'")
    instance = make_report(contract, party, extra, check_name="RW2-M04")
    if instance is None:
        return None
    status, body = get(f"/criteria/report-valid?instance_id={instance['id']}")
    if status != 200:
        h.check("RW2-M04 report-valid read setup", False, f"{status} {body}")
        return None
    return body.get("valid")


def required_item_set_validation():
    valid = report_validity({"implementation_items": [{"status": "ARBITRARY"}]})
    h.check("RW2-M04 status-only arbitrary item does not validate report",
            valid is False, f"valid={valid}")
    valid = report_validity({"implementation_items": [{"item": "定期巡回", "status": "ARBITRARY"}]})
    h.check("RW2-M04 forged status does not validate report",
            valid is False, f"valid={valid}")
    valid = report_validity({"implementation_items": [{"status": "IMPLEMENTED"}]})
    h.check("RW2-M04 item without identity does not validate report",
            valid is False, f"valid={valid}")
    valid = report_validity({"implementation_items": [
        {"item": "定期巡回", "status": "IMPLEMENTED"},
        {"item": "定期巡回", "status": "IMPLEMENTED"},
    ]})
    h.check("RW2-M04 duplicated item cannot impersonate coverage",
            valid is False, f"valid={valid}")
    # S4A fixture alignment (Q5 / COV03-M13, proposition unchanged):
    # implemented items carry a fact reference to a real ACTIVE stored
    # evidence file; the NOT_IMPLEMENTED item carries its explanation.
    ev_id, _ = h.make_stored_file("rw2-report-evidence")
    ev_ref = f"stored_file:{ev_id}"
    valid = report_validity({"implementation_items": [
        {"item": "item1", "status": "IMPLEMENTED", "evidence_ref": ev_ref},
        {"item": "item2", "status": "NOT_IMPLEMENTED",
         "note": "対象設備なしのため未実施"},
        {"item": "item3", "status": "DONE", "evidence_ref": ev_ref},
    ]})
    h.check("RW2-M04 identified items with allowed statuses validate report",
            valid is True, f"valid={valid}")


# ---------------------------------------------------------------- M05
def register_receipt(file_id, file_hash, subject_type, subject_id, namespace, reference, **extra):
    return post("/receipts", {
        "subject_type": subject_type,
        "subject_id": subject_id,
        "file_id": file_id,
        "returned_file_hash": file_hash,
        "service_name": "CloudSign",
        "external_namespace": namespace,
        "external_reference": reference,
        "obtained_at": DELIVERY_AT,
        **extra,
    })


def receipt_idempotency_binding():
    party, contract = clone_pair("RW2-I")
    instance = issue_explanation(contract, party)
    stored = get(f"/instances/{instance['id']}")
    if not setup_ok("RW2-M05 read instance", stored, 200):
        return
    content_hash = stored[1].get("content_hash")
    file_id, file_hash = h.make_stored_file("rw2-receipt")
    namespace = unique_key("ns")
    reference = unique_key("ref")

    status, body = register_receipt(
        file_id, file_hash, "MANAGEMENT_CONTRACT", contract, namespace, reference,
        instance_id=instance["id"], source_document_hash=content_hash,
    )
    if not setup_ok("RW2-M05 initial receipt", (status, body), 201):
        return
    first_id = body.get("id")

    # Identical retry stays idempotent.
    status, body = register_receipt(
        file_id, file_hash, "MANAGEMENT_CONTRACT", contract, namespace, reference,
        instance_id=instance["id"], source_document_hash=content_hash,
    )
    h.check("RW2-M05 identical retry returns existing receipt",
            status in (200, 201) and body.get("id") == first_id
            and body.get("status") == "ACTIVE", f"{status} {body}")

    # Same namespace/reference/hash but a different subject must NOT be
    # served the existing ACTIVE receipt (RW2-M05).
    _, other_contract = clone_pair("RW2-J")
    status, body = register_receipt(
        file_id, file_hash, "MANAGEMENT_CONTRACT", other_contract, namespace, reference,
        instance_id=instance["id"], source_document_hash=content_hash,
    )
    h.check("RW2-M05 conflicting subject on idempotent key is rejected",
            status == 409 and body.get("id") != first_id, f"{status} {body}")

    # Same key but a wrong source hash must NOT be served the existing
    # ACTIVE receipt either.
    status, body = register_receipt(
        file_id, file_hash, "MANAGEMENT_CONTRACT", contract, namespace, reference,
        instance_id=instance["id"], source_document_hash="d" * 64,
    )
    h.check("RW2-M05 conflicting source hash on idempotent key is rejected",
            status == 409 and body.get("id") != first_id, f"{status} {body}")


if __name__ == "__main__":
    h.guard_environment()
    exec1 = h.guest()
    manager = h.demo(2)

    explanation_template = run_section(
        "RW2-M01 explanation template", lambda: h.ensure_active_template(manager, exec1, EXPLANATION),
    )
    report_template = run_section(
        "RW2-M04 report template", lambda: h.ensure_active_template(manager, exec1, REPORT),
    )
    evidence_file = run_section("RW2-M02 evidence file", lambda: h.make_stored_file("rw2-evidence"))
    if explanation_template is not None:
        _, _, expl_ver_id = explanation_template
        run_section("RW2-M01", recipient_relation_proof)
        if evidence_file is not None:
            ev_file, _ = evidence_file
            run_section("RW2-M02", delivery_event_provenance)
            run_section("RW2-M03", manual_legality_preservation)
            run_section("RW2-M05", receipt_idempotency_binding)
    if report_template is not None:
        _, _, rep_ver_id = report_template
        if evidence_file is not None:
            ev_file, _ = evidence_file
            run_section("RW2-M04", required_item_set_validation)

    h.finish()
