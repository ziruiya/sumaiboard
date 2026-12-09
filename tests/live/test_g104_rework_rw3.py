"""G1-04 RW-3 rework counterexample suite (GPT model freeze T01..T18).

Covers RW3-M01 (contract-specific recipient role mapping), RW3-M02
(trusted execution receipts), RW3-M03 (manual delivery verification),
RW3-M04 (independent report required-item set).

The simulated executor is a standalone test plugin
(tests/live/g104_test_executor.py) for HAND and EMAIL_SEND only: the
application loads it and calls its register_executors only when the
dedicated env G104_TEST_EXECUTOR_PLUGIN points at that file (injection
point in backend/domain_g104.py, near _register_startup_executors).
Only the isolated g104test stack sets that env and mounts the plugin
file read-only; the production image does not contain the tests tree.
PAPER_MAIL and MEDIA have no executor even in the test stack, which is
what T01 uses.
"""

import json as _json
import uuid

import g104harness as h


EXPLANATION = "EXPLANATION_INITIAL"
CONCLUSION = "CONCLUSION_INITIAL"
FINANCIAL = "SETTLEMENT_STATEMENT"
REPORT = "PERIODIC_REPORT"
DELIVERY_AT = "2026-11-20T01:00:00Z"
PERIOD_START = "2026-04-01"
ANNUAL_END = "2027-03-31"


def unique_key(tag):
    return f"rw3-{tag}-{uuid.uuid4().hex}"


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


def issue(doc_type, ver_id, contract, party, **kw):
    return h.create_and_issue_doc(manager, exec1, doc_type, ver_id, contract, party, **kw)


def issue_blocked(name, doc_type, ver_id, contract, party):
    payload = {
        "document_type": doc_type,
        "template_version_id": ver_id,
        "management_contract_id": contract,
        "recipient_party_id": party,
        "business_root_key": unique_key("blocked"),
        "applicability_mode": "FULL",
        "content_snapshot": h.build_snapshot_for_baseline(
            manager, h.LEGAL_CLASS_BY_DOC_TYPE[doc_type]),
    }
    s_create, inst = post("/instances", payload)
    if client_error(s_create):
        h.check(name, True)
        return
    if not setup_ok(f"{name} create", (s_create, inst), 201):
        return
    post(f"/instances/{inst['id']}/second-confirm", {}, client=exec1)
    s_issue, b_issue = post(f"/instances/{inst['id']}/issue", {})
    s_read, stored = get(f"/instances/{inst['id']}")
    h.check(name, client_error(s_issue) and s_read == 200
            and stored.get("status") == "DRAFT",
            f"issue={s_issue} {b_issue}; stored={stored.get('status')}")


def execute(instance, method, destination, **extra):
    return post("/deliveries/execute", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("execute"),
        **extra,
    })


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


def delivery_status(instance):
    s, body = get(f"/instances/{instance['id']}/delivery-status")
    assert s == 200, (s, body)
    return body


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


