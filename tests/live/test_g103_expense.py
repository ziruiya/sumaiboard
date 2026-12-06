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

"""G1-03 B3 live tests: expenses, advances, payment flow (section 6)
plus carryover items 3 (L_target non-cash reduction fact chain) and 4
(effective net amount from refund-netted payments + FINALIZED settlements
only).

EX-03 four groups, EX-12 (no execution before approval; CONSUME in the
same transaction), EX-16 (over-amount execution refused; abnormal bank
actual isolated), EX-17 (competing instructions cap at 5,000), EX-18
(Available=0 yet RESERVATION_Q executes, FRESH blocked), EX-19
(Q / W_t / T never double-consumed), both refund kinds and the
re-payment t_quota cap.

Runs AFTER test_g103_fee.py. Stack: g103test. Exit = failure count.
"""

activate_cutover()
owner_account = make_account(exec1, "B3-EXP", "OWNER_FUNDS", "7650031")
company_account = make_account(exec1, "B3-EXP-CO", "COMPANY_FUNDS", "7650032")
profile_id = make_profile()
PAYEE = int(sql("SELECT id FROM parties ORDER BY id LIMIT 1"))
make_destination()


def make_expense(contract_id, tag, amount, bearer="OWNER"):
    status, body = finance.call("POST", f"{G103}/expenses", {
        "management_contract_id": contract_id, "source_type": "MANUAL",
        "source_reference": f"B3-{tag}", "description": f"B3費用 {tag}",
        "amount": amount, "tax_amount": 0})
    assert status == 201, (status, body)
    item_id = body["id"]
    status, body = finance.call("POST", f"{G103}/expenses/{item_id}/liabilities",
                                {"liabilities": [{"cost_bearer_type": bearer,
                                                  "amount": amount,
                                                  "tax_amount": 0}]})
    assert status == 201, (status, body)
    liability_id = body["liability_ids"][0]
    status, body = finance.call("POST", f"{G103}/expenses/{item_id}/confirm", {})
    assert status == 200, (status, body)
    return item_id, liability_id


def quantities(liability_id):
    status, body = finance.call("GET", f"{G103}/expenses")
    for item in body["items"]:
        for liab in item["liabilities"]:
            if liab["id"] == liability_id:
                return liab["quantities"]
    raise AssertionError(f"liability {liability_id} not found")


def make_instruction(contract_tag, code, payer_source, account_id, lines,
                     key):
    return finance.call("POST", f"{G103}/payment-instructions", {
        "instruction_code": code, "payee_party_id": PAYEE,
        "payer_fund_source": payer_source, "fund_account_id": account_id,
        "scheduled_date": "2026-11-25", "idempotency_key": key,
        "lines": lines})


def bank_out_ref(account_id, amount, date="2026-11-25"):
    """RW-4 M-40 fixture: a REAL bank OUT fact for an execution."""
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '{date}', 'OUT', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    txn_id = int(sql("SELECT MAX(id) FROM bank_transactions "
                     f"WHERE fund_account_id={account_id} "
                     "AND direction='OUT'"))
    return f"banktxn:{txn_id}"


def bank_in_id(account_id, amount, date="2026-11-25"):
    """RW-4 M-40 fixture: a REAL bank IN fact for a refund."""
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '{date}', 'IN', {amount},
                    '返金', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account_id} "
                   "AND direction='IN'"))


def approve_and_execute(ins_id, line_amounts, client_note=""):
    finance.call("POST", f"{G103}/payment-instructions/{ins_id}/submit", {})
    status, body = exec1.call(
        "POST", f"{G103}/payment-instructions/{ins_id}/approve", {})
    assert status == 200, (status, body)
    results = []
    account_of = int(sql(
        "SELECT fund_account_id FROM expense_payment_instructions "
        f"WHERE id={ins_id}"))
    for line in body["lines"]:
        if line["amount"] in line_amounts:
            s, b = finance.call(
                "POST", f"{G103}/payment-instructions/{ins_id}/lines/{line['id']}/execute",
                {"amount": line["amount"], "paid_date": "2026-11-25",
                 "bank_evidence_ref": bank_out_ref(account_of,
                                                   line["amount"])})
            results.append((s, b))
    return results


