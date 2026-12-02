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

"""G1-03 B3 live tests: settlement execution (section 7).

Cutover compatibility matrix (finalize blocked until BOTH domains are
ACTIVATED), EX-20 stale-approval invalidation, FINALIZED write-set
atomicity, SUPPLEMENTARY generation with origin preservation, and the
section 7.4 dual-calculation check reproducing the F03 anchor 68,750.

Runs FIRST among the B3 suites (it needs pristine cutover states).
Stack: g103test (127.0.0.1:18299, DB sb_g103). Exit = failure count.
"""

account_id = make_account(exec1, "B3-STL", "OWNER_FUNDS", "7650011")
profile_id = make_profile()
make_destination()
OWNER_PARTY = int(sql("SELECT owner_party_id FROM management_contracts "
                      f"WHERE id={BASE_CONTRACT}"))

# --- S-01: cutover matrix gates finalization --------------------------------
contract1 = clone_contract("STL-1")
plan1 = make_plan("B3STL1", 1, "0.050000")
set_terms(contract1, plan1, plan_snapshot(plan1, "B3STL1"))
charge1 = clone_charge(contract1, 85000, "2026-11-01", "STL1")
pay1, _ = make_payment(account_id, profile_id, "TXN-B3S-001",
                       "2026/11/16", 85000, TENANT_NAME)
attribute(pay1, contract1)
allocate(pay1, charge1, 85000)

status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract1,
                             "period_month": "2026-11-01"})
check("S01 settlement draft generated (payable 85000, no fee roots yet)",
      status == 201 and body["payable_amount"] == 85000, str(body)[:240])
stl1 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl1}/submit", {})
status, body = exec1.call("POST", f"{G103}/settlements/{stl1}/approve", {})
check("S02 approval by executive (not submitter)", status == 200, str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/{stl1}/finalize", {})
check("S03 finalize blocked while NO domain is ACTIVATED (matrix)",
      status == 422 and any("ACTIVATED" in b for b in blockers_of(body)),
      str(body)[:240])
# activate management_fee only
status, body = finance.call("GET", f"{G103}/cutover")
states = {i["domain"]: i["state"] for i in body["items"]}
check("S04 cutover starts NOT_STARTED on a fresh stack",
      states.get("management_fee") == "NOT_STARTED"
      and states.get("expenses") == "NOT_STARTED", str(states))
for target in ("PREPARING", "READY", "ACTIVATED"):
    payload = {"state": target}
    if target == "ACTIVATED":
        payload["first_month"] = "2026-11-01"
    exec1.call("POST", f"{G103}/cutover/management_fee/state", payload)
status, body = finance.call("POST", f"{G103}/settlements/{stl1}/finalize", {})
check("S05 finalize still blocked with only management_fee ACTIVATED",
      status == 422 and any("expenses" in b for b in blockers_of(body)),
      str(body)[:240])
activate_cutover()
status, body = finance.call("POST", f"{G103}/settlements/{stl1}/finalize", {})
check("S06 finalize succeeds once BOTH domains are ACTIVATED",
      status == 200 and body["status"] == "FINALIZED", str(body)[:240])
check("S07 B5 strict (was: pending-listed, B3/B4 provisional): the "
      "obligation is generated inside the finalize transaction",
      body.get("remittance_obligation_pending") is False
      and sql(f"SELECT COUNT(*) FROM remittance_obligations "
              f"WHERE settlement_id={stl1}") == "1"
      and sql(f"SELECT amount FROM remittance_obligations "
              f"WHERE settlement_id={stl1}") == "85000", str(body)[:200])

# --- S-07B: section 7.2 strict all-or-nothing (B5) ---------------------------
# A contract whose payee has NO active destination: finalize must roll
# back entirely (blockers, settlement stays APPROVED, zero partial
# writes); once the gate fact exists the same finalize succeeds and
# the obligation is really generated in the transaction.
other_party = int(sql("SELECT id FROM parties WHERE id NOT IN "
                      "(SELECT payee_party_id FROM remittance_destinations "
                      "WHERE status='ACTIVE') AND id NOT IN "
                      "(SELECT payee_party_id FROM management_contracts "
                      f"WHERE id={BASE_CONTRACT}) ORDER BY id LIMIT 1"))
contract_b5 = clone_contract("STL-B5", {"payee_party_id": str(other_party)})
plan_b5 = make_plan("B3STLB5", 1, "0.050000")
set_terms(contract_b5, plan_b5, plan_snapshot(plan_b5, "B3STLB5"))
charge_b5 = clone_charge(contract_b5, 40000, "2026-11-01", "STLB5")
pay_b5, _ = make_payment(account_id, profile_id, "TXN-B3S-B5",
                         "2026/11/21", 40000, TENANT_NAME)
attribute(pay_b5, contract_b5)
allocate(pay_b5, charge_b5, 40000)
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract_b5,
                             "period_month": "2026-11-01"})
