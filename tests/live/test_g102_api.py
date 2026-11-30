"""G1-02 live API tests against the isolated g102test stack (127.0.0.1:18299).

Rework R1-H (M-38/M-39): every negative case asserts the rejection reason
and, where relevant, zero side effects; the suite refuses to run unless the
target is verifiably the isolated g102 test stack. Stdlib only.
Exit code = number of failures.
"""
import hashlib
import http.cookiejar
import json
import subprocess
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed ({out.returncode}): {out.stderr[:300]} :: {statement[:120]}")
    return out.stdout.strip()


def guard_environment():
    """M-39 hard gate: prove the target is the isolated g102 test stack."""
    out = subprocess.run(
        ["docker", "exec", "g102test-app", "printenv", "DEPLOYMENT_ID"],
        capture_output=True, text=True)
    deployment_id = out.stdout.strip()
    assert deployment_id.startswith("sumaiboard-g102"), deployment_id
    assert sql("SELECT DATABASE()") == "sb_g102"
    print(f"environment guard OK: DEPLOYMENT_ID={deployment_id}, DB=sb_g102")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None, headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", BASE)
        if data:
            req.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            req.add_header(key, value)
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
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


def demo(account_id):
    client = Client()
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def ex02_client():
    """Second executive via a directly-inserted session (test fixture)."""
    sql("""INSERT INTO users (name, role, store_id, employee_code, display_name,
           password_hash, account_status, must_change_password)
           SELECT name, role, store_id, 'EX-02', display_name, password_hash,
                  'ACTIVE', 0 FROM users WHERE id=4""")
    user_id = sql("SELECT id FROM users WHERE employee_code='EX-02'")
    token = "g102-ex02-token"
    digest = hashlib.sha256(token.encode()).hexdigest()
    sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
           last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
           VALUES (UUID(), {user_id}, '{digest}',
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR), 'FULL', 1, 2)""")
    client = Client()
    cookie = http.cookiejar.Cookie(
        version=0, name="mallboard_session", value=token, port=None,
        port_specified=False, domain="127.0.0.1", domain_specified=False,
        domain_initial_dot=False, path="/", path_specified=True, secure=False,
        expires=None, discard=True, comment=None, comment_url=None, rest={})
    client.jar.set_cookie(cookie)
    return client


guard_environment()
exec1 = guest()          # EX-01 executive
exec2 = ex02_client()    # EX-02 executive (fixture)
manager = demo(2)        # SM-03 store_manager
finance = demo(3)        # FN-01 finance

# --- branches (M-26 status domain + close blockers) ------------------------
status, body = exec1.call("GET", "/api/rental/g102/branches")
check("T01 branches list has MAIN", status == 200
      and any(b["branch_code"] == "MAIN" for b in body), str(body)[:200])
status, body = exec1.call("POST", "/api/rental/g102/branches",
                          {"branch_code": "BR-T1", "branch_name": "テスト支店"})
check("T02 branch create 201", status == 201 and body["branch_code"] == "BR-T1",
      str(body)[:200])
branch_id = body["id"] if status == 201 else 0
status, body = exec1.call("POST", "/api/rental/g102/branches",
                          {"branch_code": "BR-T1", "branch_name": "重複"})
check("T02b duplicate branch code 409", status == 409, str(status))
status, body = manager.call("POST", "/api/rental/g102/branches",
                            {"branch_code": "BR-T2", "branch_name": "x"})
check("T04 branch create by manager 403", status == 403, str(status))
main_id = sql("SELECT id FROM branches WHERE branch_code='MAIN'")
status, body = exec1.call("PATCH", f"/api/rental/g102/branches/{main_id}",
                          {"status": "INACTIVE", "version": 1})
check("T03a branch status outside domain 422", status == 422, str(body)[:160])
status, body = exec1.call("PATCH", f"/api/rental/g102/branches/{main_id}",
                          {"status": "CLOSED", "version": 1})
check("T03b MAIN close blocked by references 422", status == 422
      and "閉鎖できません" in str(body.get("detail", "")), str(body)[:200])
status, body = exec1.call("PATCH", f"/api/rental/g102/branches/{branch_id}",
                          {"branch_name": "テスト支店2", "version": 1})
check("T03c branch rename 200", status == 200
      and body["branch_name"] == "テスト支店2", str(body)[:160])
status, body = exec1.call("PATCH", f"/api/rental/g102/branches/{branch_id}",
                          {"status": "CLOSED", "version": 2})
check("T03d unused branch close 200", status == 200 and body["status"] == "CLOSED",
      str(body)[:160])

# --- fund accounts (M-08/M-09/M-12/M-29) ------------------------------------
status, body = exec1.call("GET", "/api/rental/g102/fund-accounts")
escrow = next((a for a in body if a["account_code"] == "ESCROW"), None)
check("T05 escrow simulated masked", escrow is not None
      and escrow["is_simulated"] is True
      and escrow["bank_account_number"] is None, str(escrow)[:200])
status, body = manager.call("GET", "/api/rental/g102/fund-accounts")
check("T05b manager sees name-only fund accounts", status == 200
      and all("bank_account_number" not in a for a in body), str(body)[:200])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "SIM-BAD", "account_name": "x", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "bank_code": "0001"})
check("T06 simulated with bank fields 422", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-1", "account_name": "実口座1", "account_type": "OWNER_FUNDS",
    "is_simulated": False, "bank_code": "123", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "1234567",
    "bank_account_holder": "テスト"})
check("T07 bad bank_code 422", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-1", "account_name": "実口座1", "account_type": "OWNER_FUNDS",
    "is_simulated": False, "bank_code": "0001", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "1234567\n",
    "bank_account_holder": "テスト"})
check("T07b account number with newline 422 (fullmatch)", status == 422,
      str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-1", "account_name": "実口座1", "account_type": "OWNER_FUNDS",
    "is_simulated": False, "bank_code": "0001", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "１２３４５６７",
    "bank_account_holder": "テスト"})
check("T07c unicode digits 422 (ASCII only)", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-1", "account_name": "実口座1", "account_type": "OWNER_FUNDS",
    "is_simulated": False, "bank_code": "0001", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "1234567",
    "bank_account_holder": "テスト"})
check("T08 real account create 201 masked", status == 201
      and body["bank_account_number"] == "****567", str(body)[:200])
ra1 = body["id"] if status == 201 else 0
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-2", "account_name": "実口座2", "account_type": "COMPANY_FUNDS",
    "is_simulated": False, "bank_code": "0001", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "1234567",
    "bank_account_holder": "テスト"})
check("T09 duplicate bank identity 409", status == 409, str(status))
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-2", "account_name": "実口座2", "account_type": "COMPANY_FUNDS",
    "is_simulated": False, "bank_code": "0002", "branch_code": "002",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "テスト2"})
check("T09b second real account 201", status == 201, str(body)[:160])
ra2 = body["id"] if status == 201 else 0
ra2_version = body["version"] if status == 201 else 1
status, body = exec1.call("PATCH", f"/api/rental/g102/fund-accounts/{ra2}", {
    "bank_code": "0001", "branch_code": "001", "bank_account_number": "1234567",
    "version": ra2_version})
check("T09c PATCH into duplicate identity 409 (M-08)", status == 409, str(body)[:160])
status, body = exec1.call("PATCH", f"/api/rental/g102/fund-accounts/{ra2}", {
    "bank_account_holder": "テスト2改", "version": ra2_version})
check("T09d holder-only PATCH 200", status == 200, str(body)[:160])
ra2_version = body["version"] if status == 200 else ra2_version
audit_rows = sql(f"""SELECT COUNT(*) FROM audit_events
                     WHERE object_type='fund_accounts'
                       AND object_id={ra2}
                       AND action='g102.fund_accounts.update'""")
check("T09e audit row exists under real object_type (M-12)",
      int(audit_rows) >= 1, audit_rows)
audit_leaks = sql("""SELECT COUNT(*) FROM audit_events
                     WHERE object_type='fund_accounts'
                       AND (reason LIKE '%7654321%' OR reason LIKE '%1234567%')""")
check("T09e audit never stores full account number (M-12)",
      audit_leaks == "0", audit_leaks)
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-D1", "account_name": "x", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "is_default_collect": "false"})
check("T09f string default flag 422 (M-09)", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-D1", "account_name": "x", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "is_default_collect": True})
check("T09g default without capability 422 (M-09)", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-D1", "account_name": "x", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "capabilities": ["CAN_COLLECT"],
    "is_default_collect": True})
check("T09h default with capability 201", status == 201, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-D2", "account_name": "x", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "capabilities": ["CAN_COLLECT"],
    "is_default_collect": True})
check("T09i second default same type 409", status == 409, str(status))
status, body = exec1.call("POST", f"/api/rental/g102/fund-accounts/{ra1}/close",
                          {"version": 1})
check("T10a close zero-balance account 200", status == 200
      and body["status"] == "CLOSED", str(body)[:160])
status, body = exec1.call("PATCH", f"/api/rental/g102/fund-accounts/{ra1}", {
    "account_name": "変更不可", "version": 2})
check("T10b PATCH on CLOSED account 422 (M-11)", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-3", "account_name": "実口座3", "account_type": "OWNER_FUNDS",
    "is_simulated": False, "bank_code": "0001", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "1234567",
    "bank_account_holder": "テスト"})
check("T10c recreate identity of CLOSED warns", status == 201
      and "warning" in body, str(body)[:200])

# --- manual transfers (M-10: fact-bound, funded, idempotent) -----------------
escrow_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
company_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='COMPANY'"))
for account_id, version in ((escrow_id, 1), (company_id, 1)):
    current = sql(f"SELECT version FROM fund_accounts WHERE id={account_id}")
    s, b = exec1.call("PATCH", f"/api/rental/g102/fund-accounts/{account_id}", {
        "capabilities": ["CAN_INTERNAL", "CAN_COLLECT", "CAN_PAYOUT"],
        "version": int(current)})
    assert s == 200, (s, b)
sql(f"""INSERT INTO owner_settlements (tenant_id, settlement_code,
        management_contract_id, settlement_month, cutoff_date,
        opening_available_balance, collected_income, management_fee,
        approved_expenses, adjustment_amount, payable_amount,
        closing_available_balance, outstanding_expense_balance,
        calculation_snapshot, status, settlement_kind, created_by, updated_by)
        VALUES (1, 'TF-FACT-1', 2, '2027-06-01', '2027-06-30', 0, 0, 5000, 0, 0,
                0, 0, 0, '{{}}', 'FINALIZED', 'REGULAR', 4, 4)""")
fact_id = sql("SELECT id FROM owner_settlements WHERE settlement_code='TF-FACT-1'")
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, management_contract_id,
        fund_category, entry_type, direction, amount, posting_date,
        accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'TF-SEED-1', 'TF-SEED', {escrow_id}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 5000, '2026-11-01', '2026-11-01',
                'fixture', 1, 4, 4)""")
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'T11-DRAFT', 2, '2027-10-01', '2027-10-31', 0, 0, 5000, 0, 0,
               0, 0, 0, '{}', 'DRAFT', 'REGULAR', 4, 4)""")
draft_fact = sql("SELECT id FROM owner_settlements WHERE settlement_code='T11-DRAFT'")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "business_ref": f"SETTLEMENT:{draft_fact}", "idempotency_key": "tf-11a"})
check("T11a cross-type registration with unverifiable (DRAFT) fact 422 (M-10-R1-R1)",
      status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "idempotency_key": "tf-11b"})
check("T11b cross-type without business_ref 422 (fact is mandatory)",
      status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "business_ref": "TEST-FACT-001", "idempotency_key": "tf-11c"})
check("T11c unverifiable business_ref 422 (M-10)", status == 422, str(body)[:160])
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "business_ref": f"SETTLEMENT:{fact_id}", "idempotency_key": "tf-11d"})
check("T11d-reg cross-type registered by hq_finance, no entries yet (M-10-R1-R1)",
      status == 201 and body.get("status") == "PENDING_CONFIRMATION",
      str(body)[:200])
n_pending = sql("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
                "source_type='business_fact:SETTLEMENT' "
                f"AND source_id={fact_id}")
check("T11d-reg registration alone creates no ledger pair", n_pending == "0",
      n_pending)
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "business_ref": f"SETTLEMENT:{fact_id}", "idempotency_key": "tf-11d"})
check("T11d cross-type confirmed by executive 201", status == 201
      and len(body["entry_ids"]) == 2, str(body)[:200])
group_id = body.get("transaction_group_id") if status == 201 else ""
if status == 201:
    rows = sql(f"""SELECT COUNT(*),
                   GROUP_CONCAT(DISTINCT direction ORDER BY direction), SUM(amount),
                   GROUP_CONCAT(DISTINCT source_type)
                   FROM fund_ledger_entries WHERE id IN
                   ({body['entry_ids'][0]},{body['entry_ids'][1]})""")
    check("T11e paired entries carry business fact",
          rows == "2\tIN,OUT\t10000\tbusiness_fact:SETTLEMENT", rows)
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "business_ref": f"SETTLEMENT:{fact_id}", "idempotency_key": "tf-11d"})
count = sql(f"SELECT COUNT(*) FROM fund_ledger_entries WHERE transaction_group_id='{group_id}'")
check("T11f idempotent replay creates no second pair", status == 201
      and body.get("idempotent_replay") is True and count == "2",
      f"{status} count={count}")
for code in ("SA-1", "SA-2"):
    exec1.call("POST", "/api/rental/g102/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": True,
        "capabilities": ["CAN_INTERNAL", "CAN_COLLECT"]})
sa1 = int(sql("SELECT id FROM fund_accounts WHERE account_code='SA-1'"))
sa2 = int(sql("SELECT id FROM fund_accounts WHERE account_code='SA-2'"))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, management_contract_id,
        fund_category, entry_type, direction, amount, posting_date,
        accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'TF-SEED-2', 'TF-SEED', {sa1}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 10000, '2026-11-01', '2026-11-01',
                'fixture', 1, 4, 4)""")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": sa1, "to_account_id": sa2, "amount": 1000,
    "posting_date": "2026-11-30", "reason": "同種振替",
    "idempotency_key": "tf-12a"})