# ---------------------------------------------------------------- M02 (T01-T06)
def executor_receipts():
    party, contract = clone_pair("RW3-EXEC")
    instance = issue(EXPLANATION, expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "住所"}

    # T01: PAPER_MAIL has no registered executor (even in the test stack)
    # -> execute is rejected and no delivery attempt is created.
    s, body = execute(instance, "PAPER_MAIL", dest)
    st = delivery_status(instance)
    h.check("T01 execute without registered executor is rejected",
            client_error(s) and st["attempts"] == [] and st["delivered"] is False,
            f"status={s} {body} attempts={st['attempts']}")

    # T06a: simulated HAND executor via the real issuance path completes.
    s, d_hand = execute(instance, "HAND", dest)
    h.check("T06 simulated executor (HAND) completes via issued receipt",
            s == 201 and d_hand.get("completed") is True, f"{s} {d_hand}")

    # T02: an ordinary file appended as a completion event cannot
    # substitute for an execution receipt.
    instance2 = issue(EXPLANATION, expl_ver_id, contract, party)
    if not activate_email_consent("T02", party, "2026-11-09T01:00:00Z",
                                  "2026-11-10T01:00:00Z"):
        return
    email_dest = {"party_id": party, "email": "t02@example.test",
                  "simulated_result": "FAILED"}
    s, d_fail = execute(instance2, "EMAIL_SEND", email_dest)
    if not setup_ok("T02 execute FAILED", (s, d_fail), 201):
        return
    s_app, b_app = post(f"/deliveries/{d_fail['id']}/events", {
        "event_type": "RECORD_COMPLETED", "occurred_at": DELIVERY_AT,
        "evidence_file_id": ev_file,
    })
    st2 = delivery_status(instance2)
    h.check("T02 ordinary file cannot impersonate an execution receipt",
            client_error(s_app) and st2["delivered"] is False,
            f"append={s_app} {b_app} delivered={st2['delivered']}")
    # T05a: the FAILED receipt itself derives no completion.
    h.check("T05 FAILED receipt derives no completion",
            d_fail.get("completed") is False and st2["delivered"] is False,
            f"{d_fail.get('completed')}")

    # T05b: UNKNOWN receipt derives no completion either.
    instance3 = issue(EXPLANATION, expl_ver_id, contract, party)
    s, d_unk = execute(instance3, "EMAIL_SEND", {
        "party_id": party, "email": "t05@example.test",
        "simulated_result": "UNKNOWN"})
    h.check("T05 UNKNOWN receipt derives no completion",
            s == 201 and d_unk.get("completed") is False
            and delivery_status(instance3)["delivered"] is False,
            f"{s} {d_unk}")

    # T06b: simulated EMAIL_SEND executor (SUCCESS) completes.
    instance4 = issue(EXPLANATION, expl_ver_id, contract, party)
    s, d_ok = execute(instance4, "EMAIL_SEND",
                      {"party_id": party, "email": "t06@example.test"})
    h.check("T06 simulated executor (EMAIL_SEND) completes via issued receipt",
            s == 201 and d_ok.get("completed") is True, f"{s} {d_ok}")

    # T03: a receipt id belonging to another attempt cannot be injected
    # through the public events API.
    receipt_id = h.sql(
        f"SELECT id FROM delivery_execution_receipts WHERE delivery_id={d_ok['id']} LIMIT 1")
    instance5 = issue(EXPLANATION, expl_ver_id, contract, party)
    s, d_other = execute(instance5, "EMAIL_SEND", {
        "party_id": party, "email": "t03@example.test",
        "simulated_result": "FAILED"})
    if not setup_ok("T03 execute other", (s, d_other), 201):
        return
    s_app, b_app = post(f"/deliveries/{d_other['id']}/events", {
        "event_type": "RECORD_COMPLETED", "occurred_at": DELIVERY_AT,
        "receipt_id": int(receipt_id),
    })
    h.check("T03 receipt of another attempt cannot be injected via public API",
            client_error(s_app)
            and delivery_status(instance5)["delivered"] is False,
            f"append={s_app} {b_app}")

    # T04: receipt binding is verified by the completion predicate itself:
    # tampering with the stored receipt (package / method / destination)
    # revokes completion. (Adversarial state via SQL; the predicate must
    # not trust the receipt row blindly.)
    for label, sql_stmt in (
        ("package_hash",
         "UPDATE delivery_execution_receipts SET package_hash=REPEAT('0',64) WHERE delivery_id={did}"),
        ("method",
         "UPDATE delivery_execution_receipts SET method='PAPER_MAIL' WHERE delivery_id={did}"),
        ("destination_party_id",
         "UPDATE delivery_execution_receipts SET destination_party_id=999999 WHERE delivery_id={did}"),
    ):
        inst_t = issue(EXPLANATION, expl_ver_id, contract, party)
        s, d_t = execute(inst_t, "HAND", dest)
        if not setup_ok(f"T04 execute {label}", (s, d_t), 201):
            return
        assert d_t.get("completed") is True, d_t
        h.sql(sql_stmt.format(did=d_t["id"]))
        st_t = delivery_status(inst_t)
        h.check(f"T04 receipt with wrong {label} does not complete",
                st_t["delivered"] is False, f"delivered={st_t['delivered']}")


