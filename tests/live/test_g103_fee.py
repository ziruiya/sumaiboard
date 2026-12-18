import base64
import http.cookiejar
import json
import subprocess
import sys
import threading
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:160]}")
    return out.stdout.strip()


def guard_environment():
    out = subprocess.run(["docker", "exec", "g103test-app", "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g103test", out.stdout
    assert sql("SELECT DATABASE()") == "sb_g103"
    print("environment guard OK")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        status, body = self._call_once(method, path, payload)
        attempts = 0
        while status == 429 and isinstance(body, dict) and \
                "書き込み回数" in str(body.get("detail", "")) and attempts < 5:
            # The sample write limiter is 60 writes per session window;
            # under the pinned test clock the window never drains, so
            # rotate to a fresh session (auth routes are exempt).
            if getattr(self, "_login", None):
                self._call_once(*self._login)
            else:
                import time as _time
                _time.sleep(61)
            status, body = self._call_once(method, path, payload)
            attempts += 1
        return status, body

    def _call_once(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", BASE)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(req) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return error.code, {"raw": raw}


def guest():
    client = Client()
    client._login = ("POST", "/api/auth/guest-login", {})
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


def demo(account_id):
    client = Client()
    client._login = ("POST", "/api/auth/demo-login",
                     {"account_id": account_id})
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def blockers_of(body):
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        return detail.get("blockers", [])
    return []


guard_environment()
sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
exec1 = guest()   # user 4, executive
finance = demo(3)  # user 3, hq_finance
G103 = "/api/rental/g103"

BASE_CONTRACT = int(sql("""SELECT management_contract_id FROM rent_charges
                      WHERE status IN ('UNPAID','PARTIALLY_PAID')
                      GROUP BY management_contract_id
                      ORDER BY COUNT(*) DESC LIMIT 1"""))
TENANT_NAME = sql(f"""SELECT p.display_name FROM leases l
                      JOIN parties p ON p.id=l.tenant_party_id
                      JOIN rent_charges c ON c.lease_id=l.id
                      WHERE c.management_contract_id={BASE_CONTRACT} LIMIT 1""")

MAPPING = {"transaction_date": "取引日", "amount_in": "入金額",
           "amount_out": "出金額", "balance_after": "残高",
           "counterparty_name": "名義", "description": "摘要",
           "bank_transaction_ref": "取引ID"}
HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"


def make_account(exec_client, code, account_type, number):
    status, body = exec_client.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": account_type, "is_simulated": False,
        "bank_code": "0030", "branch_code": "030",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビースリー",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    assert status == 201, (status, body)
    return body["id"]


def make_profile(bank_code="0030"):
    status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
        "bank_code": bank_code, "profile_name": f"B3-{bank_code}",
        "encoding": "UTF-8", "header_row_index": 0, "column_mapping": MAPPING,
        "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
    assert status == 201, (status, body)
    return body["id"]

def make_destination(payee_party_id=None, holder="\uff94\uff8f\uff80\uff9e\uff80\uff9b\uff73"):
    """B5: an ACTIVE remittance destination is a finalize gate fact
    (section 7.2 strict) -- suites that finalize payable>0 settlements
    register one for the cloned contracts' payee."""
    if payee_party_id is None:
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
            "bank_account_holder": holder,
            "effective_from": "2026-11-01"})
    assert status == 201, (status, body)
    dest_id = body["id"]
    version = body["version"]
    status, body = exec1.call(
        "POST",
        f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
        {"version": version})
    assert status == 200, (status, body)
    # Kana names are part of the frozen obligation snapshot (section
    # 8.3 file generation refuses without them) -- same fixture
    # completion as the B4 harness.
    sql(f"""UPDATE remittance_destinations
            SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
            WHERE id={dest_id}""")
    return dest_id



def make_payment(account_id, profile_id, ref, date, amount, payer):
    csv_text = "\n".join([HEADER, f"{date},{amount},,{amount},{payer},家賃,{ref}"])
    status, body = finance.call("POST", f"{G103}/bank-imports", {
        "fund_account_id": account_id, "profile_id": profile_id,
        "filename": f"{ref}.csv",
        "content_base64": base64.b64encode(csv_text.encode()).decode()})
    assert status == 201 and not body["duplicate"], (status, body)
    file_id = body["file"]["id"]
    finance.call("POST", f"{G103}/bank-imports/{file_id}/precheck", {})
    s, b = finance.call("POST", f"{G103}/bank-imports/{file_id}/confirm", {})
    assert s == 200, (s, b)
    txn_id = int(sql(f"SELECT id FROM bank_transactions WHERE bank_transaction_ref='{ref}'"))
    finance.call("POST", f"{G103}/bank-transactions/{txn_id}/classify",
                 {"nature_kind": "RENT_COLLECTION"})
    status, body = finance.call("POST", f"{G103}/bank-transactions/{txn_id}/convert", {})
    assert status == 200, (status, body)
    return body["payment"]["id"], txn_id


def clone_row(table, template_id, overrides, where_clause):
    cols = sql(f"""SET SESSION group_concat_max_len=100000;
              SELECT GROUP_CONCAT(column_name) FROM information_schema.columns
                  WHERE table_schema='sb_g103' AND table_name='{table}'
                    AND extra NOT LIKE '%GENERATED%' AND column_name<>'id'
                    AND column_name NOT IN ('created_at','updated_at')""")
    col_list = [c for c in cols.split(",") if c]
    exprs = ", ".join(overrides.get(c, c) for c in col_list)
    sql(f"INSERT INTO {table} ({', '.join(col_list)}) SELECT {exprs} "
        f"FROM {table} WHERE id={template_id}")
    return int(sql(f"SELECT id FROM {table} WHERE {where_clause} ORDER BY id DESC LIMIT 1"))


def clone_charge(contract_id, amount, service_month, tag, charge_code="RENT"):
    template = sql(f"""SELECT c.id FROM rent_charges c
                       JOIN charge_types t ON t.id=c.charge_type_id
                       WHERE c.management_contract_id={BASE_CONTRACT}
                         AND t.charge_code='{charge_code}' ORDER BY c.id LIMIT 1""")
    return clone_row("rent_charges", int(template), {
        "amount": str(amount), "service_month": f"'{service_month}'",
        "charge_code": f"'B3-{tag}'", "status": "'UNPAID'",
        "source_reference": f"'B3-{tag}'", "source_type": "'MANUAL'",
        "management_contract_id": str(contract_id)},
        f"charge_code='B3-{tag}'")


def clone_contract(tag, extra_overrides=None):
    overrides = {"contract_code": f"'B3-{tag}'", "status": "'ACTIVE'"}
    if extra_overrides:
        overrides.update(extra_overrides)
    return clone_row("management_contracts", BASE_CONTRACT, overrides,
                     f"contract_code='B3-{tag}'")


def sql_escape(text):
    return text.replace("\\", "\\\\").replace("'", "\\'")


def set_terms(contract_id, plan_id, plan_snapshot, effective_from="2026-11-01",
              effective_to=None, terms_version=1):
    """Insert a single contract terms version whose snapshot points at
    the given fee plan (the ONLY application path for fee plans)."""
    template = sql(f"""SELECT id FROM contract_terms_versions
                       WHERE contract_id={BASE_CONTRACT} ORDER BY id LIMIT 1""")
    snap = {"fee_plan_id": plan_id, "fee_plan_version": plan_snapshot["plan_version"],
            "fee_plan_snapshot": plan_snapshot,
            "start_date": effective_from, "end_date": None}
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    new_id = clone_row("contract_terms_versions", int(template), {
        "contract_id": str(contract_id), "terms_version": str(terms_version),
        "effective_from": f"'{effective_from}'", "effective_to": to_sql,
        "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
        "supersedes_version_id": "NULL",
        "terms_snapshot": f"'{sql_escape(json.dumps(snap))}'"},
        f"contract_id={contract_id} AND terms_version={terms_version}")
    return new_id


def make_plan(code, version, rate, basis="CONTRACT_RENT",
              effective_from="2026-01-01", effective_to=None, status="ACTIVE",
              minimum_fee=0):
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    sql(f"""INSERT INTO fee_plans (tenant_id, plan_code, plan_name, plan_version,
           rate, calculation_basis, included_charge_types, tax_inclusive,
           tax_rate, vacancy_exempt, rounding_rule, minimum_fee,
           effective_from, effective_to, status)
           VALUES (1, '{code}', '{code}', {version}, {rate}, '{basis}',
           '["RENT", "COMMON_FEE"]', 1, 0.100000, 0, 'FLOOR', {minimum_fee},
           '{effective_from}', {to_sql}, '{status}')""")
    return int(sql(f"SELECT id FROM fee_plans WHERE plan_code='{code}' AND plan_version={version}"))


def plan_snapshot(plan_id, code="B3PLAN", version=1, rate="0.050000",
                  basis="CONTRACT_RENT"):
    return {"plan_code": code, "plan_name": code, "plan_version": version,
            "rate": rate, "calculation_basis": basis,
            "included_charge_types": ["RENT", "COMMON_FEE"],
            "tax_inclusive": True, "tax_rate": "0.100000",
            "vacancy_exempt": False, "rounding_rule": "FLOOR",
            "minimum_fee": 0}


def seed_ledger(account_id, contract_id, category, amount, tag,
                direction="IN", source_type="OPENING_BALANCE"):
    sql(f"""INSERT INTO fund_ledger_entries
           (tenant_id, entry_code, transaction_group_id, fund_account_id,
            management_contract_id, fund_category, entry_type, direction,
            amount, posting_date, accounting_month, source_type, source_id)
           VALUES (1, 'B3LED-{tag}', 'B3LED-{tag}', {account_id},
           {contract_id if contract_id else 'NULL'}, '{category}',
           'OPENING', '{direction}', {amount}, '2026-11-05', '2026-11-01',
           '{source_type}', 0)""")


def allocate(payment_id, charge_id, amount):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/allocations",
                                {"charge_id": charge_id, "amount": amount})
    assert status == 201, (status, body)
    return body["id"]


