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

"""FIX-L WS-E live suite: rental-side eligible_month attribution
(P2-2, FIX-K WS-2 form (a) twin). A payment RECEIVED in October for an
October service charge, ALLOCATED in November (execution date =
posting day): the baseline rental formula attributed eligibility to
the allocation month (November); the corrected formula attributes it
to the received_date month (October), without rewriting
allocation_date. First settlement of the contract is November, so the
source is captured in both forms -- the discriminator is the
attribution month recorded on the INCOME line (source_month /
rule_snapshot.eligible_month) and the collected month attribution.
Stack: g103test (rental routes, cutover NOT activated)."""

# NOTE: cutover is intentionally NOT activated in this suite -- the
# rental settlement path is the pre-cutover path under test.
contractE = clone_contract("FIXLE-1")
planE = make_plan("FIXLE1", 1, "0.050000")
set_terms(contractE, planE, plan_snapshot(planE, "FIXLE1"))
chargeE = clone_charge(contractE, 85000, "2026-10-01", "FIXLE1")
escrow = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
sql(f"""INSERT INTO payments (tenant_id, payment_code, fund_account_id,
        received_date, amount, payer_name, payer_party_id, payment_source,
        status, management_contract_id, idempotency_key,
        created_by, updated_by)
        VALUES (1, 'FIXLE-PAY-1', {escrow}, '2026-10-20', 85000,
                'FIXLE PAYER', NULL, 'TENANT', 'ALLOCATED', {contractE},
                'FIXLE-PAY-1', 4, 4)""")
payE = int(sql("SELECT id FROM payments WHERE payment_code='FIXLE-PAY-1'"))
sql(f"""INSERT INTO payment_allocations (tenant_id, payment_id, charge_id,
        amount, allocation_date, allocated_by, idempotency_key,
        created_by, updated_by)
        VALUES (1, {payE}, {chargeE}, 85000, '2026-11-30', 4,
                'FIXLE-ALLOC-1', 4, 4)""")
allocE = int(sql(f"SELECT id FROM payment_allocations WHERE payment_id={payE}"))
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'FIXLE-LED-1', 'FIXLE-LED-1', {escrow}, {contractE},
                'OWNER_RENT', 'ALLOCATION', 'IN', 85000, '2026-11-30',
                '2026-11-01', 'payment_allocation', {allocE}, 4, 4)""")
status, body = finance.call("POST", "/api/rental/settlements/generate",
                            {"management_contract_id": contractE,
                             "settlement_month": "2026-11"})
check("FIXLE-01 rental settlement generates and captures the "
      "cross-month allocation (collected 85000)",
      status == 201 and body.get("collected_income") == 85000,
      f"{status} {str(body)[:240]}")
lines = body.get("lines") or []
income = [l for l in lines if l.get("line_type") == "INCOME"]
_stl_e = int(sql(f"""SELECT id FROM owner_settlements
                      WHERE management_contract_id={contractE}
                      ORDER BY id DESC LIMIT 1"""))
_elig = sql(f"""SELECT JSON_UNQUOTE(JSON_EXTRACT(rule_snapshot,
                 '$.eligible_month')) FROM settlement_lines
                 WHERE settlement_id={_stl_e}
                   AND line_type='INCOME' LIMIT 1""")
check("FIXLE-02 eligibility is attributed to the RECEIVED month "
      "(2026-10), not the allocation/execution month (2026-11): "
      "baseline red form records eligible_month 2026-11-01 in the "
      "line rule_snapshot",
      _elig == "2026-10-01", f"eligible_month={_elig}")
check("FIXLE-03 allocation_date itself is NOT rewritten (history "
      "untouched): still the execution date 2026-11-30",
      sql(f"SELECT allocation_date FROM payment_allocations WHERE id={allocE}")
      == "2026-11-30")

finish()