# ---------------------------------------------------------------- M03 (T07-T09)
def verify(delivery_id, event_id, evidence_file_id, result="PASSED", **extra):
    return post(f"/deliveries/{delivery_id}/verifications", {
        "event_id": event_id,
        "evidence_file_id": evidence_file_id,
        "verification_result": result,
        **extra,
    })


def manual_verification():
    party, contract = clone_pair("RW3-MAN")
    instance = issue(EXPLANATION, expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "郵送先"}
    occ = "2026-10-03T00:00:00Z"

    # T07: an unrelated file on a non-delivery event establishes nothing.
    other_file, _ = h.make_stored_file("rw3-unrelated")
    s, d_unrel = manual(instance, "PAPER_MAIL", dest, [
        {"event_type": "DISPATCHED", "occurred_at": occ,
         "evidence_file_id": other_file},
        {"event_type": "DELIVERED_BASIS", "occurred_at": occ},
    ], occ)
    h.check("T07 unrelated evidence file does not establish LEGAL",
            s == 201 and d_unrel.get("legality_assessment") != "LEGAL"
            and d_unrel.get("completed") is False, f"{s} {d_unrel}")

    # T08: bound evidence + a passed verification by the authenticated
    # verifier establishes LEGAL and completes the manual delivery.
    ev2_file, _ = h.make_stored_file("rw3-manual-evidence")
    s, d_man = manual(instance, "PAPER_MAIL", dest, [
        {"event_type": "DELIVERED_BASIS", "occurred_at": occ,
         "evidence_file_id": ev2_file},
    ], occ)
    if not setup_ok("T08 register manual", (s, d_man), 201):
        return
    event_id = d_man["events"][0]["id"]
    s_spoof, _ = verify(d_man["id"], event_id, ev2_file, verified_by=999)
    h.check("T08 caller cannot spoof verified_by",
            client_error(s_spoof), f"status={s_spoof}")
    s_ver, b_ver = verify(d_man["id"], event_id, ev2_file)
    st = delivery_status(instance)
    att = [a for a in st["attempts"] if a["id"] == d_man["id"]][0]
    h.check("T08 verified manual paper delivery is LEGAL and completed",
            s_ver == 201 and att.get("legality_assessment") == "LEGAL"
            and att.get("completed") is True, f"verify={s_ver} {b_ver} att={att}")

    # T08b: verification bound to a mismatched evidence file is rejected.
    s_bad, b_bad = verify(d_man["id"], event_id, other_file)
    h.check("T08 verification with mismatched evidence is rejected",
            client_error(s_bad), f"{s_bad} {b_bad}")

    # T09: ILLEGAL_RECORDED is preserved even if a verification passes.
    instance9 = issue(EXPLANATION, expl_ver_id, contract, party)
    s, d_ill = manual(instance9, "PAPER_MAIL", dest, [
        {"event_type": "DELIVERED_BASIS", "occurred_at": occ,
         "evidence_file_id": ev2_file},
    ], occ, legality_assessment="ILLEGAL_RECORDED")
    if not setup_ok("T09 register illegal", (s, d_ill), 201):
        return
    verify(d_ill["id"], d_ill["events"][0]["id"], ev2_file)
    st9 = delivery_status(instance9)
    att9 = [a for a in st9["attempts"] if a["id"] == d_ill["id"]][0]
    h.check("T09 ILLEGAL_RECORDED is never upgraded by later verification",
            att9.get("legality_assessment") == "ILLEGAL_RECORDED"
            and att9.get("completed") is False and st9["delivered"] is False,
            f"att={att9}")

    # T08c: manual electronic delivery needs the historical consent gate
    # at occurred_at in addition to verification.
    party_e, contract_e = clone_pair("RW3-MANE")
    inst_e = issue(EXPLANATION, expl_ver_id, contract_e, party_e)
    occ_e = "2026-10-05T00:00:00Z"
    s, d_e = manual(inst_e, "EMAIL_SEND",
                    {"party_id": party_e, "email": "e@example.test"}, [
                        {"event_type": "RECORD_COMPLETED", "occurred_at": occ_e,
                         "evidence_file_id": ev2_file},
                    ], occ_e, record_format="PDF")
    if not setup_ok("T08c register manual email", (s, d_e), 201):
        return
    verify(d_e["id"], d_e["events"][0]["id"], ev2_file)
    st_e = delivery_status(inst_e)
    att_e = [a for a in st_e["attempts"] if a["id"] == d_e["id"]][0]
    h.check("T08 manual electronic delivery without historical consent stays UNVERIFIED",
            att_e.get("legality_assessment") == "UNVERIFIED"
            and att_e.get("completed") is False, f"att={att_e}")
    # With a grant covering occurred_at, the same shape becomes LEGAL.
    if not activate_email_consent("T08c", party_e, "2026-09-01T01:00:00Z",
                                  "2026-09-02T01:00:00Z"):
        return
    inst_e2 = issue(EXPLANATION, expl_ver_id, contract_e, party_e)
    s, d_e2 = manual(inst_e2, "EMAIL_SEND",
                     {"party_id": party_e, "email": "e@example.test"}, [
                         {"event_type": "RECORD_COMPLETED", "occurred_at": occ_e,
                          "evidence_file_id": ev2_file},
                     ], occ_e, record_format="PDF")
    if not setup_ok("T08c register manual email 2", (s, d_e2), 201):
        return
    verify(d_e2["id"], d_e2["events"][0]["id"], ev2_file)
    st_e2 = delivery_status(inst_e2)
    att_e2 = [a for a in st_e2["attempts"] if a["id"] == d_e2["id"]][0]
    h.check("T08 manual electronic delivery with historical consent + verification is LEGAL",
            att_e2.get("legality_assessment") == "LEGAL"
            and att_e2.get("completed") is True, f"att={att_e2}")


