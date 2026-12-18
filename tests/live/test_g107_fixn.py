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


"""FIX-N live suite (F-R5-13 component A): settlement fee deduction
excludes the portions of a fee root whose charges are NOT backed by
the settlement basis (no allocation yet = L-102 type; paid but
attribution not yet confirmed / not in the eligible basis = L-104
type). Excluded portions stay in the root (carry-over) and are
deducted in the later settlement once backing exists.

Red form (baseline fa4b14a): the whole root B is deducted in M1 for
the L-102 and L-104 fixtures (root end balance 0 instead of the
derived carry-over 4250). Green form: only the backed portion is
deducted; Eq5 root-level amounts match the independent derivation
(root-3 type 94925, root-4 type 79225 -- recomputed below from the
fixture composition, not assumed).

Months: M1 = 2026-11, M2 = 2026-12. Stack: g103test. Exit = failures.
"""

activate_cutover()
account_id = make_account(exec1, "FIXN-A", "OWNER_FUNDS", "7659099")
profile_id = make_profile()
make_destination()
MAINT = f"{G103}/maintenance/complete-fee-deductions"
M1 = "2026-11-01"
M2 = "2026-12-01"


def fee_generate(cid, month):
    status, body = finance.call("POST", f"{G103}/management-fees/generate",
                                {"management_contract_id": cid,
                                 "period_month": month})
    assert status == 200, (status, body)
    return body["results"][0]


def settle_generate(cid, month, fee_choices=None):
    payload = {"management_contract_id": cid, "period_month": month}
    if fee_choices:
        payload["fee_choices"] = fee_choices
    status, body = finance.call("POST", f"{G103}/settlements/generate",
                                payload)
    assert status == 201, (status, body)
    return body


def finalize(stl):
    finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
    return finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})


def fee_line(stl):
    out = sql(f"""SELECT amount FROM settlement_lines
                  WHERE settlement_id={stl}
                    AND line_type='MANAGEMENT_FEE' LIMIT 1""")
    return int(out) if out else None


def root_b(root_id):
    status, body = finance.call("GET", f"{G103}/management-fees/{root_id}")
    assert status == 200, (status, body)
    return body["B"]


def eff_deductions(root_id):
    return int(sql(f"""SELECT COALESCE(SUM(amount),0)
                       FROM management_fee_deductions
                       WHERE root_accrual_id={root_id}
                         AND effective_status='EFFECTIVE'"""))


def backing_of(stl, root_id):
    snap = json.loads(sql(f"""SELECT calculation_snapshot
                              FROM owner_settlements WHERE id={stl}"""))
    for entry in snap.get("fee_backing") or []:
        if entry["root_id"] == root_id:
            return entry
    return None


def bulk_payment(cid, amount, received, tag, allocate_to=None):
    """Direct-SQL payment (+ optional allocation), FIXLE precedent."""
    sql(f"""INSERT INTO payments (tenant_id, payment_code, fund_account_id,
            received_date, amount, payer_name, payer_party_id,
            payment_source, status, management_contract_id,
            idempotency_key, created_by, updated_by)
            VALUES (1, 'FIXN-{tag}', {account_id}, '{received}', {amount},
                    'FIXN PAYER', NULL, 'TENANT', 'ALLOCATED', {cid},
                    'FIXN-{tag}', 4, 4)""")
    pay = int(sql(f"SELECT id FROM payments WHERE payment_code='FIXN-{tag}'"))
    if allocate_to is not None:
        sql(f"""INSERT INTO payment_allocations (tenant_id, payment_id,
                charge_id, amount, allocation_date, allocated_by,
                idempotency_key, created_by, updated_by)
                VALUES (1, {pay}, {allocate_to}, {amount}, '{received}',
                        4, 'FIXN-AL-{tag}', 4, 4)""")
    return pay


def bulk_allocate(pay, charge, amount, date, tag):
    sql(f"""INSERT INTO payment_allocations (tenant_id, payment_id,
            charge_id, amount, allocation_date, allocated_by,
            idempotency_key, created_by, updated_by)
            VALUES (1, {pay}, {charge}, {amount}, '{date}', 4,
                    'FIXN-AL-{tag}', 4, 4)""")


def setup_contract(tag, plan_code):
    cid = clone_contract(tag)
    plan = make_plan(plan_code, 1, "0.050000")
    set_terms(cid, plan, plan_snapshot(plan, plan_code))
    return cid