def attribute(payment_id, contract_id):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/attributions", {
        "management_contract_id": contract_id, "basis_kind": "MANUAL",
        "basis_detail": {"note": "B3テスト帰属"}})
    assert status == 201, (status, body)
    return body


def activate_cutover():
    status, body = finance.call("GET", f"{G103}/cutover")
    states = {item["domain"]: item["state"] for item in body["items"]}
    walk = {"NOT_STARTED": "PREPARING", "PREPARING": "READY",
            "READY": "ACTIVATED", "FAILED": "PREPARING"}
    for domain in ("management_fee", "expenses"):
        guard = 0
        while states.get(domain) != "ACTIVATED" and guard < 5:
            target = walk[states[domain]]
            payload = {"state": target}
            if target == "ACTIVATED":
                payload["first_month"] = "2026-11-01"
            s, b = exec1.call("POST", f"{G103}/cutover/{domain}/state", payload)
            assert s == 200, (domain, s, b)
            states[domain] = target
            guard += 1


def finish():
    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    sys.exit(len(FAILURES))

"""G1-03 B3 live tests: management-fee engine (section 5) + carryover 5.

EX-01 (F03 family: fee 4,250 on 85,000, payable 68,750 with the 12,000
advance recovered), EX-02 (three months, cumulative 12,750, B walk
4,250 -> 5,500 -> 0), EX-04 (credit 1,250 -> repayment 500 -> offset 750
-> SETTLED), EX-08 (mid-month plan/terms switch, fee 16,500, and the
rent-side segmented generation of carryover item 5 in the same month),
generation idempotency, V1-missing and closed-month blockers, fee-plan
version immutability and activation overlap.

Runs AFTER test_g103_settle.py (cutover already ACTIVATED).
Stack: g103test (127.0.0.1:18299, DB sb_g103). Exit = failure count.
"""
import urllib.parse

