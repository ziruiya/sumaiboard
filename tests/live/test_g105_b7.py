"""G1-05 B7 live suite: DEFERRED_SPECIAL_BATCH S-01 / S-02 / S-03
evidence-binding tightenings in domain_g103.py.

S-01: bridge_fact_signed LEDGER_ENTRY branch -- the evidence must
bind to the ledger entry's registered source fact (source_type /
source_id): banktxn evidence must BE the source bank fact (or its
direct registered counterpart via payment / transfer registration);
a stored_file evidence must contain the source bank fact
(statement_contains_fact), be the source fact's own registered
evidence file (transfer legs), or be the reconciliation's own
registered statement evidence file (balance_basis file_id).

S-02: disposition FILE references DOWNGRADED -- a stored file has no
registered amount, so it cannot be the recovery fact of an
EXTERNAL_RECOVERY (frozen spec 5.5 M-28/R2-10 source-fact side:
usable only within its effective amount, once). FILE remains valid
as WRITE_OFF approval evidence. PAYMENT / BANK_TXN cumulative caps
are unchanged.

S-03: import_results lines-direct path -- an attached file must
bind (registered hash verified against the physical bytes + the
declared lines must equal the zengin-parsed lines; file hash and
line fingerprint recorded in the bank_evidences envelope). An
unbindable attached file forces the envelope down to
MANUAL_CONFIRMATION, and in the lines-direct path a
MANUAL_CONFIRMATION envelope requires a bank_reference on EVERY
line (the former "and no file_id" escape is removed). The
content_base64 path is untouched.

Snapshot discipline: unified snapshot structure, with
auto_link_evidence=False stated explicitly -- no evidence is ever
auto-linked by this suite.
"""
import base64
import hashlib
import json
import subprocess
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

AUTO_LINK_EVIDENCE = False

activate_cutover()
profile_id = make_profile()