# ---------------------------------------------------------------- M01 (T15-T18)
def recipient_role_mapping():
    # Contract A: owner=principal=payee=A. Contract B shares owner A but
    # has principal B and payee C: neither may receive A's documents.
    party_a, contract_a = clone_pair("RW3-MA")
    party_b = h.clone_party("RW3-MB")
    party_c = h.clone_party("RW3-MC")
    h.clone_contract("RW3-MB", owner_party_id=party_a, extra_overrides={
        "principal_party_id": str(party_b), "payee_party_id": str(party_c)})

    issue_blocked("T15 cross-contract principal cannot receive target contract documents",
                  EXPLANATION, expl_ver_id, contract_a, party_b)
    issue_blocked("T15 cross-contract payee cannot receive target contract documents",
                  EXPLANATION, expl_ver_id, contract_a, party_c)

    # T16: an owner of a unit merely linked to the contract has no
    # independent recipient eligibility.
    party_u = h.clone_party("RW3-MU")
    unit_id = int(h.sql("SELECT id FROM units WHERE tenant_id=1 ORDER BY id LIMIT 1"))
    new_unit = h.clone_row("units", unit_id, {
        "owner_party_id": str(party_u),
        "unit_number": f"'RW3U{uuid.uuid4().hex[:6]}'",
    }, f"owner_party_id={party_u}")
    h.sql(f"""INSERT INTO management_contract_units
              (tenant_id, management_contract_id, unit_id, valid_from,
               created_by, updated_by)
              VALUES (1, {contract_a}, {new_unit}, '2026-01-01', 4, 4)""")
    issue_blocked("T16 linked unit owner without contract role cannot receive documents",
                  EXPLANATION, expl_ver_id, contract_a, party_u)

    # T17: this contract's own payee may not receive explanation
    # (non-financial) documents, but may receive financial statements.
    party_o = h.clone_party("RW3-MO")
    party_p = h.clone_party("RW3-MP")
    contract_f = h.clone_contract("RW3-MF", owner_party_id=party_o,
                                  extra_overrides={
                                      "principal_party_id": str(party_o),
                                      "payee_party_id": str(party_p)})
    issue_blocked("T17 payee-only party cannot receive explanation documents",
                  EXPLANATION, expl_ver_id, contract_f, party_p)
    fin = issue(FINANCIAL, fin_ver_id, contract_f, party_p)
    h.check("T17 payee may receive financial statements",
            fin["status"] == "ISSUED", str(fin))

    # T18: the target contract's own legitimate recipients still issue.
    ok1 = issue(EXPLANATION, expl_ver_id, contract_a, party_a)
    h.check("T18 target contract owner (entrustor) can be issued to",
            ok1["status"] == "ISSUED", str(ok1))
    party_pr = h.clone_party("RW3-MPR")
    contract_pr = h.clone_contract("RW3-MPR", owner_party_id=party_a,
                                   extra_overrides={
                                       "principal_party_id": str(party_pr),
                                       "payee_party_id": str(party_a)})
    ok2 = issue(CONCLUSION, concl_ver_id, contract_pr, party_pr)
    h.check("T18 target contract principal can be issued conclusion documents",
            ok2["status"] == "ISSUED", str(ok2))