activate_cutover()
account_id = make_account(exec1, "B3-FEE", "OWNER_FUNDS", "7650021")
profile_id = make_profile()
company_account = make_account(exec1, "B3-FEE-CO", "COMPANY_FUNDS", "7650022")
make_destination()


def fee_family(root_id):
    status, body = finance.call("GET", f"{G103}/management-fees/{root_id}")
    assert status == 200, (status, body)
    return body


def generate(contract_id, month):
    return finance.call("POST", f"{G103}/management-fees/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})


# --- F-01..: EX-01 ------------------------------------------------------------
contract1 = clone_contract("FEE-1")
plan1 = make_plan("B3FEE1", 1, "0.050000")
set_terms(contract1, plan1, plan_snapshot(plan1, "B3FEE1"))
charge1 = clone_charge(contract1, 85000, "2026-11-01", "FEE1")
pay1, _ = make_payment(account_id, profile_id, "TXN-B3F-001",
                       "2026/11/16", 85000, TENANT_NAME)
attribute(pay1, contract1)
allocate(pay1, charge1, 85000)
seed_ledger(company_account, contract1, "COMPANY_FUNDS", 100000, "FEE1-SEED")
status, body = generate(contract1, "2026-11-01")
check("F01 EX-01 fee generation: A=4250 (5% of 85000, CONTRACT_RENT)",
      status == 200 and body["results"][0]["status"] == "GENERATED"
      and body["results"][0]["amount"] == 4250, str(body)[:240])
root1 = body["results"][0]["accrual_id"]
status, body = generate(contract1, "2026-11-01")
check("F02 generation re-run is idempotent (NO_DIFFERENCE, same root)",
      status == 200 and body["results"][0]["status"] == "NO_DIFFERENCE"
      and body["results"][0]["accrual_id"] == root1, str(body)[:240])
# company advances the 12,000 repair, recovered through the settlement
status, body = finance.call("POST", f"{G103}/expenses", {
    "management_contract_id": contract1, "source_type": "MANUAL",
    "source_reference": "B3-FEE1-REPAIR", "description": "修繕立替",
    "amount": 12000, "tax_amount": 0})
item1 = body["id"]
status, body = finance.call("POST", f"{G103}/expenses/{item1}/liabilities",
                            {"liabilities": [{"cost_bearer_type": "OWNER",
                                              "amount": 12000, "tax_amount": 0}]})
liab1 = body["liability_ids"][0]
finance.call("POST", f"{G103}/expenses/{item1}/confirm", {})
payee = int(sql("SELECT id FROM parties ORDER BY id LIMIT 1"))
status, body = finance.call("POST", f"{G103}/payment-instructions", {
    "instruction_code": "B3-FEE1-INS", "payee_party_id": payee,
    "payer_fund_source": "COMPANY_FUNDS", "fund_account_id": company_account,
    "scheduled_date": "2026-11-25", "idempotency_key": "fee1-ins-1",
    "lines": [{"liability_id": liab1, "amount": 12000,
               "fund_source_kind": "FRESH_FUNDS"}]})
ins1 = body["id"]
finance.call("POST", f"{G103}/payment-instructions/{ins1}/submit", {})
status, body = exec1.call("POST", f"{G103}/payment-instructions/{ins1}/approve", {})
line1 = body["lines"][0]["id"]
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         created_by, updated_by)
        VALUES (1, {company_account}, '2026-11-25', 'OUT', 12000,
                '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
fee_out = int(sql("SELECT MAX(id) FROM bank_transactions "
                  f"WHERE fund_account_id={company_account} "
                  "AND direction='OUT'"))
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins1}/lines/{line1}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": f"banktxn:{fee_out}"})
check("F03 advance executed", status == 201, str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract1,
                             "period_month": "2026-11-01"})
