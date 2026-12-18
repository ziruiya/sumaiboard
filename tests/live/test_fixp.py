"""FIX-P live suite: F-X4-01 (WS-P1, B6 stage endpoints return a
controlled error for non-B6 document types), F-X4-03 (WS-P2, UNKNOWN
result registration generates execution_block + operation_case in the
same transaction and releases/progresses them on final qualification;
includes the P-4 form-(a) UNVERIFIABLE fixture branch), F-X4-04
(WS-P3, NOT_EXECUTED keeps the obligation OPEN), FIXO-F1 (P-6: g106
b8_portal_download explicit package_hash guard).

The suite asserts the FIXED (contract) behaviour. Run against the
unfixed baseline b66eb2e1 the defect checks FAIL (red proof); run
against the FIX-P candidate they must PASS (green). Invariant /
control checks are named with a -C suffix and must PASS on both.

Parts (env FIXP_PART):
  main -- WS-P1 + FIXO-F1, on the main (g104) stack via g104harness.
  g103 -- WS-P2 + WS-P3 + c-branch, on the g103 stack via b4harness.
Exit code = failure count (harness finish()).
"""
import os
import sys

sys.path.insert(0, ".")
PART = os.environ.get("FIXP_PART", "main")

if PART == "main":
    import hashlib
    import http.cookiejar
    import uuid

    import g104harness as h

    G105 = "/api/rental/g105"
    G106 = "/api/rental/g106"

    _orig_call_once = h.Client._call_once


    def _safe_call_once(self, method, path, payload=None):
        try:
            return _orig_call_once(self, method, path, payload)
        except Exception as exc:  # noqa: BLE001 - red-run counting
            return 0, {"error": str(exc)}


    h.Client._call_once = _safe_call_once

    h.guard_environment()
    manager = h.demo(2)
    exec_c = h.guest()
    hq = h.demo(3)

    SEED_LEASE = int(h.sql(
        "SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
    SEED_UNIT = int(h.sql(
        f"SELECT unit_id FROM leases WHERE id={SEED_LEASE}"))
    SEED_CONTRACT = int(h.sql(
        "SELECT management_contract_id FROM management_contract_units "
        f"WHERE tenant_id=1 AND unit_id={SEED_UNIT} "
        "ORDER BY valid_from DESC LIMIT 1"))


    def rk(tag):
        return f"FIXP-{tag}-{uuid.uuid4().hex[:10]}"


    def primary_party(lease_id):
        return int(h.sql(
            "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
            f"AND lease_id={lease_id} ORDER BY id LIMIT 1"))


    def _int(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return -1


    def sql1(statement):
        try:
            return h.sql(statement)
        except Exception:  # noqa: BLE001
            return ""


    # ------------------------------------------------------------ WS-P1
    # Fixture: g104-type (EXPLANATION) document_instances rows in DRAFT
    # and ISSUED, cloned from a seeded row and re-typed. These are NOT
    # B6 types, so every B6 stage endpoint must answer the controlled
    # invalid() error (422, P-2 form a1), never an unhandled 500.
    # The fresh main stack seeds no document_instances, so the rows
    # are inserted directly (fixture construction, the same pattern
    # as test_g106_b8's A8 instance insert).
    _rcpt = primary_party(SEED_LEASE)
    expl_ids = {}
    for st in ("DRAFT", "ISSUED"):
        key = rk(f"expl-{st}")
        h.sql(f"""INSERT INTO document_instances (tenant_id,
                 document_type, legal_class, legal_applicability,
                 intake_kind, template_version_id,
                 management_contract_id, recipient_party_id,
                 subject_refs, business_root_key, content_snapshot,
                 content_hash, status, created_by, updated_by)
                 VALUES (1, 'EXPLANATION', 'STATUTORY',
                         'APPLICABLE', 'NORMAL', 1, {SEED_CONTRACT},
                         {_rcpt}, '{{}}', '{key}', '{{}}',
                         'fixp-expl-hash', '{st}', 2, 2)""")
        expl_ids[st] = _int(h.sql(
            "SELECT id FROM document_instances "
            f"WHERE business_root_key='{key}'"))
    h.check("P1-FIX g104-type EXPLANATION fixtures exist (DRAFT+ISSUED)",
            all(v > 0 for v in expl_ids.values()), f"{expl_ids}")

    for st, doc_id in expl_ids.items():
        before = _int(h.sql(
            "SELECT COUNT(*) FROM document_deliveries "
            f"WHERE tenant_id=1 AND instance_id={doc_id}"))
        for stage in ("confirm", "issue", "provide"):
            payload = {"method": "PAPER"} if stage == "provide" else {}
            s, b = manager.call(
                "POST", f"{G105}/documents/{doc_id}/{stage}", payload)
            h.check(f"P1-{st}-{stage} non-B6 type gets controlled 422 "
                    f"(not 500)", s == 422, f"{s} {str(b)[:200]}")
        after = _int(h.sql(
            "SELECT COUNT(*) FROM document_deliveries "
            f"WHERE tenant_id=1 AND instance_id={doc_id}"))
        h.check(f"P1-{st} no delivery row created by refused provide",
                after == before, f"{before}->{after}")

    # Controls (invariants, must hold on baseline and candidate):
    # B6 RENEWAL_NOTICE: draft -> confirm (exec) -> issue -> provide.
    recipient = primary_party(SEED_LEASE)
    s, b = manager.call("POST", f"{G105}/documents", {
        "document_type": "RENEWAL_NOTICE",
        "business_root_key": f"RENEWAL:{SEED_CONTRACT}:"
                             f"{uuid.uuid4().hex[:8]}",
        "management_contract_id": SEED_CONTRACT,
        "recipient_party_id": recipient})
    h.check("P1-C1 B6 RENEWAL_NOTICE draft created", s == 201,
            f"{s} {str(b)[:200]}")
    b6_doc = b.get("id", 0)
    s, b = manager.call(
        "POST", f"{G105}/documents/{b6_doc}/provide",
        {"method": "PAPER"})
    h.check("P1-C2 DRAFT B6 provide is 409 (status gate unchanged)",
            s == 409, f"{s} {str(b)[:200]}")
    exec_c.call("POST", f"{G105}/documents/{b6_doc}/confirm", {})
    s, b = manager.call("POST", f"{G105}/documents/{b6_doc}/issue", {})
    h.check("P1-C3 B6 RENEWAL_NOTICE issue succeeds", s == 200,
            f"{s} {str(b)[:200]}")
    pkg = h.sql(
        "SELECT IFNULL(package_hash,'~') FROM document_instances "
        f"WHERE tenant_id=1 AND id={b6_doc}")
    h.check("P1-C4 issued B6 document carries a package (FIX-O form)",
            pkg != "~" and pkg != "", f"{pkg}")
    s, b = manager.call(
        "POST", f"{G105}/documents/{b6_doc}/provide",
        {"method": "PAPER"})
    h.check("P1-C5 B6 issued+packaged provide succeeds (200)",
            s == 200 and b.get("provision_started") is True,
            f"{s} {str(b)[:200]}")
    # Legacy shape: ISSUED B6 document without a package -> 409.
    s, b = manager.call("POST", f"{G105}/documents", {
        "document_type": "RENEWAL_NOTICE",
        "business_root_key": f"RENEWAL:{SEED_CONTRACT}:"
                             f"{uuid.uuid4().hex[:8]}",
        "management_contract_id": SEED_CONTRACT,
        "recipient_party_id": recipient})
    b6_doc2 = b.get("id", 0)
    exec_c.call("POST", f"{G105}/documents/{b6_doc2}/confirm", {})
    manager.call("POST", f"{G105}/documents/{b6_doc2}/issue", {})
    h.sql("UPDATE document_instances SET package_hash=NULL "
          f"WHERE tenant_id=1 AND id={b6_doc2}")
    before = _int(h.sql(
        "SELECT COUNT(*) FROM document_deliveries "
        f"WHERE tenant_id=1 AND instance_id={b6_doc2}"))
    s, b = manager.call(
        "POST", f"{G105}/documents/{b6_doc2}/provide",
        {"method": "PAPER"})
    after = _int(h.sql(
        "SELECT COUNT(*) FROM document_deliveries "
        f"WHERE tenant_id=1 AND instance_id={b6_doc2}"))
    h.check("P1-C6 package-less ISSUED B6 provide stays 409 "
            "fail-closed (FIX-O form preserved)",
            s == 409 and after == before, f"{s} {str(b)[:200]}")

    # ------------------------------------------------------------ FIXO-F1
    # Fixture mirrors test_g106_b8 A8: fictional landlord party +
    # contract + evidence file + owner user + portal enablement +
    # invitation bind; then an ISSUED instance whose package_hash is
    # NULL but which IS identified via file_id (the F1 gap).
    TAG = uuid.uuid4().hex[:8]
    P_CODE = f"FP1-{TAG}"
    sql1(f"""INSERT INTO parties (tenant_id, party_code, party_type,
             display_name, status, created_by, updated_by)
             VALUES (1, '{P_CODE}', 'INDIVIDUAL',
                     'FIXP Fictional Owner', 'ACTIVE', 4, 4)""")
    FP = _int(sql1(f"SELECT id FROM parties WHERE party_code='{P_CODE}'"))
    C_CODE = f"FPC1-{TAG}"
    sql1(f"""INSERT INTO management_contracts (tenant_id, contract_code,
             owner_party_id, principal_party_id, payee_party_id,
             acquisition_channel, accepted_date, start_date,
             assigned_user_id, fee_plan_id, fee_plan_version,
             fee_plan_snapshot, charge_rule_snapshot,
             settlement_cutoff_day, remittance_day, deposit_custodian,
             status, created_by, updated_by)
             VALUES (1, '{C_CODE}', {FP}, {FP}, {FP}, 'DIRECT',
                     '2026-01-01', '2026-01-01', 2, 1, 1, '{{}}',
                     '{{}}', 25, 10, 'COMPANY', 'ACTIVE', 4, 4)""")
    FC = _int(sql1(
        f"SELECT id FROM management_contracts WHERE "
        f"contract_code='{C_CODE}'"))
    EVID, _ = h.make_stored_file(f"fixp-evid-{TAG}")
    FILEID, _ = h.make_stored_file(f"fixp-doc-{TAG}")
    sql1(f"""INSERT INTO document_instances (tenant_id, document_type,
             legal_class, legal_applicability, intake_kind,
             template_version_id, management_contract_id,
             recipient_party_id, subject_refs, business_root_key,
             content_snapshot, content_hash, package_hash, file_id,
             status, created_by, updated_by)
             VALUES (1, 'MANAGEMENT_REPORT', 'STATUTORY', 'APPLICABLE',
                     'NORMAL', 1, {FC}, {FP}, '{{}}',
                     'FIXP-ROOT-{TAG}', '{{}}', 'fixphash-{TAG}',
                     NULL, {FILEID}, 'ISSUED', 4, 4)""")
    INST = _int(sql1("SELECT id FROM document_instances "
                     f"WHERE business_root_key='FIXP-ROOT-{TAG}'"))
    sql1(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
             entity_id, link_role, visibility_class, linked_by,
             created_by, updated_by)
             VALUES (1, {FILEID}, 'MANAGEMENT_CONTRACT', {FC},
                     'REPORT', 'OWNER_VISIBLE', 4, 4, 4)""")
    LINK = _int(sql1(f"SELECT id FROM file_links WHERE file_id={FILEID} "
                     "AND entity_type='MANAGEMENT_CONTRACT'"))
    h.check("F1-FIX portal fixture exists (party/contract/instance/"
            "link)", FP > 0 and FC > 0 and INST > 0 and LINK > 0,
            f"P={FP} C={FC} I={INST} L={LINK}")

    # owner user client (a8_user_client pattern from test_g106_b8)
    def user_client(code):
        existing = sql1(
            f"SELECT id FROM users WHERE employee_code='{code}' "
            "LIMIT 1")
        if not existing:
            sql1(f"""INSERT INTO users (name, role, store_id,
                   employee_code, display_name, password_hash,
                   account_status, must_change_password)
                   SELECT name, role, store_id, '{code}', display_name,
                          password_hash, 'ACTIVE', 0 FROM users
                   WHERE id=4""")
        uid = _int(sql1(
            f"SELECT id FROM users WHERE employee_code='{code}' "
            "LIMIT 1"))
        client = h.Client()

        def _issue():
            token = "fixp-" + uuid.uuid4().hex + uuid.uuid4().hex
            digest = hashlib.sha256(token.encode()).hexdigest()
            sql1(f"""INSERT INTO auth_sessions (id, user_id, token_hash,
                   created_at, last_seen_at, expires_at, auth_stage,
                   auth_epoch, policy_epoch)
                   VALUES (UUID(), {uid}, '{digest}',
                           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR),
                           'FULL', 1, 2)""")
            client.jar.clear()
            cookie = http.cookiejar.Cookie(
                version=0, name="mallboard_session", value=token,
                port=None, port_specified=False, domain="127.0.0.1",
                domain_specified=False, domain_initial_dot=False,
                path="/", path_specified=True, secure=False,
                expires=None, discard=True, comment=None,
                comment_url=None, rest={})
            client.jar.set_cookie(cookie)

        _issue()
        client._reauth = _issue
        return client, uid

    OWNER, OWNER_UID = user_client(f"FP-OWN-{TAG}")

    def checklist():
        return [
            {"key": "auth_config", "evidence_file_id": EVID,
             "verified_by": 4, "verified_at": "2026-11-30T10:00:00"},
            {"key": "visibility_classification",
             "evidence_file_id": EVID, "verified_by": 4,
             "verified_at": "2026-11-30T10:05:00"},
            {"key": "delivery_path", "evidence_file_id": EVID,
             "verified_by": 4, "verified_at": "2026-11-30T10:10:00"},
        ]

    s, b = exec_c.call("POST", f"{G106}/portal/enablement/decide", {
        "decision": "ENABLED", "checklist": checklist()})
    h.check("F1-C1 portal enablement ENABLED (fixture premise)",
            s in (200, 201) and b.get("decision") == "ENABLED",
            f"{s} {str(b)[:200]}")
    s, b = manager.call("POST", f"{G106}/portal/invitations", {
        "party_id": FP, "contract_id": FC})
    cred = b.get("credential") or ""
    h.check("F1-C2 portal invitation issued", s == 201 and bool(cred),
            f"{s} {str(b)[:200]}")
    s, b = OWNER.call("POST", f"{G106}/portal/invitations/bind", {
        "credential": cred})
    h.check("F1-C3 owner bound to portal scope",
            s == 201 and b.get("binding_status") == "ACTIVE",
            f"{s} {str(b)[:200]}")

    before = _int(sql1(
        "SELECT COUNT(*) FROM document_deliveries "
        f"WHERE tenant_id=1 AND instance_id={INST}"))
    s, b = OWNER.call("GET", f"{G106}/portal/files/{LINK}/download")
    after = _int(sql1(
        "SELECT COUNT(*) FROM document_deliveries "
        f"WHERE tenant_id=1 AND instance_id={INST}"))
    h.check("F1-1 package_hash NULL instance download is a controlled "
            "fail-closed refusal (not 500/DB error)",
            s in (400, 403, 409, 422) and after == before,
            f"{s} {str(b)[:240]} deliveries {before}->{after}")

    print(f"SUMMARY FIXP-PART main PASS={h.PASS_COUNT} "
          f"FAIL={len(h.FAILURES)}")
    h.finish()

elif PART == "g103":
    import sys as _sys

    _sys.path.insert(0, ".")
    from b4harness import *  # noqa: F401,F403
    from b4harness import sql, check, finish, finance, exec1

    G106 = "/api/rental/g106"

    sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
    activate_cutover()
    account_id = make_account("FIXP")
    profile_id = make_profile()
    _existing_dest = sql(
        "SELECT id FROM remittance_destinations "
        f"WHERE payee_party_id={PAYEE_PARTY} "
        "AND status='ACTIVE' ORDER BY id LIMIT 1")
    dest_id = int(_existing_dest) if _existing_dest else \
        make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
    sql(f"""UPDATE remittance_destinations
            SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
            WHERE id={dest_id} AND bank_name_kana IS NULL""")

    def make_obligation(tag, amount, pay_date):
        _c, stl, _b = build_finalized_settlement(
            tag, amount, pay_date=pay_date, account_id=account_id,
            profile_id=profile_id)
        ob = obligation_of(stl)
        assert ob is not None, tag
        status, batch = finance.call(
            "POST", f"{G103}/remittance-batches/draft", {
                "fund_account_id": account_id,
                "transfer_date": "2026-11-25",
                "obligation_ids": [ob["id"]]})
        assert status == 201, (status, batch)
        return stl, ob["id"], batch["lines"][0]["id"]

    def blocks_active(ob_id):
        return int(sql(
            "SELECT COUNT(*) FROM execution_blocks WHERE tenant_id=1 "
            f"AND obligation_id={ob_id} AND status='ACTIVE' "
            "AND reason='REMITTANCE_UNKNOWN_UNVERIFIED'"))

    def blocks_released(ob_id):
        return int(sql(
            "SELECT COUNT(*) FROM execution_blocks WHERE tenant_id=1 "
            f"AND obligation_id={ob_id} AND status='RELEASED' "
            "AND reason='REMITTANCE_UNKNOWN_UNVERIFIED'"))

    def block_actor_ok(ob_id):
        row = sql(
            "SELECT CONCAT(IFNULL(set_by,'NULL'),':',created_actor_type) "
            "FROM execution_blocks WHERE tenant_id=1 "
            f"AND obligation_id={ob_id} "
            "AND reason='REMITTANCE_UNKNOWN_UNVERIFIED' "
            "ORDER BY id LIMIT 1")
        return row == "NULL:SYSTEM"

    def cases_linked(ob_id, att_id):
        """Cases bound to this obligation, in any of the linkage forms
        the stage-2 implementation may choose (recorded in the review
        package): ref_object_id = obligation or attempt id."""
        return sql(
            "SELECT CONCAT(id,':',status,':',go_live_impact) "
            "FROM operation_cases WHERE tenant_id=1 "
            f"AND ref_object_id IN ({ob_id},{att_id}) "
            "ORDER BY id")

    def blocking_items(client):
        s, b = client.call(
            "GET", f"{G106}/first-month-gate/blocking-items")
        assert s == 200, (s, b)
        return b

    # ------------------------------------------------------------ WS-P2
    # Entrance 1: finance import (JSON lines form of import_results).
    base_counts = blocking_items(finance)
    stlA, obA, attA = make_obligation("PXA", 90000, "2026/11/20")
    import_result([{"attempt_id": attA, "result": "UNKNOWN",
                    "actual_amount": 90000, "debit_confirmed": True}])
    ob = obligation_of(stlA)
    check("P2-1a UNKNOWN obligation state is UNKNOWN (premise)",
          ob["status"] == "UNKNOWN", str(ob)[:200])
    check("P2-1b UNKNOWN registration generates exactly one ACTIVE "
          "REMITTANCE_UNKNOWN_UNVERIFIED execution_block (SYSTEM)",
          blocks_active(obA) == 1 and block_actor_ok(obA),
          f"active={blocks_active(obA)}")
    case_rows = cases_linked(obA, attA)
    check("P2-1c UNKNOWN registration opens an operation_case bound "
          "to the obligation with go_live_impact=BLOCKING",
          bool(case_rows) and ":BLOCKING" in case_rows
          and (":OPEN" in case_rows or ":IN_PROGRESS" in case_rows),
          f"{case_rows}")
    now_counts = blocking_items(finance)
    check("P2-1d gate surfaces count the new block and case "
          "(d_blocking_count: guard +1, cases +1)",
          now_counts["guard_unresolved"]
          == base_counts["guard_unresolved"] + 1
          and (now_counts["operation_cases_blocking"] or 0)
          == (base_counts["operation_cases_blocking"] or 0) + 1,
          f"{base_counts} -> {now_counts}")
    s, b = finance.call(
        "POST", f"{G103}/remittance-obligations/{obA}/resend",
        {"amount": 1, "transfer_date": "2026-11-27"})
    # FIX-P stage-2 finding (recorded in the review package for the
    # chief reviewer): with the WS-P2 ACTIVE block now generated, the
    # pre-existing RESUBMIT execution gate (409 while any block is
    # ACTIVE, PATCH-03-02 / M2 precedent) fires BEFORE the UNKNOWN
    # status check that answered 422 on the baseline (where no block
    # existed). The resend refusal itself is unchanged in substance;
    # only the refusing layer -- and therefore the status code --
    # differs (409 gate form, consumer side untouched per P-3(a)).
    check("P2-C1 UNKNOWN resend refused (409 execution gate while "
          "the WS-P2 block is ACTIVE; refusal unchanged in substance)",
          s == 409, f"{s}")
    # Idempotency: a second UNKNOWN-bearing import for a new attempt of
    # the same obligation is impossible (resend refused), so the
    # no-duplicate property is shown on entrance 2 below via the
    # settle path counts; here assert the single block stays single
    # after the exceptions read.
    check("P2-1e block remains exactly one after reads",
          blocks_active(obA) == 1, f"{blocks_active(obA)}")

    # Final qualification: UNKNOWN -> SUCCEEDED by executive import.
    s, b = exec1.call("POST", f"{G103}/remittance-results/import", {
        "evidence_type": "BANK_RESULT_FILE",
        "lines": [{"attempt_id": attA, "result": "SUCCEEDED",
                   "actual_amount": 90000, "debit_confirmed": True,
                   "bank_reference": "FIXP-FINAL-A"}]})
    assert s == 201, (s, b)
    ob = obligation_of(stlA)
    case_rows_after = cases_linked(obA, attA)
    check("P2-2a final qualification settles obligation CONFIRMED",
          ob["status"] == "CONFIRMED", str(ob)[:200])
    check("P2-2b on qualification the block is RELEASED in the same "
          "flow (no ACTIVE remains)",
          blocks_active(obA) == 0 and blocks_released(obA) == 1,
          f"active={blocks_active(obA)} "
          f"released={blocks_released(obA)}")
    check("P2-2c on qualification the case progresses to "
          "RESOLVED/CLOSED (no open BLOCKING case remains)",
          bool(case_rows_after)
          and (":RESOLVED" in case_rows_after
               or ":CLOSED" in case_rows_after)
          and ":OPEN" not in case_rows_after,
          f"{case_rows_after}")
    after_counts = blocking_items(finance)
    check("P2-2d gate counts return to the pre-UNKNOWN baseline",
          after_counts["guard_unresolved"]
          == base_counts["guard_unresolved"]
          and (after_counts["operation_cases_blocking"] or 0)
          == (base_counts["operation_cases_blocking"] or 0),
          f"{after_counts} vs {base_counts}")

    # Entrance 2: executive single-line import also generates the pair.
    stlB, obB, attB = make_obligation("PXB", 50000, "2026/11/21")
    s, b = exec1.call("POST", f"{G103}/remittance-results/import", {
        "evidence_type": "BANK_RESULT_FILE",
        "lines": [{"attempt_id": attB, "result": "UNKNOWN",
                   "actual_amount": 50000, "debit_confirmed": True}]})
    check("P2-3a executive entrance import itself is accepted "
          "(registration is never blocked)", s == 201, f"{s} {b}")
    check("P2-3b executive entrance UNKNOWN also generates block+case",
          blocks_active(obB) == 1 and bool(cases_linked(obB, attB)),
          f"active={blocks_active(obB)} "
          f"cases={cases_linked(obB, attB)}")

    # ------------------------------------------------- WS-P2 c-branch
    # P-4 form (a): fixture-built UNVERIFIABLE obligation (direct
    # fixture UPDATE on the isolated stack only; no product path is
    # added). The obligation of PXB is UNKNOWN; mark its debit
    # evidence UNVERIFIABLE, then a NEW settlement for the same
    # contract must freeze at generate/submit (consumer-side guards).
    sql(f"UPDATE remittance_obligations SET "
        f"debit_evidence_status='UNVERIFIABLE' WHERE id={obB}")
    _contractB = int(sql(
        "SELECT management_contract_id FROM owner_settlements "
        f"WHERE id={stlB}"))
    charge_c = clone_charge(_contractB, 30000, "2026-12-01", "PXC")
    pay_id, _txn = make_payment(
        account_id, profile_id, "TXN-FIXP-PXC", "2026/12/22", 30000,
        TENANT_NAME)
    attribute(pay_id, _contractB)
    allocate(pay_id, charge_c, 30000)
    s, gen = finance.call("POST", f"{G103}/settlements/generate", {
        "management_contract_id": _contractB,
        "period_month": "2026-12-01"})
    check("P2C-FIX second settlement generated for c-branch fixture",
          s == 201, f"{s} {str(gen)[:200]}")
    stlC = gen.get("id", 0)
    s, b = finance.call(
        "POST", f"{G103}/settlements/{stlC}/submit", {})
    check("P2C-1 UNVERIFIABLE obligation freezes formal submit "
          "(blocked, not a silent pass)",
          s in (409, 422), f"{s} {str(b)[:240]}")

    # ------------------------------------------------------------ WS-P3
    stlD, obD, attD = make_obligation("PXD", 100000, "2026/11/17")
    import_result([{"attempt_id": attD, "result": "NOT_EXECUTED",
                    "actual_amount": 0, "debit_confirmed": False}])
    ob = obligation_of(stlD)
    dims = ob["dimensions"]
    check("P3-1 NOT_EXECUTED keeps the obligation OPEN (spec 7.2)",
          ob["status"] == "OPEN", str(ob)[:240])
    check("P3-2 NOT_EXECUTED keeps full executable remaining and no "
          "difference/held residue (obligation-level hold preserved)",
          dims["executable_remaining"] == 100000
          and dims["difference_open"] == 0
          and dims["held_unknown"] == 0, str(dims))
    s, batch = finance.call(
        "POST", f"{G103}/remittance-batches/draft", {
            "fund_account_id": account_id,
            "transfer_date": "2026-11-26",
            "obligation_ids": [obD]})
    check("P3-3 NOT_EXECUTED obligation can join a new batch draft",
          s == 201, f"{s} {str(batch)[:200]}")
    if s == 201:
        # Return the obligation to OPEN before the resend probe (a
        # drafted batch moves it to INSTRUCTED; cancel restores it,
        # the B4-03 form).
        finance.call(
            "POST", f"{G103}/remittance-batches/{batch['id']}/cancel",
            {"reason": "FIXP resend probe preparation"})
    s, resend = finance.call(
        "POST", f"{G103}/remittance-obligations/{obD}/resend",
        {"amount": 40000, "transfer_date": "2026-11-26"})
    check("P3-C1 resend after NOT_EXECUTED creates a new attempt",
          s == 201 and resend.get("attempt_id") not in (None, attD),
          f"{s} {str(resend)[:200]}")
    # Controls: other mappings unchanged.
    stlE, obE, attE = make_obligation("PXE", 60000, "2026/11/18")
    import_result([{"attempt_id": attE, "result": "SUCCEEDED",
                    "actual_amount": 60000, "debit_confirmed": True}])
    ob = obligation_of(stlE)
    check("P3-C2 full SUCCEEDED still maps to CONFIRMED",
          ob["status"] == "CONFIRMED", str(ob)[:200])
    s, b = finance.call("POST", f"{G103}/remittance-results/import", {
        "evidence_type": "BANK_RESULT_FILE",
        "lines": [{"attempt_id": attE, "result": "SUCCEEDED",
                   "actual_amount": 60000, "debit_confirmed": True}]})
    ob = obligation_of(stlE)
    check("P3-C3 duplicate result line does not corrupt the "
          "CONFIRMED obligation (no freeze, status unchanged)",
          ob["status"] == "CONFIRMED"
          and sql("SELECT IFNULL(frozen_at,'~') FROM "
                  f"remittance_obligations WHERE id={obE}") == "~",
          f"import_status={s} ob={str(ob)[:200]}")

    print(f"SUMMARY FIXP-PART g103 done")
    finish()
else:
    raise SystemExit(f"unknown FIXP_PART={PART}")