# ---------------------------------------------------------------- M04 (T10-T14)
REPORT_BASE_ITEMS = [
    {"item_key": "management.inspection", "label": "巡回点検",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "management.cleaning", "label": "清掃確認",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "report.period", "label": "対象期間",
     "item_kind": "DOCUMENT_ITEM"},
]
# S4A fixture alignment (Q5 / COV03-M13, propositions unchanged):
# implemented items carry a fact reference to a real ACTIVE stored
# evidence file; the NOT_IMPLEMENTED item carries its explanation.
_RW3_EV_FILE_ID, _ = h.make_stored_file("rw3-report-evidence")
RW3_EV_REF = f"stored_file:{_RW3_EV_FILE_ID}"
IMPL_FULL = [
    {"item": "management.inspection", "status": "IMPLEMENTED",
     "evidence_ref": RW3_EV_REF},
    {"item": "management.cleaning", "status": "NOT_IMPLEMENTED",
     "note": "対象設備なしのため未実施"},
]


def setup_report_baseline():
    ver_num = h.next_baseline_version("STATUTORY_REPORT")
    s, base = post("/baselines", {
        "legal_class": "STATUTORY_REPORT",
        "law_source_ref": f"RW3-REPORT-v{ver_num}"[:32],
        "items": REPORT_BASE_ITEMS,
        "version": ver_num,
        "effective_from": "2026-01-01",
    })
    assert s == 201, (s, base)
    s2, _ = post(f"/baselines/{base['id']}/confirm", {}, client=exec1)
    assert s2 == 200, s2
    return base["id"]