check("F04 EX-01 settlement payable = 85000-4250-12000 = 68750",
      status == 201 and body["payable_amount"] == 68750, str(body)[:240])
stl1 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl1}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl1}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{stl1}/finalize", {})
fam1 = fee_family(root1)
check("F05 EX-01 finalized: fee deducted EFFECTIVE, B=0, obligation "
      "generated in-transaction (B5 strict; was: obligation pending)",
      status == 200 and fam1["B"] == 0
      and body.get("remittance_obligation_pending") is False
      and sql(f"SELECT amount FROM remittance_obligations "
              f"WHERE settlement_id={stl1}") == "68750",
      str(body)[:200] + str(fam1))

# --- F-06..: EX-02 three months ------------------------------------------------
contract2 = clone_contract("FEE-2")
plan2 = make_plan("B3FEE2", 1, "0.050000")
set_terms(contract2, plan2, plan_snapshot(plan2, "B3FEE2"))
roots2 = {}
for month in ("2026-11-01", "2026-12-01", "2027-01-01"):
    clone_charge(contract2, 85000, month, f"FEE2-{month[:7]}")
    status, body = generate(contract2, month)
    assert status == 200 and body["results"][0]["amount"] == 4250, body
    roots2[month] = body["results"][0]["accrual_id"]