def reservation_of(liability_id):
    return int(sql(f"SELECT id FROM expense_reservations "
                   f"WHERE liability_id={liability_id} "
                   "ORDER BY id DESC LIMIT 1"))


def settle_with_expense(contract_id, month, liability_id, classification,
                        amount):
    status, body = finance.call("POST", f"{G103}/settlements/generate", {
        "management_contract_id": contract_id, "period_month": month,
        "expense_choices": {str(liability_id): {
            "classification": classification, "amount": amount}}})
    assert status == 201, (status, body)
    stl = body["id"]
    finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
    s, b = finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})
    assert s == 200, (s, b)
    return stl


# --- EX-03 group 1: advance recovered over two settlements --------------------
contract = clone_contract("EXP-G1")
plan = make_plan("B3EXPG1", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXPG1"))
seed_ledger(company_account, contract, "COMPANY_FUNDS", 100000, "EXPG1-SEED")
item, liab = make_expense(contract, "EXPG1", 12000)
s, b = make_instruction("x", "B3-EXPG1-INS", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab, "amount": 12000,
                          "fund_source_kind": "FRESH_FUNDS"}], "expg1-ins")
ins = b["id"]
approve_and_execute(ins, [12000])
q = quantities(liab)
check("E01 EX-03 group1: after company payment D=12000, U=0",
      q["D_advance"] == 12000 and q["U_unfulfilled"] == 0, str(q))
settle_with_expense(contract, "2026-11-01", liab, "ADVANCE_RECOVERY", 7000)
q = quantities(liab)
check("E02 EX-03 group1: first recovery 7000 -> D=5000",
      q["D_advance"] == 5000, str(q))
settle_with_expense(contract, "2026-12-01", liab, "ADVANCE_RECOVERY", 5000)
q = quantities(liab)
check("E03 EX-03 group1: second recovery 5000 -> D=0",
      q["D_advance"] == 0, str(q))
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract, "period_month": "2027-01-01",
    "expense_choices": {str(liab): {"classification": "ADVANCE_RECOVERY",
                                    "amount": 1000}}})
check("E04 EX-03 group1: a third recovery is impossible (D exhausted)",
      status == 422, str(body)[:200])

# --- EX-03 group 2: partial company payment + direct party payment -------------
contract = clone_contract("EXP-G2")
plan = make_plan("B3EXPG2", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXPG2"))
seed_ledger(company_account, contract, "COMPANY_FUNDS", 100000, "EXPG2-SEED")
item, liab = make_expense(contract, "EXPG2", 12000)
s, b = make_instruction("x", "B3-EXPG2-INS", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab, "amount": 4000,
                          "fund_source_kind": "FRESH_FUNDS"}], "expg2-ins")
approve_and_execute(b["id"], [4000])
q = quantities(liab)
check("E05 EX-03 group2: company payment 4000 -> F=4000 U=8000 D=4000",
      q["F_fulfilled"] == 4000 and q["U_unfulfilled"] == 8000
      and q["D_advance"] == 4000, str(q))
ledger_before_e06 = int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
status, body = finance.call("POST", f"{G103}/expenses/direct-payments", {
    "liability_id": liab, "amount": 5000, "paid_date": "2026-11-20",
    "payee_party_id": PAYEE,
    "evidence_ref": "RECEIPT:G2", "idempotency_key": "expg2-direct"})
# RW-6 / M-16 correction (reply-17 item 6): E06 used to assert the 201
# alone. It now also proves the DIRECT_PARTY registration wrote NO fund
# ledger entry (the "no ledger" half of its own name), and E07 below
# proves the F-only quantity effect.
check("E06 EX-03 group2: DIRECT_PARTY payment registers F only (no ledger)",
      status == 201
      and int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
      == ledger_before_e06, str(body)[:200])