def make_report(contract, party, impl_items, *, money=False, complaint=False):
    if money:
        # No seed settlement exists in the fresh g104 stack to clone;
        # insert the money fact directly (same shape as g103 fixtures).
        code = f"RW3-STL-{uuid.uuid4().hex[:8]}"
        h.sql(
            "INSERT INTO owner_settlements"
            " (tenant_id, settlement_code, management_contract_id,"
            " settlement_month, settlement_kind, cutoff_date,"
            " opening_available_balance, collected_income, management_fee,"
            " approved_expenses, adjustment_amount, payable_amount,"
            " closing_available_balance, outstanding_expense_balance,"
            " calculation_snapshot, status)"
            # S4A fixture alignment (M23-F1 / GPT Q6, proposition
            # unchanged -- a real money fact derives the money item):
            # the fact must now be a DETERMINED (FINALIZED) settlement.
            f" VALUES (1, '{code}', {contract}, '2026-06-01', 'REGULAR',"
            " '2026-06-30', 0, 0, 0, 0, 0, 0, 0, 0, '{}', 'FINALIZED')"
        )
    if complaint:
        s_c, cmp_row = manager.call("POST", "/api/rental/complaints", {
            "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
            "description": "RW3 派生苦情", "assigned_user_id": 2,
            "received_at": "2026-06-15T01:00:00Z",
        })
        assert s_c == 201, (s_c, cmp_row)
        s_cl, b_cl = post(f"/complaints/{cmp_row['id']}/classify", {
            "statutory_class": "STATUTORY_TENANT",
            "classification_note": "RW3 対象苦情",
            "management_contract_id": contract,
            "occurred_at": "2026-06-15T00:00:00Z",
        })
        assert s_cl == 200, (s_cl, b_cl)
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", extra={"implementation_items": impl_items})
    instance = h.create_and_issue_doc(
        manager, exec1, REPORT, rep_ver_id, contract, party,
        content_snapshot=snapshot,
        subject_refs={"period_start": PERIOD_START, "period_end": ANNUAL_END},
    )
    s, d = execute(instance, "HAND", {"party_id": party, "address": "手交"})
    assert s == 201 and d.get("completed") is True, (s, d)
    s_e, b_e = post("/explanations", {
        "instance_id": instance["id"], "delivery_id": d["id"],
        "party_id": party, "method": "IN_PERSON",
        # R4-05 fixture correction (disclosed): explanation at the
        # bound delivery's completion time (was 2026-11-20, before
        # that completion -- post-hoc splice shape).
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED", "understanding_confirmed": True,
    })
    assert s_e == 201, (s_e, b_e)
    return instance


def report_valid(instance):
    s, body = get(f"/criteria/report-valid?instance_id={instance['id']}")
    assert s == 200, (s, body)
    return body


def report_required_set():
    party, contract = clone_pair("RW3-R10", start_date="'2026-04-01'")
    inst = make_report(contract, party, [{"item": "任意項目", "status": "DONE"}])
    body = report_valid(inst)
    h.check("T10 report submitting only an arbitrary item is invalid",
            body["valid"] is False, str(body))

    party, contract = clone_pair("RW3-R11", start_date="'2026-04-01'")
    inst = make_report(contract, party, [
        {"item": "management.inspection", "status": "IMPLEMENTED"}])
    body = report_valid(inst)
    h.check("T11 report missing a baseline implementation item is invalid",
            body["valid"] is False
            and any("management.cleaning" in r for r in body["reasons"]),
            str(body))

    party, contract = clone_pair("RW3-R12", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL), money=True)
    body = report_valid(inst)
    h.check("T12 report missing fact-derived money item is invalid",
            body["valid"] is False
            and any("management.money" in r for r in body["reasons"]),
            str(body))

    party, contract = clone_pair("RW3-R12B", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL), complaint=True)
    body = report_valid(inst)
    h.check("T12 report missing fact-derived complaints item is invalid",
            body["valid"] is False
            and any("management.complaints" in r for r in body["reasons"]),
            str(body))

    # T14: baseline items + both derived items, legal statuses incl.
    # DONE alias and NOT_IMPLEMENTED.
    party, contract = clone_pair("RW3-R14", start_date="'2026-04-01'")
    inst = make_report(contract, party, [
        {"item": "management.inspection", "status": "DONE",
         "evidence_ref": RW3_EV_REF},
        {"item": "management.cleaning", "status": "NOT_IMPLEMENTED",
         "note": "対象設備なしのため未実施"},
        {"item": "management.money", "status": "IMPLEMENTED",
         "evidence_ref": RW3_EV_REF},
        {"item": "management.complaints", "status": "IMPLEMENTED",
         "evidence_ref": RW3_EV_REF},
    ], money=True, complaint=True)
    body = report_valid(inst)
    h.check("T14 complete report with derived items is valid",
            body["valid"] is True, str(body))

    # T13: no ACTIVE baseline -> live resolution fails closed.
    # (Clone an issued report, strip the persisted required set, then
    # supersede every ACTIVE report baseline.)
    party, contract = clone_pair("RW3-R13", start_date="'2026-04-01'")
    inst = make_report(contract, party, list(IMPL_FULL))
    body = report_valid(inst)
    assert body["valid"] is True, body
    clone_id = h.clone_row("document_instances", inst["id"], {
        "business_root_key": f"'RW3-R13-CLONE-{uuid.uuid4().hex[:8]}'",
        "doc_number": f"'DOC-2099-{uuid.uuid4().hex[:6]}'",
        "supersedes_instance_id": "NULL",
    }, f"management_contract_id={contract}")
    snap = h.sql(f"SELECT content_snapshot FROM document_instances WHERE id={clone_id}")
    snap_obj = _json.loads(snap)
    snap_obj.pop("rw3_required_set", None)
    h.sql("UPDATE document_instances SET content_snapshot='"
          + h.sql_escape(_json.dumps(snap_obj)) + f"' WHERE id={clone_id}")
    rows = h.sql("SELECT id FROM statutory_baselines WHERE tenant_id=1 AND legal_class='STATUTORY_REPORT' AND status='ACTIVE'")
    for bid in rows.split():
        post(f"/baselines/{int(bid)}/supersede", {})
    s, body13 = get(f"/criteria/report-valid?instance_id={clone_id}")
    h.check("T13 report without an ACTIVE baseline is invalid (fail-closed)",
            s == 200 and body13["valid"] is False, str(body13))