check("F06 EX-02 monthly accruals 4250 x3 (cumulative A target 12750)",
      len(roots2) == 3)
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract2, "period_month": "2026-12-01",
    "fee_choices": {str(roots2["2026-11-01"]): 3000}})
stl = body["id"]
finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})
check("F07 EX-02 after the second month: cumulative B = 12750",
      sum(fee_family(r)["B"] for r in roots2.values()) == 12750)
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract2, "period_month": "2027-01-01",
    "fee_choices": {str(roots2["2026-11-01"]): 1250,
                    str(roots2["2026-12-01"]): 4250,
                    str(roots2["2027-01-01"]): 4250}})
stl = body["id"]
finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})
total_a = sum(fee_family(r)["A"] for r in roots2.values())
total_b = sum(fee_family(r)["B"] for r in roots2.values())
total_r = sum(fee_family(r)["R"] for r in roots2.values())
check("F08 EX-02 cumulative A = 12750, R = 0 and B = 12750",
      total_a == 12750 and total_r == 0 and total_b == 12750,
      f"A={total_a} R={total_r} B={total_b}")
status, body = generate(contract2, "2026-12-01")
check("F09 EX-02 re-generation after deductions stays NO_DIFFERENCE",
      body["results"][0]["status"] == "NO_DIFFERENCE", str(body)[:200])

# --- F-10..: EX-04 credits ------------------------------------------------------
contract3 = clone_contract("FEE-3")
plan3 = make_plan("B3FEE3", 1, "0.050000")
set_terms(contract3, plan3, plan_snapshot(plan3, "B3FEE3"))
charge3 = clone_charge(contract3, 85000, "2026-11-01", "FEE3")
pay3, _ = make_payment(account_id, profile_id, "TXN-B3F-003",
                       "2026/11/18", 85000, TENANT_NAME)
attribute(pay3, contract3)
allocate(pay3, charge3, 85000)
status, body = generate(contract3, "2026-11-01")
root3 = body["results"][0]["accrual_id"]
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract3,
                             "period_month": "2026-11-01"})
stl3 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl3}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl3}/approve", {})
finance.call("POST", f"{G103}/settlements/{stl3}/finalize", {})
check("F10 full deduction first (B=0 before the negative correction)",
      fee_family(root3)["B"] == 0)
status, body = finance.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root3, "accrual_kind": "DIFFERENCE", "amount": -1250,
    "tax_amount": 0, "reason": "EX-04 負向更正", "idempotency_key": "fee3-corr-1"})
corr3 = body["id"]
status, body = finance.call(
    "POST", f"{G103}/management-fee-corrections/{corr3}/approve", {})
check("F11a correction approval requires an executive (finance is refused)",
      status in (403, 422), str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/management-fee-corrections/{corr3}/approve", {})
check("F11b executive (not the creator) approves the correction",
      status == 200, str(body)[:200])
status, body = finance.call("GET", f"{G103}/management-fee-credits")
credits3 = [c for c in body["items"]
            if c["root_accrual_id"] == root3 and c["open_amount"] == 1250]
check("F12 EX-04 credit 1250 auto-generated by the difference method",
      len(credits3) == 1, str(body)[:240])
credit3 = credits3[0]["id"]
status, body = finance.call("POST",
                            f"{G103}/management-fee-credits/{credit3}/repay",
                            {"amount": 500, "fund_account_id": account_id,
                             "idempotency_key": "fee3-repay-1"})
repay = body["id"]
check("F13 repayment initiated; L NOT reduced by initiation alone",
      fee_family(root3)["L"] == 1250)
exec1.call("POST", f"{G103}/management-fee-repayments/{repay}/approve", {})
check("F14 approval is authorization only: L still 1250 before evidence",
      fee_family(root3)["L"] == 1250)
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         created_by, updated_by)
        VALUES (1, {account_id}, '2026-11-25', 'OUT', 500,
                '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
fee_repay_out = int(sql("SELECT MAX(id) FROM bank_transactions "
                        f"WHERE fund_account_id={account_id} "
                        "AND direction='OUT'"))
status, body = finance.call("POST",
                            f"{G103}/management-fee-repayments/{repay}/confirm",
                            {"evidence_ref": f"banktxn:{fee_repay_out}"})
check("F15 evidence-backed confirmation settles 500 (L=750)",
      status == 200 and fee_family(root3)["L"] == 750, str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract3, "period_month": "2026-12-01",
    "adjustments": [{"source_kind": "MANAGEMENT_FEE_CREDIT",
                     "source_id": credit3, "amount": 750}]})