# --- A: L-102 type (rent unpaid in M1; late payment in M2) ----------
contractA = setup_contract("FIXN-A1", "FIXNA1")
chargeA = clone_charge(contractA, 85000, M1, "FIXNA1")
resA = fee_generate(contractA, M1)
rootA = resA["accrual_id"]
check("FIXN-A0 fee root accrues on the charge basis (85000 x 5% = 4250) "
      "regardless of receipt", resA["amount"] == 4250, str(resA)[:200])
stlA = settle_generate(contractA, M1)
check("FIXN-A1 L-102 type: M1 settlement deducts NOTHING for the "
      "unbacked root (derived: deduction 0, carry-over 4250); baseline "
      "red form deducts the full 4250 and the root ends at 0",
      stlA["management_fee"] == 0 and fee_line(stlA["id"]) is None,
      str(stlA)[:240])
bkA = backing_of(stlA["id"], rootA)
check("FIXN-A2 audit breakdown recorded in the settlement snapshot: "
      "excluded_fee 4250, deductible_before_cap 0, charge unbacked",
      bkA is not None and bkA.get("excluded_fee") == 4250
      and bkA.get("deductible_before_cap") == 0
      and bkA["charges"][0]["backed"] is False, str(bkA)[:300])
status, body = finalize(stlA["id"])
check("FIXN-A3 gate positive case: finalize succeeds with all "
      "REQUIRED categories landed (destination/terms/parties present) "
      "and the root carries 4250 over (Eq5 root end == derived 4250)",
      status == 200 and body["status"] == "FINALIZED"
      and root_b(rootA) == 4250 and eff_deductions(rootA) == 0,
      f"{status} {str(body)[:200]}")
payA, _ = make_payment(account_id, profile_id, "TXN-FIXN-A1",
                       "2026/12/10", 85000, TENANT_NAME)
attribute(payA, contractA)
allocate(payA, chargeA, 85000)
stlA2 = settle_generate(contractA, M2)
status, body = finalize(stlA2["id"])
check("FIXN-A4 M2: the late receipt backs the charge and the carried "
      "4250 is deducted exactly once; the root is exhausted "
      "(GA-04 M2 regression form)",
      status == 200 and fee_line(stlA2["id"]) == 4250
      and root_b(rootA) == 0 and eff_deductions(rootA) == 4250,
      f"{status} line={fee_line(stlA2['id'])}")

# --- B: L-104 type (paid in M1, attribution unconfirmed at M1) -----
contractB = setup_contract("FIXN-B1", "FIXNB1")
rentB = clone_charge(contractB, 85000, M1, "FIXNB1R")
commonB = clone_charge(contractB, 15000, M1, "FIXNB1C",
                       charge_code="COMMON_FEE")
payRentB, _ = make_payment(account_id, profile_id, "TXN-FIXN-B1",
                           "2026/11/21", 85000, TENANT_NAME)
attribute(payRentB, contractB)  # payment exists; NO allocation yet
payCommonB, _ = make_payment(account_id, profile_id, "TXN-FIXN-B2",
                             "2026/11/22", 15000, TENANT_NAME)
attribute(payCommonB, contractB)
allocate(payCommonB, commonB, 15000)
resB = fee_generate(contractB, M1)
rootB = resB["accrual_id"]
check("FIXN-B0 mixed root accrues (85000+15000) x 5% = 5000",
      resB["amount"] == 5000, str(resB)[:200])
stlB = settle_generate(contractB, M1)
bkB = backing_of(stlB["id"], rootB)
check("FIXN-B1 L-104 type: only the backed common-fee portion is "
      "deducted in M1 (15000 x 5% = 750); the paid-but-unattributed "
      "rent portion 4250 is excluded and stays in the root",
      fee_line(stlB["id"]) == 750 and bkB is not None
      and bkB.get("excluded_fee") == 4250
      and bkB.get("backed_fee_derived") == 750, str(bkB)[:300])
status, body = finalize(stlB["id"])
check("FIXN-B2 after M1 finalize the root carries exactly the "
      "excluded 4250", status == 200 and root_b(rootB) == 4250,
      f"{status}")