def clean_malformed_baselines():
    # Fixture hygiene: RW-1 M02 deliberately leaves an ACTIVE abnormal
    # STATUTORY_CONCLUSION baseline (items without item_key) as its
    # fail-closed proof. Supersede malformed ACTIVE baselines so this
    # suite's legitimate issues are not blocked by that leftover state.
    for legal_class in ("STATUTORY_EXPLANATION", "STATUTORY_CONCLUSION",
                        "STATUTORY_REPORT", "FINANCIAL_STATEMENT"):
        s, rows = get(f"/baselines?legal_class={legal_class}&status=ACTIVE")
        assert s == 200, (s, rows)
        for row in rows:
            items = row.get("items") or []
            if not items or any(not isinstance(it, dict) or not it.get("item_key")
                                for it in items):
                post(f"/baselines/{row['id']}/supersede", {})


if __name__ == "__main__":
    h.guard_environment()
    exec1 = h.guest()
    manager = h.demo(2)
    clean_malformed_baselines()

    expl_t = run_section("RW3 explanation template",
                         lambda: h.ensure_active_template(manager, exec1, EXPLANATION))
    concl_t = run_section("RW3 conclusion template",
                          lambda: h.ensure_active_template(manager, exec1, CONCLUSION))
    fin_t = run_section("RW3 financial template",
                        lambda: h.ensure_active_template(manager, exec1, FINANCIAL))
    rep_t = run_section("RW3 report template",
                        lambda: h.ensure_active_template(manager, exec1, REPORT))
    ev = run_section("RW3 evidence file", lambda: h.make_stored_file("rw3-evidence"))
    if ev is not None:
        ev_file, _ = ev
    if expl_t is not None:
        _, _, expl_ver_id = expl_t
        run_section("RW3-M02", executor_receipts)
        run_section("RW3-M03", manual_verification)
    if expl_t is not None and concl_t is not None and fin_t is not None:
        _, _, concl_ver_id = concl_t
        _, _, fin_ver_id = fin_t
        run_section("RW3-M01", recipient_role_mapping)
    if rep_t is not None:
        _, _, rep_ver_id = rep_t
        if run_section("RW3 report baseline", setup_report_baseline) is not None:
            run_section("RW3-M04", report_required_set)

    h.finish()