def make_stored_file_local(tag, content, mime="application/pdf"):
    """stored_files row + physical bytes in the g103test app container
    (same pattern as g104harness.make_stored_file, g103 containers)."""
    digest = hashlib.sha256(content).hexdigest()
    key = f"g105-b7/{tag}-{digest[:10]}.bin"
    sql(f"""INSERT INTO stored_files (tenant_id, storage_key, original_name,
            mime_type, size_bytes, sha256, uploaded_by, status,
            created_by, updated_by)
            VALUES (1, '{key}', '{tag}.bin', '{mime}', {len(content)},
                    '{digest}', 4, 'ACTIVE', 4, 4)""")
    b64 = base64.b64encode(content).decode()
    script = ("import base64,os;"
              "p=os.path.join('/app/attachments', %r);"
              "os.makedirs(os.path.dirname(p),exist_ok=True);"
              "open(p,'wb').write(base64.b64decode(%r))") % (key, b64)
    out = subprocess.run(["docker", "exec", "g103test-app", "python3",
                          "-c", script], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[:300]
    return int(sql(f"SELECT id FROM stored_files WHERE storage_key='{key}'"))



def judge_needs_confirm(statement_id):
    """Resolve NEEDS_CONFIRM import lines (dedup caution) as confirmed
    distinct receipts, the rw11 pattern."""
    status, statement = finance.call(
        "GET", f"{G103}/bank-imports/{statement_id}")
    assert status == 200, (status, statement)
    for line in statement["lines"]:
        if line["classification"] == "NEEDS_CONFIRM":
            status, body = finance.call(
                "POST",
                f"{G103}/bank-imports/parses/{line['parse_id']}/judge",
                {"decision": "CONFIRM_NEEDS",
                 "note": "B7 verified distinct receipt"})
            assert status == 200, (status, body)


def import_file_id_of(txn_id):
    return int(sql(
        """SELECT f.file_id FROM bank_statement_files f
           JOIN bank_statement_lines l
             ON l.tenant_id=f.tenant_id AND l.statement_file_id=f.id
           JOIN bank_transaction_sources s
             ON s.tenant_id=l.tenant_id AND s.statement_line_id=l.id
           WHERE s.bank_transaction_id=%d LIMIT 1""" % txn_id))


def entry_of(txn_id):
    return int(sql(
        "SELECT id FROM fund_ledger_entries WHERE source_type='BANK_TXN' "
        f"AND source_id={txn_id} AND reversal_of_id IS NULL "
        "ORDER BY id LIMIT 1"))


def blockers_of(body):
    out = []
    if isinstance(body, dict):
        for key in ("blockers", "errors"):
            val = body.get(key)
            if isinstance(val, list):
                out.extend(str(v) for v in val)
            elif isinstance(val, str):
                out.append(val)
        detail = body.get("detail")
        if isinstance(detail, dict):
            out.extend(blockers_of(detail))
        elif isinstance(detail, str):
            out.append(detail)
    return out


# =====================================================================
# S-01: LEDGER_ENTRY bridge evidence binding
# =====================================================================
acct = make_account("B7S1")
acct_b = make_account("B7S1B")
_pay1, txn1 = make_payment(acct, profile_id, "TXN-B7-001",
                           "2029/03/10", 7000, "B7テストイチ")
_pay2, txn2 = make_payment(acct, profile_id, "TXN-B7-002",
                           "2029/03/12", 5000, "B7テストニ")
_pay3, txn3 = make_payment(acct_b, profile_id, "TXN-B7-003",
                           "2029/03/11", 9000, "B7テストサン")
e1, e2, e3 = entry_of(txn1), entry_of(txn2), entry_of(txn3)
f1, f2, f3 = (import_file_id_of(txn1), import_file_id_of(txn2),
              import_file_id_of(txn3))
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'B7-SEED-E4', 'b7-seed-e4', {acct}, NULL,
                'UNALLOCATED', 'RECEIPT', 'IN', 500,
                '2029-03-05', '2029-03-01', 'MANUAL_SEED', 0, 4, 4)""")
e4 = int(sql("SELECT id FROM fund_ledger_entries "
             "WHERE entry_code='B7-SEED-E4'"))
f0 = make_stored_file_local("b7-statement", b"%PDF-1.4 b7 statement\n")
sql("DELETE FROM month_closes WHERE period IN ('2029-03','2029-04')")

status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": acct, "period_month": "2029-03-01",
    "statement_balance": 11000, "statement_evidence_file_id": f0})
recon = body["id"] if status == 201 else 0
check("B7-S01 setup: March reconciliation generated (ledger 12500, "
      "statement 11000)", status == 201 and recon > 0,
      str(status) + str(body)[:200])


def bridge(entry, amount, evidence):
    return [{"direction": "LEDGER_ONLY", "amount": amount,
             "fact_ref_type": "LEDGER_ENTRY", "fact_ref_id": entry,
             "evidence_ref": evidence,
             "expected_resolution": "翌月に銀行明細へ到達予定"}]


status, body = exec1.call("POST", f"{G103}/reconciliations/{recon}/approve",
                          {"bridge_items": bridge(e1, 1000,
                                                  f"stored_file:{f2}")
                           + bridge(e4, 500, f"stored_file:{f0}")})
check("B7-S01-N1 a stored_file containing a DIFFERENT fact's txn "
      "(same account) cannot bridge this entry",
      status == 422 and any("来源事実" in b for b in blockers_of(body)),
      str(status) + str(body)[:240])

status, body = exec1.call("POST", f"{G103}/reconciliations/{recon}/approve",
                          {"bridge_items": bridge(e1, 1000,
                                                  f"banktxn:{txn2}")
                           + bridge(e4, 500, f"stored_file:{f0}")})
check("B7-S01-N2 a banktxn evidence that is not the entry's source "
      "fact itself is refused",
      status == 422 and any("来源事実本人と一致しません" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

status, body = exec1.call("POST", f"{G103}/reconciliations/{recon}/approve",
                          {"bridge_items": bridge(e1, 1000,
                                                  f"stored_file:{f3}")
                           + bridge(e4, 500, f"stored_file:{f0}")})
check("B7-S01-N3 another account's statement file cannot bridge "
      "this entry",
      status == 422 and any("来源事実" in b for b in blockers_of(body)),
      str(status) + str(body)[:240])

status, body = exec1.call("POST", f"{G103}/reconciliations/{recon}/approve",
                          {"bridge_items": bridge(e1, 1000,
                                                  f"stored_file:{f1}")
                           + bridge(e4, 500, f"banktxn:{txn1}")})
check("B7-S01-N4 a banktxn evidence can never bind to an entry whose "
      "source fact has no registered bank correspondence",
      status == 422 and any("登記対応がないため" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

status, body = exec1.call("POST", f"{G103}/reconciliations/{recon}/approve",
                          {"bridge_items":
                           bridge(e1, 1000, f"stored_file:{f1}")
                           + bridge(e4, 500, f"stored_file:{f0}")})
check("B7-S01-P1 approval succeeds: statement file containing the "
      "source txn binds the BANK_TXN entry; the reconciliation's own "
      "statement evidence binds the manual entry",
      status == 200 and body.get("approved_by") == 4,
      str(status) + str(body)[:240])
status, body = finance.call("POST", f"{G103}/reconciliations/{recon}/confirm",
                            {"bridge_items":
                             bridge(e1, 1000, f"stored_file:{f1}")
                             + bridge(e4, 500, f"stored_file:{f0}")})
check("B7-S01-P2 confirmation succeeds on the bound approval fact "
      "(difference 0)",
      status == 200 and body["status"] == "CONFIRMED"
      and body["difference_amount"] == 0,
      str(status) + str(body)[:240])

status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": acct, "period_month": "2029-04-01",
    "statement_balance": 12000, "statement_evidence_file_id": f0})
recon4 = body["id"] if status == 201 else 0
status, body = exec1.call("POST",
                          f"{G103}/reconciliations/{recon4}/approve",
                          {"bridge_items": bridge(e2, 500,
                                                  f"banktxn:{txn2}")})
check("B7-S01-P3 a banktxn evidence that IS the entry's source fact "
      "binds (approval recorded)",
      status == 200 and body.get("approved_by") == 4,
      str(status) + str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{recon4}/confirm",
                            {"bridge_items": bridge(e2, 500,
                                                    f"banktxn:{txn2}")})
check("B7-S01-P4 April confirmation succeeds on the source-fact "
      "banktxn bridge",
      status == 200 and body["status"] == "CONFIRMED"
      and body["difference_amount"] == 0,
      str(status) + str(body)[:240])

# =====================================================================
# S-02: disposition FILE downgrade
# =====================================================================
def set_terms(contract_id, plan_id, snap, effective_from="2026-11-01"):
    template = sql("""SELECT id FROM contract_terms_versions
                      WHERE contract_id=%d ORDER BY id LIMIT 1"""
                   % BASE_CONTRACT)
    payload = {"fee_plan_id": plan_id,
               "fee_plan_version": snap["plan_version"],
               "fee_plan_snapshot": snap,
               "start_date": effective_from, "end_date": None}
    return clone_row("contract_terms_versions", int(template), {
        "contract_id": str(contract_id), "terms_version": "1",
        "effective_from": f"'{effective_from}'", "effective_to": "NULL",
        "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
        "supersedes_version_id": "NULL",
        "terms_snapshot": f"'{sql_escape(json.dumps(payload))}'"},
        f"contract_id={contract_id} AND terms_version=1")


def make_plan(code, version, rate):
    sql(f"""INSERT INTO fee_plans (tenant_id, plan_code, plan_name,
           plan_version, rate, calculation_basis, included_charge_types,
           tax_inclusive, tax_rate, vacancy_exempt, rounding_rule,
           minimum_fee, effective_from, effective_to, status)
           VALUES (1, '{code}', '{code}', {version}, {rate},
           'CONTRACT_RENT', '["RENT", "COMMON_FEE"]', 1, 0.100000, 0,
           'FLOOR', 0, '2026-01-01', NULL, 'ACTIVE')""")
    return int(sql(f"SELECT id FROM fee_plans WHERE plan_code='{code}' "
                   f"AND plan_version={version}"))


def plan_snapshot(plan_id, code):
    return {"plan_code": code, "plan_name": code, "plan_version": 1,
            "rate": "0.050000", "calculation_basis": "CONTRACT_RENT",
            "included_charge_types": ["RENT", "COMMON_FEE"],
            "tax_inclusive": True, "tax_rate": "0.100000",
            "vacancy_exempt": False, "rounding_rule": "FLOOR",
            "minimum_fee": 0}


def seed_ledger(account_id, contract_id, category, amount, tag):
    sql(f"""INSERT INTO fund_ledger_entries
           (tenant_id, entry_code, transaction_group_id, fund_account_id,
            management_contract_id, fund_category, entry_type, direction,
            amount, posting_date, accounting_month, source_type, source_id)
           VALUES (1, 'B7LED-{tag}', 'B7LED-{tag}', {account_id},
           {contract_id}, '{category}', 'OPENING', 'IN', {amount},
           '2026-11-05', '2026-11-01', 'OPENING_BALANCE', 0)""")


def allocate(payment_id, charge_id, amount):
    status, body = finance.call(
        "POST", f"{G103}/payments/{payment_id}/allocations",
        {"charge_id": charge_id, "amount": amount})
    assert status == 201, (status, body)
    return body["id"]


def attribute(payment_id, contract_id):
    status, body = finance.call(
        "POST", f"{G103}/payments/{payment_id}/attributions", {
            "management_contract_id": contract_id, "basis_kind": "MANUAL",
            "basis_detail": {"note": "B7テスト帰属"}})
    assert status == 201, (status, body)
    return body


def generate_root(tag, acct_fee, acct_co):
    contract = clone_contract(tag)
    plan = make_plan(f"{tag}P", 1, "0.050000")
    set_terms(contract, plan, plan_snapshot(plan, f"{tag}P"))
    charge = clone_charge(contract, 85000, "2026-11-01", tag)
    pay, txn = make_payment(acct_fee, profile_id, f"TXN-{tag}-001",
                            "2026/11/16", 85000, TENANT_NAME,
                            review_import=judge_needs_confirm)
    attribute(pay, contract)
    allocate(pay, charge, 85000)
    seed_ledger(acct_co, contract, "COMPANY_FUNDS", 100000, f"{tag}-SEED")
    status, body = finance.call("POST", f"{G103}/management-fees/generate",
                                {"management_contract_id": contract,
                                 "period_month": "2026-11-01"})
    assert status == 200 and body["results"][0]["status"] == "GENERATED", \
        (status, body)
    return body["results"][0]["accrual_id"], txn


sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
fee_acct = make_account("B7FEE")
fee_co = make_account("B7FEECO", account_type="COMPANY_FUNDS")
root_a, txn_fee = generate_root("B7FA", fee_acct, fee_co)
root_b, _txn_fee_b = generate_root("B7FB", fee_acct, fee_co)
disp_file = make_stored_file_local("b7-disp-evidence",
                                   b"%PDF-1.4 b7 disposition\n")


def disposition(root, dtype, amount, ref, key):
    return finance.call("POST", f"{G103}/management-fee-dispositions", {
        "root_accrual_id": root, "disposition_type": dtype,
        "amount": amount, "evidence_ref": ref,
        "reason": "B7 disposition probe", "idempotency_key": key})


status, body = disposition(root_a, "EXTERNAL_RECOVERY", 100,
                           f"FILE:{disp_file}", "b7-d1")
check("B7-S02-N1 EXTERNAL_RECOVERY with a FILE reference is refused "
      "(a stored file has no registered amount)",
      status == 422 and any("登記金額を持たないため" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

status, body = disposition(root_b, "EXTERNAL_RECOVERY", 100,
                           f"FILE:{disp_file}", "b7-d2")
check("B7-S02-N2 the same FILE reference on another root is refused "
      "as well (no cross-root reuse)",
      status == 422 and any("登記金額を持たないため" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

status, body = disposition(root_a, "EXTERNAL_RECOVERY", 400,
                           f"BANK_TXN:{txn_fee}", "b7-d3")
disp_ok = body["id"] if status == 201 else 0
check("B7-S02-P1 EXTERNAL_RECOVERY with a BANK_TXN fact within its "
      "amount is accepted", status == 201 and disp_ok > 0,
      str(status) + str(body)[:240])
status, body = exec1.call(
    "POST", f"{G103}/management-fee-dispositions/{disp_ok}/approve", {})
check("B7-S02-P2 the BANK_TXN disposition approves (executive, "
      "not the submitter)", status == 200
      and body.get("approved_by") == 4, str(status) + str(body)[:240])
status, body = disposition(root_b, "EXTERNAL_RECOVERY", 84601,
                           f"BANK_TXN:{txn_fee}", "b7-d4")
check("B7-S02-P3 the cumulative cap on the same BANK_TXN fact still "
      "binds (400 approved + 84601 > 85000 fact amount)",
      status == 422 and any("一回性" in b for b in blockers_of(body)),
      str(status) + str(body)[:240])
status, body = disposition(root_b, "EXTERNAL_RECOVERY", 84600,
                           f"BANK_TXN:{txn_fee}", "b7-d5")
check("B7-S02-P4 a second disposition within the remaining fact "
      "amount is accepted", status == 201,
      str(status) + str(body)[:240])
status, body = disposition(root_a, "WRITE_OFF", 100,
                           f"FILE:{disp_file}", "b7-d6")
check("B7-S02-P5 WRITE_OFF with a FILE reference remains valid "
      "approval evidence", status == 201,
      str(status) + str(body)[:240])

# =====================================================================
# S-03: import_results lines-direct binding / forced downgrade
# =====================================================================

def make_destination():
    """An ACTIVE remittance destination is a finalize gate fact
    (section 7.2) -- register one for the cloned contracts' payee
    (the fee suite's fixture pattern)."""
    payee_party_id = int(sql(
        "SELECT payee_party_id FROM management_contracts "
        f"WHERE id={BASE_CONTRACT}"))
    existing = sql("SELECT id FROM remittance_destinations "
                   f"WHERE payee_party_id={payee_party_id} "
                   "AND status='ACTIVE' ORDER BY id LIMIT 1")
    if existing:
        return int(existing)
    status, body = finance.call(
        "POST", "/api/rental/g102/remittance-destinations", {
            "payee_party_id": payee_party_id, "bank_code": "0030",
            "branch_code": "030", "bank_account_type": "ORDINARY",
            "bank_account_number": "7654321",
            "bank_account_holder": "ﾔﾏﾀﾞﾀﾛｳ",
            "effective_from": "2026-11-01"})
    assert status == 201, (status, body)
    dest_id = body["id"]
    status, body = exec1.call(
        "POST",
        f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
        {"version": body["version"]})
    assert status == 200, (status, body)
    sql(f"""UPDATE remittance_destinations
            SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
            WHERE id={dest_id}""")
    return dest_id


RACCT = make_account("B7S3")
make_destination()


def run_batch(oid, date):
    s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": RACCT, "transfer_date": date,
        "obligation_ids": [oid]})
    assert s == 201, (s, batch)
    bid = batch["id"]
    attempt = batch["lines"][0]["id"]
    s, b = exec1.call("POST", f"{G103}/remittance-batches/{bid}/approve",
                      {})
    assert s == 200, (s, b)
    s, b = finance.call("POST",
                        f"{G103}/remittance-batches/{bid}/generate-file",
                        {})
    assert s == 200, (s, b)
    s, b = finance.call("POST", f"{G103}/remittance-batches/{bid}/submit",
                        {"bank_reference": f"B7-{bid}"})
    assert s == 200, (s, b)
    return bid, attempt