q = quantities(liab)
check("E07 EX-03 group2: after direct 5000 -> F=9000 U=3000, D unchanged 4000",
      q["F_fulfilled"] == 9000 and q["U_unfulfilled"] == 3000
      and q["D_advance"] == 4000, str(q))
settle_with_expense(contract, "2026-11-01", liab, "ADVANCE_RECOVERY", 4000)
q = quantities(liab)
check("E08 EX-03 group2: recovery 4000 -> D=0, residual U=3000 stays as N",
      q["D_advance"] == 0 and q["N_new"] == 3000, str(q))

# --- EX-03 group 3: reservation first, then owner-deposit execution -------------
contract = clone_contract("EXP-G3")
plan = make_plan("B3EXPG3", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXPG3"))
seed_ledger(owner_account, contract, "OWNER_OTHER", 50000, "EXPG3-SEED")
item, liab = make_expense(contract, "EXPG3", 12000)
settle_with_expense(contract, "2026-11-01", liab, "EXPENSE_RESERVATION", 8000)
q = quantities(liab)
check("E09 EX-03 group3: reservation 8000 -> Q=8000, N=4000",
      q["Q_reserved"] == 8000 and q["N_new"] == 4000, str(q))
s, b = make_instruction("x", "B3-EXPG3-INS", "OWNER_DEPOSIT", owner_account,
                        [{"liability_id": liab, "amount": 8000,
                          "fund_source_kind": "RESERVATION_Q",
                          "reservation_id": reservation_of(liab)}], "expg3-ins")
approve_and_execute(b["id"], [8000])
q = quantities(liab)
check("E10 EX-03 group3: reservation consumed by payment -> F=8000 Q=0 U=4000",
      q["F_fulfilled"] == 8000 and q["Q_reserved"] == 0
      and q["U_unfulfilled"] == 4000, str(q))
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract, "period_month": "2026-12-01",
    "expense_choices": {str(liab): {"classification": "ADVANCE_RECOVERY",
                                    "amount": 8000}}})
check("E11 EX-03 group3: ADVANCE_RECOVERY impossible for owner money (D=0)",
      status == 422, str(body)[:200])

# --- EX-12: no execution before approval ----------------------------------------
contract = clone_contract("EXP-12")
plan = make_plan("B3EXP12", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXP12"))
seed_ledger(owner_account, contract, "OWNER_OTHER", 50000, "EXP12-SEED")
charge12 = clone_charge(contract, 12000, "2026-11-01", "EXP12")
pay12, _ = make_payment(owner_account, profile_id, "TXN-B3E-012",
                        "2026/11/15", 12000, TENANT_NAME)
attribute(pay12, contract)
allocate(pay12, charge12, 12000)
item, liab = make_expense(contract, "EXP12", 12000)
settle_with_expense(contract, "2026-11-01", liab, "EXPENSE_RESERVATION", 5000)
s, b = make_instruction("x", "B3-EXP12-INS", "OWNER_DEPOSIT", owner_account,
                        [{"liability_id": liab, "amount": 5000,
                          "fund_source_kind": "RESERVATION_Q",
                          "reservation_id": reservation_of(liab)}], "exp12-ins")
ins = b["id"]
line_q = [l for l in b["lines"] if l["fund_source_kind"] == "RESERVATION_Q"][0]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins}/lines/{line_q['id']}/execute",
    {"amount": 5000, "paid_date": "2026-11-25"})
check("E12 EX-12: execution before approval is refused (no execute path)",
      status == 422, str(body)[:200])