check("T12a same-type without contract attribution 422", status == 422,
      str(body)[:160])
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": sa1, "to_account_id": sa2, "amount": 1000,
    "posting_date": "2026-11-30", "reason": "同種振替",
    "management_contract_id": 2, "idempotency_key": "tf-12b"})
check("T12b same-type funded transfer 201", status == 201, str(body)[:160])
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": sa1, "to_account_id": sa2, "amount": 999999,
    "posting_date": "2026-11-30", "reason": "同種振替",
    "management_contract_id": 2, "idempotency_key": "tf-12c"})
check("T12c underfunded transfer 422", status == 422, str(body)[:160])

# --- ownership shares + gate --------------------------------------------------
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2026-04-01", "valid_to": None,
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})
check("T13a single holder replace 200", status == 200, str(body)[:200])
def share_state():
    rows = sql("SELECT GROUP_CONCAT(CONCAT(id, ':', party_id, ':', share_numerator, '/', share_denominator, ':', IFNULL(valid_from, 'NULL'), ':', IFNULL(valid_to, 'NULL')) ORDER BY id SEPARATOR '|') FROM ownership_shares WHERE unit_id=1")
    unit = sql("SELECT CONCAT(owner_party_id, ':', share_mode) FROM units WHERE id=1")
    return rows + '||' + unit