stl_b5 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl_b5}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl_b5}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{stl_b5}/finalize", {})
check("S07B1 missing destination: finalize returns blockers (422)",
      status == 422 and any("送金義務" in b for b in blockers_of(body)),
      str(body)[:240])
check("S07B2 rollback is total: settlement stays APPROVED, no obligation, "
      "no FINALIZED write-set residue",
      sql(f"SELECT status FROM owner_settlements WHERE id={stl_b5}")
      == "APPROVED"
      and sql(f"SELECT COUNT(*) FROM remittance_obligations "
              f"WHERE settlement_id={stl_b5}") == "0"
      and sql(f"SELECT COUNT(*) FROM settlement_lines l "
              f"JOIN management_fee_deductions d "
              f"ON d.settlement_id=l.settlement_id "
              f"WHERE l.settlement_id={stl_b5} "
              f"AND d.effective_status='EFFECTIVE'") == "0",
      str(body)[:200])
status, body = finance.call("GET", f"{G103}/settlements-obligations-pending")
check("S07B3 diagnostic pending list holds no post-B5 finalized settlement "
      "(the blocked one never finalized)",
      all(item["id"] != stl_b5 for item in body["items"]), str(body)[:200])
make_destination(other_party)
status, body = finance.call("POST", f"{G103}/settlements/{stl_b5}/finalize", {})
check("S07B4 with gate facts present the retry finalizes and the "
      "obligation is really generated (normal path unchanged)",
      status == 200 and body["status"] == "FINALIZED"
      and body.get("remittance_obligation_pending") is False
      and sql(f"SELECT amount FROM remittance_obligations "
              f"WHERE settlement_id={stl_b5}") == "40000", str(body)[:240])

# --- S-08..: EX-20 stale approval -------------------------------------------
contract2 = clone_contract("STL-2")
plan2 = make_plan("B3STL2", 1, "0.050000")
set_terms(contract2, plan2, plan_snapshot(plan2, "B3STL2"))
charge2 = clone_charge(contract2, 60000, "2026-11-01", "STL2")
pay2, _ = make_payment(account_id, profile_id, "TXN-B3S-002",
                       "2026/11/17", 60000, TENANT_NAME)
attribute(pay2, contract2)
alloc2 = allocate(pay2, charge2, 60000)
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract2,
                             "period_month": "2026-11-01"})
stl2 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl2}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl2}/approve", {})
status, body = finance.call("POST", f"{G103}/allocations/{alloc2}/reverse",
                            {"reason": "EX-20 承認後の消込取消"})
check("S08 allocation reversal after approval succeeds", status == 200,
      str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/{stl2}/finalize", {})
check("S09 EX-20: finalize rejected, approval invalidated by source change",
      status == 422 and any("失効" in b for b in blockers_of(body)),
      str(body)[:240])
status, body = finance.call("GET", f"{G103}/settlements/{stl2}")
check("S10 settlement returned to DRAFT with invalidation recorded",
      body["status"] == "DRAFT"
      and "approval_invalidated" in body["calculation_snapshot"],
      str(body)[:240])
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract2,
                             "period_month": "2026-11-01"})
check("S11 regenerated draft reflects the reversal (payable 0)",
      status == 201 and body["payable_amount"] == 0, str(body)[:200])
finance.call("POST", f"{G103}/settlements/{stl2}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl2}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{stl2}/finalize", {})
check("S12 re-approved settlement finalizes", status == 200
      and body["status"] == "FINALIZED", str(body)[:200])

# --- S-13..: FINALIZED write-set atomicity -----------------------------------
contract3 = clone_contract("STL-3")
plan3 = make_plan("B3STL3", 1, "0.050000")
set_terms(contract3, plan3, plan_snapshot(plan3, "B3STL3"))
charge3 = clone_charge(contract3, 85000, "2026-11-01", "STL3")
pay3, _ = make_payment(account_id, profile_id, "TXN-B3S-003",
                       "2026/11/18", 85000, TENANT_NAME)
attribute(pay3, contract3)
allocate(pay3, charge3, 85000)
status, body = finance.call("POST", f"{G103}/management-fees/generate",
                            {"management_contract_id": contract3,
                             "period_month": "2026-11-01"})