finance.call("POST", f"{G103}/payment-instructions/{ins}/submit", {})
status, body = exec1.call("POST", f"{G103}/payment-instructions/{ins}/approve", {})
line_q = [l for l in body["lines"]
          if l["fund_source_kind"] == "RESERVATION_Q"][0]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins}/lines/{line_q['id']}/execute",
    {"amount": 5000, "paid_date": "2026-11-25",
     "bank_evidence_ref": bank_out_ref(owner_account, 5000)})
consume = sql(f"""SELECT COUNT(*) FROM expense_reservation_movements m
                  JOIN expense_reservations r ON r.id=m.reservation_id
                  WHERE r.liability_id={liab}
                    AND m.movement_type='CONSUME'""")
check("E13 EX-12: approved execution writes payment+ledger+CONSUME together",
      status == 201 and consume == "1"
      and quantities(liab)["Q_reserved"] == 0, str(body)[:200])

# --- EX-16: over-amount execution + abnormal actual ------------------------------
contract = clone_contract("EXP-16")
plan = make_plan("B3EXP16", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXP16"))
seed_ledger(company_account, contract, "COMPANY_FUNDS", 200000, "EXP16-SEED")
item, liab = make_expense(contract, "EXP16", 12000)
s, b = make_instruction("x", "B3-EXP16-INS", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab, "amount": 12000,
                          "fund_source_kind": "FRESH_FUNDS"}], "exp16-ins")
ins = b["id"]
finance.call("POST", f"{G103}/payment-instructions/{ins}/submit", {})
status, body = exec1.call("POST", f"{G103}/payment-instructions/{ins}/approve", {})
line = body["lines"][0]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins}/lines/{line['id']}/execute",
    {"amount": 120000, "paid_date": "2026-11-25",
     "bank_evidence_ref": "banktxn:1"})
check("E14 EX-16: executing 120000 against a 12000 authorization is refused",
      status == 422 and any("EX-16" in x for x in blockers_of(body)),
      str(body)[:240])
status, body = finance.call("POST", f"{G103}/payment-executions/abnormal", {
    "liability_id": liab, "fund_account_id": company_account, "amount": 120000,
    "paid_date": "2026-11-26", "payee_party_id": PAYEE,
    "evidence_ref": bank_out_ref(company_account, 120000, "2026-11-26")})
check("E15 EX-16: the bank actual is registered as an abnormal fact",
      status == 201 and body.get("abnormal") is True and body.get("isolated_from_F") is True, str(body)[:200])
q = quantities(liab)
check("E16 EX-16: abnormal amount never enters F (U=C-F stays >= 0)",
      q["F_fulfilled"] == 0 and q["U_unfulfilled"] == 12000, str(q))
status, body = finance.call("GET", f"{G103}/payment-executions/abnormal")
check("E17 EX-16: abnormal actual is listed for reconciliation follow-up",
      any(a["paid_amount"] == 120000 for a in body["items"]), str(body)[:200])

# --- EX-17: competing instructions ------------------------------------------------
contract = clone_contract("EXP-17")
plan = make_plan("B3EXP17", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXP17"))
seed_ledger(company_account, contract, "COMPANY_FUNDS", 100000, "EXP17-SEED")
item, liab = make_expense(contract, "EXP17", 20000)
s, b = make_instruction("x", "B3-EXP17-A", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab, "amount": 15000,
                          "fund_source_kind": "FRESH_FUNDS"}], "exp17-a")
ins_a = b["id"]
finance.call("POST", f"{G103}/payment-instructions/{ins_a}/submit", {})
exec1.call("POST", f"{G103}/payment-instructions/{ins_a}/approve", {})
status, body = make_instruction(
    "x", "B3-EXP17-B", "COMPANY_FUNDS", company_account,
    [{"liability_id": liab, "amount": 10000,
      "fund_source_kind": "FRESH_FUNDS"}], "exp17-b")
check("E18 EX-17: with 15000 occupied, a 10000 instruction exceeds the "
      "instructable remainder 5000 and is refused",
      status == 422 and "5000" in str(body), str(body)[:240])