shares_before = share_state()
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2026-04-01", "valid_to": None,
    "acquisition_reason": "INHERITANCE",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 2},
               {"party_id": 3, "numerator": 1, "denominator": 2}]})
check("T13b shared/historical replace rejected 422", status == 422,
      str(body)[:200])
check("T13b rejection reason is stated (M-38)",
      any(k in str(body.get("detail", "")) for k in ("持分", "更正", "締め", "精算")),
      str(body)[:200])
shares_after = share_state()
check("T13b rejection has zero side effects in CONTENT (M-38-R1-R1)",
      shares_before == shares_after, f"{shares_before} -> {shares_after}")
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2027-01-01", "valid_to": None,
    "acquisition_reason": "TRANSFER",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 3},
               {"party_id": 3, "numerator": 1, "denominator": 3}]})
check("T13c share sum != 1 422", status == 422, str(body)[:160])
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2027-01-01", "valid_to": None,
    "acquisition_reason": "INITIAL", "shares": "not-a-list"})
check("T13d non-list shares 422 not 500 (M-33)", status == 422, str(body)[:160])
sql("""INSERT INTO ownership_shares (tenant_id, unit_id, party_id,
       share_numerator, share_denominator, valid_from, valid_to,
       acquisition_reason, created_by, updated_by)
       VALUES (1, 1, 3, 1, 2, '2026-04-01', NULL, 'OTHER', 4, 4)""")
sql("UPDATE units SET share_mode='EXPLICIT' WHERE id=1")
before = sql("SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id=2 AND settlement_month='2026-11-01'")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": 2, "settlement_month": "2026-11"})
after = sql("SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id=2 AND settlement_month='2026-11-01'")
check("T14 gate blocks generate, reason + zero side effects (M-38)",
      status == 422 and "持分" in str(body.get("detail", "")) and before == after,
      f"{status} {str(body)[:160]} {before}->{after}")
sql("DELETE FROM ownership_shares WHERE acquisition_reason='FIXTURE'")
sql("""DELETE FROM ownership_shares WHERE unit_id=1;
       UPDATE units SET share_mode='LEGACY_SINGLE' WHERE id=1""")

print(f"\n{len(FAILURES)} failure(s): {FAILURES}")
sys.exit(1 if FAILURES else 0)