stl3b = body["id"]
finance.call("POST", f"{G103}/settlements/{stl3b}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl3b}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{stl3b}/finalize", {})
status, body = finance.call("GET", f"{G103}/management-fee-credits")
mine = [c for c in body["items"] if c["id"] == credit3][0]
check("F16 EX-04 offset 750 settles the credit; root reaches SETTLED_FINAL",
      status == 200 and mine["derived_status"] == "SETTLED"
      and fee_family(root3)["status"] == "SETTLED_FINAL", str(mine))

# --- F-17..: EX-08 segmentation + carryover 5 ----------------------------------
contract4 = clone_contract("FEE-4")
plan4a = make_plan("B3FEE4", 1, "0.050000",
                   effective_from="2026-11-01", effective_to="2026-11-16")
plan4b = make_plan("B3FEE4", 2, "0.060000", effective_from="2026-11-16")
set_terms(contract4, plan4a, plan_snapshot(plan4a, "B3FEE4", 1, "0.050000"),
          effective_from="2026-11-01", effective_to="2026-11-16", terms_version=1)
set_terms(contract4, plan4b, plan_snapshot(plan4b, "B3FEE4", 2, "0.060000"),
          effective_from="2026-11-16", terms_version=2)
clone_charge(contract4, 300000, "2026-11-01", "FEE4")
status, body = generate(contract4, "2026-11-01")
check("F17 EX-08 segmented fee: 150000x5% + 150000x6% = 16500",
      status == 200 and body["results"][0]["amount"] == 16500,
      str(body)[:240])
root4 = body["results"][0]["accrual_id"]
fam4 = fee_family(root4)
segs = fam4["basis_detail"]["segments"]
check("F18 basis_detail stores both segments with plan versions and days",
      len(segs) == 2 and segs[0]["days"] == 15
      and segs[1]["days"] == 15
      and segs[0]["fee_plan_version"] == 1 and segs[1]["fee_plan_version"] == 2,
      str(segs)[:300])
# carryover 5: rent charges generated per lease-terms segment in the same month
lease_id = int(sql(f"""SELECT c.lease_id FROM rent_charges c
                       WHERE c.management_contract_id={BASE_CONTRACT}
                       ORDER BY c.id LIMIT 1"""))
lv = sql(f"""SELECT id, terms_snapshot FROM lease_terms_versions
             WHERE contract_id={lease_id} AND version_status='EFFECTIVE'
               AND effective_from<='2026-11-01'
               AND (effective_to IS NULL OR effective_to>'2026-11-01')
             ORDER BY effective_from DESC LIMIT 1""")
lv_id, lv_snap = lv.split("\t", 1)
snap = json.loads(lv_snap)
sql(f"UPDATE lease_terms_versions SET effective_to='2026-11-16' WHERE id={lv_id}")
snap2 = dict(snap)
snap2["rent_amount"] = 200000
snap2["common_fee_amount"] = 0
clone_row("lease_terms_versions", int(lv_id), {
    "terms_version": "terms_version+100",
    "effective_from": "'2026-11-16'", "effective_to": "'2026-12-01'",
    "version_status": "'EFFECTIVE'",
    "terms_snapshot": f"'{sql_escape(json.dumps(snap2))}'"},
    f"contract_id={lease_id} AND effective_from='2026-11-16'")
sql(f"""UPDATE lease_terms_versions SET terms_snapshot=
        JSON_SET(terms_snapshot, '$.rent_amount', 100000,
                 '$.common_fee_amount', 0) WHERE id={lv_id}""")