# --- EX-18: Available=0, reservation still executable ------------------------------
contract = clone_contract("EXP-18")
plan = make_plan("B3EXP18", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXP18"))
seed_ledger(owner_account, contract, "OWNER_OTHER", 50000, "EXP18-SEED")
item, liab = make_expense(contract, "EXP18", 12000)
settle_with_expense(contract, "2026-11-01", liab, "EXPENSE_RESERVATION", 12000)
status, body = make_instruction(
    "x", "B3-EXP18-FRESH", "OWNER_DEPOSIT", owner_account,
    [{"liability_id": liab, "amount": 1000,
      "fund_source_kind": "FRESH_FUNDS"}], "exp18-fresh")
check("E19 EX-18: FRESH_FUNDS blocked when Available=0 (no collections)",
      status == 422, str(body)[:200])
s, b = make_instruction("x", "B3-EXP18-Q", "OWNER_DEPOSIT", owner_account,
                        [{"liability_id": liab, "amount": 12000,
                          "fund_source_kind": "RESERVATION_Q",
                          "reservation_id": reservation_of(liab)}], "exp18-q")
results = approve_and_execute(b["id"], [12000])
check("E20 EX-18: RESERVATION_Q executes despite Available=0",
      results and results[0][0] == 201
      and quantities(liab)["F_fulfilled"] == 12000, str(results)[:200])

# --- EX-19: Q / W_t / T single consumption ------------------------------------------
contract = clone_contract("EXP-19")
plan = make_plan("B3EXP19", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXP19"))
seed_ledger(owner_account, contract, "OWNER_OTHER", 80000, "EXP19-SEED-O")
seed_ledger(company_account, contract, "COMPANY_FUNDS", 80000, "EXP19-SEED-C")
item, liab = make_expense(contract, "EXP19", 20000)
s, b = make_instruction("x", "B3-EXP19-PAY", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab, "amount": 4000,
                          "fund_source_kind": "FRESH_FUNDS"}], "exp19-pay")
approve_and_execute(b["id"], [4000])
settle_with_expense(contract, "2026-11-01", liab, "ADVANCE_RECOVERY", 4000)
pay19 = int(sql(f"""SELECT id FROM expense_payments
                    WHERE liability_id={liab} AND entry_kind='ACTUAL'
                    ORDER BY id LIMIT 1"""))
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay19, "refund_kind": "PAYMENT_WITHDRAWAL",
    "amount": 4000, "idempotency_key": "exp19-refund",
    "bank_txn_id": bank_in_id(company_account, 4000)})
check("E21 EX-19 setup: withdrawal refund fixes t_quota=4000",
      status == 201 and int(body["t_quota_amount"]) == 4000, str(body)[:240])
refund_row = body["refund_payment_id"]
settle_with_expense(contract, "2026-12-01", liab, "EXPENSE_RESERVATION", 5000)
charge19 = clone_charge(contract, 3000, "2026-11-01", "EXP19")
pay19b, _ = make_payment(owner_account, profile_id, "TXN-B3E-019",
                         "2026/11/21", 3000, TENANT_NAME)
attribute(pay19b, contract)
alloc19 = allocate(pay19b, charge19, 3000)
status, body = finance.call("POST", f"{G103}/expenses/liabilities/{liab}/tenant-payment",
                            {"allocation_id": alloc19, "amount": 3000})
tenant_row = body["id"]
q = quantities(liab)
check("E22 EX-19 setup: Q=5000, W_t pending=3000, T=4000 all present",
      q["Q_reserved"] == 5000 and q["Wt_pending"] == 3000
      and q["T_balance"] == 4000, str(q))
s, b = make_instruction("x", "B3-EXP19-USE", "OWNER_DEPOSIT", owner_account,
                        [{"liability_id": liab, "amount": 5000,
                          "fund_source_kind": "RESERVATION_Q",
                          "reservation_id": reservation_of(liab)},
                         {"liability_id": liab, "amount": 3000,
                          "fund_source_kind": "WT_PENDING",
                          "source_allocation_id": tenant_row}],
                        "exp19-use")