allocate(payRentB, rentB, 85000)  # attribution confirmed after M1
stlB2 = settle_generate(contractB, M2)
status, body = finalize(stlB2["id"])
check("FIXN-B3 attribution month reached: M2 settlement deducts the "
      "carried 4250; total EFFECTIVE deductions equal the accrual "
      "5000 with no double deduction",
      status == 200 and fee_line(stlB2["id"]) == 4250
      and root_b(rootB) == 0 and eff_deductions(rootB) == 5000,
      f"{status} line={fee_line(stlB2['id'])}")

# --- C: normal root invariance (control) ----------------------------
contractC = setup_contract("FIXN-C1", "FIXNC1")
rentC = clone_charge(contractC, 85000, M1, "FIXNC1R")
commonC = clone_charge(contractC, 15000, M1, "FIXNC1C",
                       charge_code="COMMON_FEE")
payC, _ = make_payment(account_id, profile_id, "TXN-FIXN-C1",
                       "2026/11/16", 100000, TENANT_NAME)
attribute(payC, contractC)
allocate(payC, rentC, 85000)
allocate(payC, commonC, 15000)
resC = fee_generate(contractC, M1)
rootC = resC["accrual_id"]
stlC = settle_generate(contractC, M1)
bkC = backing_of(stlC["id"], rootC)
status, body = finalize(stlC["id"])
check("FIXN-C1 fully backed root is unchanged by the fix: full 5000 "
      "deducted in M1, excluded 0, root exhausted",
      status == 200 and fee_line(stlC["id"]) == 5000
      and bkC is not None and bkC.get("excluded_fee") == 0
      and root_b(rootC) == 0, f"{status} {str(bkC)[:200]}")

# --- D: cap interaction ----------------------------------------------
contractD = setup_contract("FIXN-D1", "FIXND1")
clone_charge(contractD, 85000, M1, "FIXND1R")
commonD = clone_charge(contractD, 15000, M1, "FIXND1C",
                       charge_code="COMMON_FEE")
payD, _ = make_payment(account_id, profile_id, "TXN-FIXN-D1",
                       "2026/11/18", 15000, TENANT_NAME)
attribute(payD, contractD)
allocate(payD, commonD, 15000)
resD = fee_generate(contractD, M1)
rootD = resD["accrual_id"]
stlD = settle_generate(contractD, M1, fee_choices={str(rootD): 500})
check("FIXN-D1 cap applies AFTER exclusion: amount = min(backed "
      "deductible 750, cap 500) = 500", fee_line(stlD["id"]) == 500,
      str(stlD)[:200])
status, body = finalize(stlD["id"])
check("FIXN-D2 root retains 4500 (excluded 4250 + capped 250)",
      status == 200 and root_b(rootD) == 4500, f"{status}")
contractD2 = setup_contract("FIXN-D2", "FIXND2")
clone_charge(contractD2, 85000, M1, "FIXND2R")
commonD2 = clone_charge(contractD2, 15000, M1, "FIXND2C",
                        charge_code="COMMON_FEE")
payD2, _ = make_payment(account_id, profile_id, "TXN-FIXN-D2",
                        "2026/11/19", 15000, TENANT_NAME)
attribute(payD2, contractD2)
allocate(payD2, commonD2, 15000)
resD2 = fee_generate(contractD2, M1)
rootD2 = resD2["accrual_id"]
stlD2 = settle_generate(contractD2, M1, fee_choices={str(rootD2): 900})
check("FIXN-D3 a cap above the backed deductible does NOT resurrect "
      "the excluded portion: amount = min(750, 900) = 750",
      fee_line(stlD2["id"]) == 750, str(stlD2)[:200])
finalize(stlD2["id"])

# --- E: root-3 type (Eq5 root-level, component A) --------------------
contractE = setup_contract("FIXN-E1", "FIXNE1")
for i in range(22):
    ch = clone_charge(contractE, 85000, M1, f"FIXNE{i:02d}")
    bulk_payment(contractE, 85000, "2026-11-16", f"E{i:02d}",
                 allocate_to=ch)
ch = clone_charge(contractE, 28500, M1, "FIXNE22")
bulk_payment(contractE, 28500, "2026-11-16", "E22", allocate_to=ch)
clone_charge(contractE, 85000, M1, "FIXNEU")  # the unpaid rent
resE = fee_generate(contractE, M1)
rootE = resE["accrual_id"]
exp_accrual_E = 1983500 * 5 // 100
exp_deduct_E = 1898500 * 5 // 100
check("FIXN-E1 root-3 type accrual matches independent derivation "
      f"({exp_accrual_E})", resE["amount"] == exp_accrual_E,
      str(resE)[:200])