def sjis_record(fields):
    out = b""
    for text, width, zero in fields:
        raw = text.rjust(width, "0") if zero else text
        enc = raw.encode("shift_jis")
        assert len(enc) <= width, (text, width)
        out += enc + b" " * (width - len(enc))
    assert len(out) == 120, len(out)
    return out


def zengin_result_bytes(attempt_id, amount, mark="1"):
    header = sjis_record([("1", 1, False), ("21", 2, False),
                          ("0", 1, False), ("1234567890", 10, True),
                          ("ｽﾏｲｶﾝﾘ", 40, False), ("1125", 4, False),
                          ("0030", 4, False), ("ﾃｽﾄｷﾞﾝｺｳ", 15, False),
                          ("030", 3, False), ("ﾎﾝﾃﾝ", 15, False),
                          ("1", 1, False), ("7650099", 7, True),
                          ("", 17, False)])
    data = sjis_record([("2", 1, False), ("0030", 4, False),
                        ("ｱｵｿﾞﾗｷﾞﾝｺｳ", 15, False), ("030", 3, False),
                        ("ﾅｺﾞﾔ", 15, False), ("", 4, False),
                        ("1", 1, False), ("7654321", 7, True),
                        ("ﾔﾏﾀﾞﾀﾛｳ", 30, False),
                        (str(amount), 10, True), ("1", 1, False),
                        (f"A{attempt_id:09d}", 10, False),
                        ("", 10, False), ("7", 1, False),
                        (mark, 1, False), ("", 7, False)])
    trailer = sjis_record([("8", 1, False), ("1", 6, True),
                           (str(amount), 12, True), ("", 101, False)])
    end = sjis_record([("9", 1, False), ("", 119, False)])
    return b"\r\n".join([header, data, trailer, end]) + b"\r\n"