results = approve_and_execute(b["id"], [5000, 3000])
s2, b2 = make_instruction("x", "B3-EXP19-T", "COMPANY_FUNDS", company_account,
                          [{"liability_id": liab, "amount": 4000,
                            "fund_source_kind": "T_QUOTA",
                            "source_refund_id": refund_row}], "exp19-t")
results2 = approve_and_execute(b2["id"], [4000])
q = quantities(liab)
check("E23 EX-19: Q, W_t and T each consumed exactly once (all zero after)",
      q["Q_reserved"] == 0 and q["Wt_pending"] == 0 and q["T_balance"] == 0,
      str(q))
status, body = make_instruction(
    "x", "B3-EXP19-T2", "COMPANY_FUNDS", company_account,
    [{"liability_id": liab, "amount": 1000, "fund_source_kind": "T_QUOTA",
      "source_refund_id": refund_row}], "exp19-t2")
check("E24 EX-19/re-payment cap: the same refund row cannot fund twice",
      status == 422, str(body)[:200])

# --- refunds: COST_REDUCTION + carryover 3 & 4 --------------------------------------
contract = clone_contract("EXP-RF")
plan = make_plan("B3EXPRF", 1, "0.050000")
set_terms(contract, plan, plan_snapshot(plan, "B3EXPRF"))
seed_ledger(company_account, contract, "COMPANY_FUNDS", 100000, "EXPRF-SEED")
item, liab = make_expense(contract, "EXPRF", 12000)
s, b = make_instruction("x", "B3-EXPRF-INS", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab, "amount": 12000,
                          "fund_source_kind": "FRESH_FUNDS"}], "exprf-ins")
approve_and_execute(b["id"], [12000])
settle_with_expense(contract, "2026-11-01", liab, "ADVANCE_RECOVERY", 12000)
pay_rf = int(sql(f"""SELECT id FROM expense_payments
                    WHERE liability_id={liab} AND entry_kind='ACTUAL'
                    ORDER BY id LIMIT 1"""))
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_rf, "amount": 3000,
    "idempotency_key": "exprf-nokind"})
check("E25 refund without refund_kind is refused (determination mandatory)",
      status == 422 and any("refund_kind" in x for x in blockers_of(body)),
      str(body)[:240])
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_rf, "refund_kind": "COST_REDUCTION",
    "amount": 13000,
    "idempotency_key": "exprf-over"})
check("E26 refund above the original effective amount is refused",
      status == 422, str(body)[:200])
ledger_before = int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_rf, "refund_kind": "COST_REDUCTION",
    "amount": 3000,
    "idempotency_key": "exprf-cr",
    "bank_txn_id": bank_in_id(company_account, 3000)})
check("E27 COST_REDUCTION refund books the reversal and auto-generates "
      "the 3000 return obligation (R=12000 > P=9000)",
      status == 201 and int(body["quantities"]["L_advance_open"]) == 3000,
      str(body)[:240])
q = quantities(liab)
check("E28 after COST_REDUCTION: C=9000, D=0 via the obligation (L=3000)",
      q["C_confirmed"] == 9000 and q["D_advance"] == 0
      and q["L_advance_open"] == 3000, str(q))
check("E29 carryover 4: quantities basis names its fact sources "
      "(refund-netted payments + FINALIZED settlements only)",
      q["basis_fact_ids"]["netting_sources"]
      == ["REFUND_NETTED_PAYMENTS", "FINALIZED_SETTLEMENTS_ONLY"]
      and len(q["basis_fact_ids"]["refund_reversal_payment_ids"]) >= 1
      and len(q["basis_fact_ids"]["finalized_settlement_ids"]) >= 1, str(q))