stlE = settle_generate(contractE, M1)
status, body = finalize(stlE["id"])
check("FIXN-E2 root-3 type Eq5 root-level deduction matches the "
      f"Verifier derivation ({exp_deduct_E}); the unbacked 4250 stays "
      "in the root",
      status == 200 and fee_line(stlE["id"]) == exp_deduct_E
      and root_b(rootE) == 4250,
      f"{status} line={fee_line(stlE['id'])} exp={exp_deduct_E}")

# --- F: root-4 type (Eq5 root-level, component A) --------------------
contractF = setup_contract("FIXN-F1", "FIXNF1")
for i in range(18):
    ch = clone_charge(contractF, 85000, M1, f"FIXNF{i:02d}")
    bulk_payment(contractF, 85000, "2026-11-16", f"F{i:02d}",
                 allocate_to=ch)
ch = clone_charge(contractF, 54500, M1, "FIXNF18")
bulk_payment(contractF, 54500, "2026-11-16", "F18", allocate_to=ch)
rentF104 = clone_charge(contractF, 85000, M1, "FIXNFU")
payF104 = bulk_payment(contractF, 85000, "2026-11-21", "FU")
resF = fee_generate(contractF, M1)
rootF = resF["accrual_id"]
exp_accrual_F = 1669500 * 5 // 100
exp_deduct_F = 1584500 * 5 // 100
check("FIXN-F1 root-4 type accrual matches independent derivation "
      f"({exp_accrual_F})", resF["amount"] == exp_accrual_F,
      str(resF)[:200])
stlF = settle_generate(contractF, M1)
status, body = finalize(stlF["id"])
check("FIXN-F2 root-4 type Eq5 root-level deduction matches the "
      f"Verifier derivation ({exp_deduct_F}); excluded 4250 carried",
      status == 200 and fee_line(stlF["id"]) == exp_deduct_F
      and root_b(rootF) == 4250,
      f"{status} line={fee_line(stlF['id'])} exp={exp_deduct_F}")
bulk_allocate(payF104, rentF104, 85000, "2026-12-05", "FU")
stlF2 = settle_generate(contractF, M2)
status, body = finalize(stlF2["id"])
check("FIXN-F3 after attribution the carried 4250 is deducted in M2 "
      "and the root is exhausted; total EFFECTIVE == accrual",
      status == 200 and fee_line(stlF2["id"]) == 4250
      and root_b(rootF) == 0
      and eff_deductions(rootF) == exp_accrual_F,
      f"{status} line={fee_line(stlF2['id'])}")

# --- G: WS-C chain -----------------------------------------------------
contractG = setup_contract("FIXN-G1", "FIXNG1")
clone_charge(contractG, 85000, M1, "FIXNG1R")
commonG = clone_charge(contractG, 15000, M1, "FIXNG1C",
                       charge_code="COMMON_FEE")
payG, _ = make_payment(account_id, profile_id, "TXN-FIXN-G1",
                       "2026/11/20", 15000, TENANT_NAME)
attribute(payG, contractG)
allocate(payG, commonG, 15000)
stlG = settle_generate(contractG, M1)  # before any fee accrual: fee=0
status, body = finalize(stlG["id"])
check("FIXN-G1 settlement finalized with fee=0 (WS-C target form)",
      status == 200 and body["status"] == "FINALIZED"
      and int(sql(f"""SELECT management_fee FROM owner_settlements
                      WHERE id={stlG['id']}""")) == 0, f"{status}")
resG = fee_generate(contractG, M1)
rootG = resG["accrual_id"]
status, body = finance.call("POST", MAINT, {})
dedG = sql(f"""SELECT amount FROM management_fee_deductions
               WHERE settlement_id={stlG['id']}
                 AND effective_status='EFFECTIVE' LIMIT 1""")
check("FIXN-G2 WS-C chain: the completion path reuses the same "
      "derivation -- the corrected deduction equals the backed-only "
      "deductible 750 (not the full root 5000), the B guard does not "
      "reject the batch, and the excluded 4250 stays in the root",
      status == 200 and stlG["id"] in body["corrected_settlement_ids"]
      and dedG == "750" and root_b(rootG) == 4250,
      f"{status} {str(body)[:240]} ded={dedG}")

finish()