sql(f"""DELETE FROM rent_charges WHERE lease_id={lease_id}
        AND service_month='2026-11-01' AND source_type='MONTHLY_RECURRING'""")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2026-11-01"})
check("F19 carryover 5: charges/generate accepts a mid-month terms switch",
      status == 200, str(body)[:200])
seg_total = sql(f"""SELECT SUM(amount) FROM rent_charges rc
                    JOIN charge_types t ON t.id=rc.charge_type_id
                    WHERE rc.lease_id={lease_id}
                      AND rc.service_month='2026-11-01'
                      AND rc.source_type='MONTHLY_RECURRING' AND t.charge_code='RENT'""")
check("F20 rent segmented by half-open intervals: "
      "100000*15/30 + 200000*15/30 = 150000",
      seg_total == "150000", seg_total)

# --- F-21..: blockers -----------------------------------------------------------
contract5 = clone_contract("FEE-5")  # no terms version at all
clone_charge(contract5, 85000, "2026-11-01", "FEE5")
status, body = generate(contract5, "2026-11-01")
check("F21 missing terms V1 blocks generation with an explicit reason",
      status == 200 and body["results"][0]["status"] == "FAILED"
      and "V1" in body["results"][0]["reason"], str(body)[:240])
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at,
       closed_by, closed_at)
       SELECT COALESCE(MAX(id),0)+1, '2027-03', 1, 'CLOSED', '{}', 'b3test',
              1, NOW(), 1, NOW() FROM month_closes""")
status, body = generate(contract1, "2027-03-01")
check("F22 CLOSED target month: generation refused per contract",
      status == 200 and body["results"][0]["status"] == "FAILED"
      and "CLOSED" in body["results"][0]["reason"], str(body)[:240])
sql("DELETE FROM month_closes WHERE period='2027-03'")

# --- F-23..: fee-plan versioning rules ------------------------------------------
status, body = finance.call("GET", f"{G103}/fee-plans")
plans = body["items"]
draft_plan = make_plan("B3FEE9", 1, "0.040000", status="DRAFT",
                       effective_from="2026-11-01", effective_to="2026-12-01")
status, body = exec1.call("POST", f"{G103}/fee-plans/{draft_plan}/activate", {})
check("F23 executive activation of a new plan version", status == 200,
      str(body)[:200])
overlap_plan = make_plan("B3FEE9", 2, "0.045000", status="DRAFT",
                         effective_from="2026-11-15")
status, body = exec1.call("POST", f"{G103}/fee-plans/{overlap_plan}/activate", {})
check("F24 overlapping effective period for the same plan_code is blocked",
      status == 422 and any("重複" in b for b in blockers_of(body)),
      str(body)[:240])
status, body = exec1.call("PATCH", f"{G103}/fee-plans/{plan1}",
                          {"rate": "0.070000", "version": 1})
check("F25 amount columns of a REFERENCED plan version are immutable",
      status == 422 and any("変更できません" in b for b in blockers_of(body)),
      str(body)[:240])
status, body = exec1.call("PATCH", f"{G103}/fee-plans/{overlap_plan}",
                          {"rate": "0.046000", "version": 1})
check("F26 unreferenced DRAFT version remains editable",
      status == 200, str(body)[:200])


# --- FIXL-A: parking charge (lease_id NULL) in fee generation (F-R5-09) --
# FIX-L WS-A: a parking charge (lease_id NULL, parking_contract_id set)
# must not block fee generation; it stays in the segment scan and
# contributes to the fee base under the frozen semantics, and is only
# excluded from the seg_details lease_ids attribution record.
_pk_building = int(sql("SELECT id FROM buildings ORDER BY id LIMIT 1"))
_pk_party = int(sql("SELECT id FROM parties ORDER BY id LIMIT 1"))
sql(f"""INSERT INTO parking_lots (tenant_id, lot_code, building_id,
        monthly_rent, status, created_by, updated_by)
        VALUES (1, 'FIXL-P1', {_pk_building}, 20000, 'ACTIVE', 4, 4)""")
_pk_lot = int(sql("SELECT id FROM parking_lots WHERE lot_code='FIXL-P1'"))
sql(f"""INSERT INTO parking_contracts (tenant_id, contract_code,
        parking_lot_id, tenant_party_id, start_date, end_date,
        monthly_rent, status, created_by, updated_by)
        VALUES (1, 'FIXL-PK1', {_pk_lot}, {_pk_party}, '2026-01-01', NULL,
                20000, 'ACTIVE', 4, 4)""")
_pk_contract = int(sql(
    "SELECT id FROM parking_contracts WHERE contract_code='FIXL-PK1'"))

contractP = clone_contract("FIXL-P1")
planP = make_plan("FIXLP1", 1, "0.050000")
set_terms(contractP, planP, plan_snapshot(planP, "FIXLP1"))
rent_charge_p = clone_charge(contractP, 100000, "2026-11-01", "FIXLP-RENT")
park_charge_p = clone_charge(contractP, 20000, "2026-11-01", "FIXLP-PARK")
sql(f"""UPDATE rent_charges SET lease_id=NULL,
        parking_contract_id={_pk_contract} WHERE id={park_charge_p}""")
_lease_p = int(sql(f"SELECT lease_id FROM rent_charges WHERE id={rent_charge_p}"))
status, body = generate(contractP, "2026-11-01")
check("FIXL-A1 parking-inclusive fee generation completes: fee = "
      "(100000+20000) x 5% = 6000 (independent derivation)",
      status == 200 and body["results"][0]["status"] == "GENERATED"
      and body["results"][0]["amount"] == 6000, str(body)[:240])
_root_p = body["results"][0]["accrual_id"] if status == 200 and \
    body["results"][0].get("accrual_id") else None
check("FIXL-A2 accrual exists for the parking-inclusive month "
      "(baseline red form: TypeError blocks generation, 0 accruals)",
      _root_p is not None
      and sql(f"""SELECT COUNT(*) FROM management_fee_accruals
                  WHERE management_contract_id={contractP}
                    AND period_month='2026-11-01'""") != "0")
if _root_p:
    _fam_p = fee_family(_root_p)
    _segs_p = _fam_p["basis_detail"]["segments"]
    check("FIXL-A3 seg_details.lease_ids == the non-NULL lease_id set "
          "exactly, while the parking charge stays in charge_ids",
          len(_segs_p) == 1 and _segs_p[0]["lease_ids"] == [_lease_p]
          and park_charge_p in _segs_p[0]["charge_ids"]
          and rent_charge_p in _segs_p[0]["charge_ids"],
          str(_segs_p)[:300])
    check("FIXL-A4 parking fee contribution is NOT dropped: segment base "
          "includes the parking amount (base=120000)",
          len(_segs_p) == 1 and _segs_p[0]["base"] == 120000,
          str(_segs_p)[:300])
# Suite-layer amount proof: an identical contract WITHOUT the parking
# charge yields 5000; the difference (1000) equals the independently
# derived parking contribution 20000 x 5%.
contractQ = clone_contract("FIXL-Q1")
planQ = make_plan("FIXLQ1", 1, "0.050000")
set_terms(contractQ, planQ, plan_snapshot(planQ, "FIXLQ1"))
rent_charge_q = clone_charge(contractQ, 100000, "2026-11-01", "FIXLQ-RENT")
status, body = generate(contractQ, "2026-11-01")
check("FIXL-A5 parking-free twin fee = 100000 x 5% = 5000; difference "
      "6000-5000 = 1000 == parking contribution 20000 x 5% (suite-layer "
      "amount proof, section 3.3 layer 2)",
      status == 200 and body["results"][0]["amount"] == 5000,
      str(body)[:240])
if status == 200 and body["results"][0].get("accrual_id"):
    _fam_q = fee_family(body["results"][0]["accrual_id"])
    _segs_q = _fam_q["basis_detail"]["segments"]
    _lease_q = int(sql(
        f"SELECT lease_id FROM rent_charges WHERE id={rent_charge_q}"))
    check("FIXL-A6 parking-free contract basis_detail is the frozen "
          "shape (single segment, base=100000, lease_ids=[rent lease], "
          "charge_ids=[rent charge]) -- unchanged-range invariance",
          len(_segs_q) == 1 and _segs_q[0]["base"] == 100000
          and _segs_q[0]["lease_ids"] == [_lease_q]
          and _segs_q[0]["charge_ids"] == [rent_charge_q],
          str(_segs_q)[:300])


finish()