root3 = body["results"][0]["accrual_id"]
# deduct the full fee first (R=4250), then a -1250 correction makes
# A-R-W = 3000-4250 < 0 and the difference method generates the credit.
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract3,
                             "period_month": "2026-11-01"})
pre3 = body["id"]
finance.call("POST", f"{G103}/settlements/{pre3}/submit", {})
exec1.call("POST", f"{G103}/settlements/{pre3}/approve", {})
s_pre, b_pre = finance.call("POST", f"{G103}/settlements/{pre3}/finalize", {})
assert s_pre == 200, (s_pre, b_pre)
status, body = finance.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root3, "accrual_kind": "DIFFERENCE", "amount": -1250,
    "tax_amount": 0, "reason": "原子性テスト用の負向更正",
    "idempotency_key": "stl3-corr-1"})
corr3 = body["id"]
exec1.call("POST", f"{G103}/management-fee-corrections/{corr3}/approve", {})
status, body = finance.call("GET", f"{G103}/management-fee-credits")
credit3 = [c for c in body["items"] if c["open_amount"] == 1250][0]
credit3_id = credit3["id"]
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract3, "period_month": "2026-12-01",
    "adjustments": [{"source_kind": "MANAGEMENT_FEE_CREDIT",
                     "source_id": credit3_id, "amount": 1250}]})
check("S13 draft with credit offset line 1250 (Dec: no new collections)",
      status == 201 and any(
          l["line_type"] == "ADJUSTMENT" and l["amount"] == 1250
          for l in body["lines"]), str(body)[:240])
stl3 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl3}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl3}/approve", {})
# Settle the credit through the repayment route AFTER approval.
status, body = finance.call("POST",
                            f"{G103}/management-fee-credits/{credit3_id}/repay",
                            {"amount": 1250, "fund_account_id": account_id,
                             "idempotency_key": "stl3-repay-1"})
repay3 = body["id"]
exec1.call("POST", f"{G103}/management-fee-repayments/{repay3}/approve", {})
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         created_by, updated_by)
        VALUES (1, {account_id}, '2026-11-25', 'OUT', 1250,
                '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
stl_repay_out = int(sql("SELECT MAX(id) FROM bank_transactions "
                        f"WHERE fund_account_id={account_id} "
                        "AND direction='OUT'"))
status, body = finance.call("POST",
                            f"{G103}/management-fee-repayments/{repay3}/confirm",
                            {"evidence_ref": f"banktxn:{stl_repay_out}"})
check("S14 credit fully repaid before finalize", status == 200, str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/{stl3}/finalize", {})
check("S15 finalize now fails (source fact changed after approval)",
      status == 422, str(body)[:200])
check("S16 atomicity: settlement not FINALIZED, no EFFECTIVE deduction, "
      "no OFFSET movement written",
      sql(f"SELECT status FROM owner_settlements WHERE id={stl3}") == "APPROVED"
      and sql(f"""SELECT COUNT(*) FROM management_fee_deductions
                  WHERE settlement_id={stl3} AND effective_status='EFFECTIVE'""") == "0"
      and sql(f"""SELECT COUNT(*) FROM management_fee_credit_movements
                  WHERE credit_id={credit3_id} AND movement_type='OFFSET'""") == "0")

# --- S-17..: SUPPLEMENTARY ----------------------------------------------------
contract4 = clone_contract("STL-4", {"end_date": "'2026-11-30'"})
plan4 = make_plan("B3STL4", 1, "0.050000")
set_terms(contract4, plan4, plan_snapshot(plan4, "B3STL4"))
charge4 = clone_charge(contract4, 50000, "2026-11-01", "STL4")
pay4, _ = make_payment(account_id, profile_id, "TXN-B3S-004",
                       "2026/11/19", 50000, TENANT_NAME)
attribute(pay4, contract4)
allocate(pay4, charge4, 50000)
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract4,
                             "period_month": "2026-11-01"})
check("S17 termination-month draft is FINAL kind",
      status == 201 and body["settlement_kind"] == "FINAL", str(body)[:200])
stl4 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl4}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl4}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{stl4}/finalize", {})
check("S18 FINAL settlement finalizes", status == 200, str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/supplementary", {
    "original_settlement_id": stl4, "accounting_month": "2026-12-01"})
check("S19 SUPPLEMENTARY generated with origin preserved",
      status == 201 and body["settlement_kind"] == "SUPPLEMENTARY"
      and int(body["original_settlement_id"]) == stl4
      and int(body["supplementary_seq"]) == 1
      and str(body["origin_period"])[:10] == "2026-11-01", str(body)[:280])