# RW-6 / M-16 correction (reply-17 item 5): the ids the basis NAMES are
# verified against the DB facts themselves -- every named settlement
# really is FINALIZED and every named refund-reversal payment really is
# a REFUNDED_REVERSAL expense payment of THIS liability.
_fin_ids = ",".join(str(int(x)) for x in
                    q["basis_fact_ids"]["finalized_settlement_ids"])
_rev_ids = ",".join(str(int(x)) for x in
                    q["basis_fact_ids"]["refund_reversal_payment_ids"])
check("E29b basis fact ids resolve to real FINALIZED settlements and "
      "this liability's refund-reversal payments",
      int(sql(f"""SELECT COUNT(*) FROM owner_settlements
                  WHERE id IN ({_fin_ids}) AND status='FINALIZED'"""))
      == len(q["basis_fact_ids"]["finalized_settlement_ids"])
      and int(sql(f"""SELECT COUNT(*) FROM expense_payments
                      WHERE id IN ({_rev_ids})
                        AND liability_id={liab}
                        AND reversal_of_id IS NOT NULL"""))
      == len(q["basis_fact_ids"]["refund_reversal_payment_ids"]),
      str(q["basis_fact_ids"]))
# carryover 4: a DRAFT settlement must NOT settle the obligation
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract, "period_month": "2026-12-01",
    "adjustments": [{"source_kind": "ADVANCE_REFUND_OBLIGATION",
                     "source_id": int(sql(
                         f"""SELECT id FROM advance_refund_obligations
                             WHERE liability_id={liab}
                             ORDER BY id DESC LIMIT 1""")),
                     "amount": 1000}]})
draft_stl = body["id"]
q = quantities(liab)
check("E30 carryover 4: DRAFT settlement does not settle obligations",
      q["L_advance_open"] == 3000, str(q))
finance.call("POST", f"{G103}/settlements/{draft_stl}/submit", {})
exec1.call("POST", f"{G103}/settlements/{draft_stl}/approve", {})
finance.call("POST", f"{G103}/settlements/{draft_stl}/finalize", {})
q = quantities(liab)
check("E31 carryover 4: FINALIZED settlement settles 1000 (L=2000)",
      q["L_advance_open"] == 2000, str(q))
# carryover 3: a pending reduction is closed by the independent fact chain
sql(f"""INSERT INTO advance_refund_obligations
       (tenant_id, liability_id, origin_payment_id, amount,
        occurred_accounting_month, settled_amount, status, idempotency_key)
       VALUES (1, {liab}, {pay_rf}, 2000, '2026-12-01', 0, 'OPEN',
               'exprf-extra-obl')""")
status, body = finance.call(
    "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liab}")
gq = body
check("E32 carryover 3: g102 engine flags the pending reduction as DEFERRED "
      "while L (4000) exceeds L_target (2000 = R11000-P9000-T0)",
      gq["L_reduction_status"] == "DEFERRED_G1_03"
      and gq["L_pending_reduction"] == 2000, str(gq)[:300])
ledger_mid = int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
status, body = finance.call(
    "POST", f"{G103}/expenses/liabilities/{liab}/adjust-ltarget", {})
check("E33 carryover 3: adjust-ltarget records the reduction fact "
      "(L back to L_target 2000)",
      status == 200 and body["L_advance_open"] == 2000, str(body)[:240])
ledger_after = int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
reductions = int(sql(f"""SELECT COUNT(*) FROM advance_obligation_reductions
                         WHERE obligation_id IN (
                           SELECT id FROM advance_refund_obligations
                           WHERE liability_id={liab})"""))
status, body = finance.call(
    "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liab}")
gq = body
check("E34 carryover 3: L_target now computed from the independent fact "
      "chain (no ledger entry written; status FACT_CHAIN)",
      ledger_after == ledger_mid and reductions >= 1
      and gq["L_reduction_status"] == "FACT_CHAIN_G1_03"
      and gq["quantities_status"] == "OK", str(gq)[:300])

finish()