def fresh_attempt(tag, month, pay_date, batch_date):
    _c, stl, _b = build_finalized_settlement(
        tag, 30000, month=month, pay_date=pay_date,
        account_id=RACCT, profile_id=profile_id,
        review_import=judge_needs_confirm)
    ob = obligation_of(stl)
    _bid, attempt = run_batch(ob["id"], batch_date)
    return attempt


def import_lines(lines, evidence_type="BANK_RESULT_FILE", file_id=None,
                 content_b64=None):
    payload = {"evidence_type": evidence_type, "lines": lines}
    if file_id is not None:
        payload["file_id"] = file_id
    if content_b64 is not None:
        payload = {"evidence_type": evidence_type,
                   "content_base64": content_b64}
    return finance.call("POST", f"{G103}/remittance-results/import",
                        payload)


def line(attempt, amount=30000, ref=None, vdate="2028-02-25"):
    row = {"attempt_id": attempt, "result": "SUCCEEDED",
           "actual_amount": amount, "debit_confirmed": True,
           "bank_value_date": vdate}
    if ref:
        row["bank_reference"] = ref
    return row


def envelope_of(attempt):
    row = sql(
        "SELECT e.evidence_type, e.summary, e.external_reference "
        "FROM bank_evidences e JOIN bank_evidence_lines l "
        "ON l.evidence_id=e.id "
        f"WHERE l.attempt_id={attempt} ORDER BY e.id DESC LIMIT 1")
    parts = row.split("\t")
    return parts[0], parts[1] if len(parts) > 1 else "", \
        parts[2] if len(parts) > 2 else ""