supp = body["id"]
finance.call("POST", f"{G103}/settlements/{supp}/submit", {})
exec1.call("POST", f"{G103}/settlements/{supp}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{supp}/finalize", {})
check("S20 SUPPLEMENTARY flows through the same finalize path",
      status == 200 and body["status"] == "FINALIZED", str(body)[:200])

# --- S-21..: dual calculation, F03 anchor 68,750 ------------------------------
contract5 = clone_contract("STL-5")
plan5 = make_plan("B3STL5", 1, "0.050000")
set_terms(contract5, plan5, plan_snapshot(plan5, "B3STL5"),
          effective_from="2026-11-01", effective_to="2026-12-01")
charge5 = clone_charge(contract5, 85000, "2026-11-01", "STL5")
pay5, _ = make_payment(account_id, profile_id, "TXN-B3S-005",
                       "2026/11/20", 85000, TENANT_NAME)
attribute(pay5, contract5)
allocate(pay5, charge5, 85000)
finance.call("POST", f"{G103}/management-fees/generate",
             {"management_contract_id": contract5, "period_month": "2026-11-01"})
wo_template = sql("SELECT id FROM work_orders ORDER BY id LIMIT 1")
wo_id = clone_row("work_orders", int(wo_template), {
    "work_order_code": "'B3-WO-STL5'",
    "management_contract_id": str(contract5), "status": "'COST_CONFIRMED'",
    "cost_bearer": "'OWNER'", "actual_amount": "12000",
    "cost_confirmed_at": "'2026-11-15 10:00:00'"},
    f"management_contract_id={contract5} AND actual_amount=12000")
insp_template = sql("SELECT id FROM inspections ORDER BY id LIMIT 1")
clone_row("inspections", int(insp_template), {"work_order_id": str(wo_id)},
          f"work_order_id={wo_id}")
# new-model advance: company pays the 12,000 repair advance
company_account = make_account(exec1, "B3-STL-CO", "COMPANY_FUNDS", "7650012")
seed_ledger(company_account, contract5, "COMPANY_FUNDS", 100000, "STL5-SEED")
status, body = finance.call("POST", f"{G103}/expenses", {
    "management_contract_id": contract5, "source_type": "MANUAL",
    "source_reference": "B3-STL5-REPAIR", "description": "修繕立替 12,000",
    "amount": 12000, "tax_amount": 0})
item5 = body["id"]
status, body = finance.call("POST", f"{G103}/expenses/{item5}/liabilities",
                            {"liabilities": [{"cost_bearer_type": "OWNER",
                                              "amount": 12000, "tax_amount": 0}]})
liab5 = body["liability_ids"][0]
finance.call("POST", f"{G103}/expenses/{item5}/confirm", {})
payee5 = int(sql("SELECT id FROM parties ORDER BY id LIMIT 1"))
status, body = finance.call("POST", f"{G103}/payment-instructions", {
    "instruction_code": "B3-STL5-INS", "payee_party_id": payee5,
    "payer_fund_source": "COMPANY_FUNDS", "fund_account_id": company_account,
    "scheduled_date": "2026-11-25", "idempotency_key": "stl5-ins-1",
    "lines": [{"liability_id": liab5, "amount": 12000,
               "fund_source_kind": "FRESH_FUNDS"}]})
ins5 = body["id"]
finance.call("POST", f"{G103}/payment-instructions/{ins5}/submit", {})
exec1.call("POST", f"{G103}/payment-instructions/{ins5}/approve", {})
line5 = body["lines"][0]["id"] if "lines" in body else int(sql(
    f"SELECT id FROM expense_payment_instruction_lines WHERE instruction_id={ins5}"))
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         created_by, updated_by)
        VALUES (1, {company_account}, '2026-11-25', 'OUT', 12000,
                '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
stl5_out = int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={company_account} "
                   "AND direction='OUT'"))
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins5}/lines/{line5}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": f"banktxn:{stl5_out}"})
check("S21 company advance payment executed (D becomes 12000)",
      status == 201 and body["quantities"]["D_advance"] == 12000,
      str(body)[:240])
status, body = finance.call(
    "GET", f"{G103}/settlements-dual-check?management_contract_id={contract5}"
           "&period_month=2026-11-01")
check("S22 dual check: new model reproduces the F03 anchor 68,750",
      status == 200 and body["new_model"]["payable"] == 68750
      and body["legacy_f03"]["payable"] == 68750
      and body["difference"] == 0 and body["match"] is True,
      str(body)[:300])

finish()