sql("DELETE FROM month_closes WHERE period IN "
    "('2028-02','2028-03','2028-04','2028-05','2028-06','2028-07',"
    "'2028-08')")

# N1: BANK_RESULT_FILE + unrelated (unparseable) file + forged lines
att = fresh_attempt("B7N1", "2028-02-01", "2028/02/16", "2028-02-25")
bogus = make_stored_file_local("b7-bogus", b"not a zengin file at all\n")
status, body = import_lines([line(att)], file_id=bogus)
check("B7-S03-N1 BANK_RESULT_FILE with an unrelated file_id and no "
      "bank_reference is refused (forced MANUAL_CONFIRMATION requires "
      "a per-line bank_reference)",
      status == 422 and any("bank_reference" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])
check("B7-S03-N1b the refused import recorded no result",
      sql(f"SELECT result IS NULL FROM remittance_attempts "
          f"WHERE id={att}") == "1")

# N2: real zengin file attached but declared lines differ from it
att = fresh_attempt("B7N2", "2028-03-01", "2028/03/16", "2028-03-25")
zfile = make_stored_file_local(
    "b7-zengin-n2", zengin_result_bytes(att, 30000),
    mime="text/plain")
status, body = import_lines([line(att, amount=25000, vdate="2028-03-25")], file_id=zfile)
check("B7-S03-N2 declared lines that differ from the attached "
      "file's parsed lines are refused without a bank_reference",
      status == 422 and any("bank_reference" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

# N3: MANUAL_CONFIRMATION hiding behind an attached file_id
att = fresh_attempt("B7N3", "2028-04-01", "2028/04/16", "2028-04-25")
status, body = import_lines([line(att, vdate="2028-04-25")],
                            evidence_type="MANUAL_CONFIRMATION",
                            file_id=bogus)
check("B7-S03-N3 MANUAL_CONFIRMATION lines without bank_reference "
      "are refused even when a file_id is attached (the former "
      "file_id escape is removed)",
      status == 422 and any("bank_reference" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

# P1: attached zengin file whose parsed lines match the declared lines
att = fresh_attempt("B7P1", "2028-05-01", "2028/05/16", "2028-05-25")
zfile = make_stored_file_local(
    "b7-zengin-p1", zengin_result_bytes(att, 30000),
    mime="text/plain")
status, body = import_lines([line(att, vdate="2028-05-25")], file_id=zfile)
etype, summary, extref = envelope_of(att) if status == 201 else ("", "", "")
check("B7-S03-P1 lines bound to the attached file import as "
      "BANK_RESULT_FILE with the file hash + line fingerprint in the "
      "envelope",
      status == 201 and etype == "BANK_RESULT_FILE"
      and "FILE_PARSE_BOUND" in summary and "file_sha256" in summary
      and "lines_fingerprint" in summary
      and extref.startswith("file:"),
      str(status) + str(body)[:200] + f" env={etype} {summary} {extref}")

# P2: content_base64 zengin path unchanged
att = fresh_attempt("B7P2", "2028-06-01", "2028/06/16", "2028-06-25")
status, body = import_lines(
    None, content_b64=base64.b64encode(
        zengin_result_bytes(att, 30000)).decode())
check("B7-S03-P2 the content_base64 zengin path still imports "
      "(file-derived lines, untouched)",
      status == 201 and sql(
          f"SELECT result FROM remittance_attempts WHERE id={att}")
      == "SUCCEEDED", str(status) + str(body)[:240])

# P3: compliant MANUAL_CONFIRMATION (per-line bank_reference)
att = fresh_attempt("B7P3", "2028-07-01", "2028/07/16", "2028-07-25")
status, body = import_lines([line(att, ref="B7-MANUAL-1", vdate="2028-07-25")],
                            evidence_type="MANUAL_CONFIRMATION")
etype, summary, extref = envelope_of(att) if status == 201 else ("", "", "")
check("B7-S03-P3 a MANUAL_CONFIRMATION import with a per-line "
      "bank_reference still imports",
      status == 201 and etype == "MANUAL_CONFIRMATION",
      str(status) + str(body)[:240] + f" env={etype}")

# P4: unbindable file + bank_reference -> proceeds, downgraded envelope
att = fresh_attempt("B7P4", "2028-08-01", "2028/08/16", "2028-08-25")
status, body = import_lines([line(att, ref="B7-DOWN-1", vdate="2028-08-25")], file_id=bogus)
etype, summary, extref = envelope_of(att) if status == 201 else ("", "", "")
check("B7-S03-P4 an unbindable attached file downgrades the envelope "
      "to MANUAL_CONFIRMATION (import proceeds only on the per-line "
      "bank_reference)",
      status == 201 and etype == "MANUAL_CONFIRMATION"
      and "FORCED_MANUAL_CONFIRMATION" in summary,
      str(status) + str(body)[:240] + f" env={etype} {summary}")

finish()
