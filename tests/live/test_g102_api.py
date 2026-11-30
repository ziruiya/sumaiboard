"""G1-02 live API tests against the isolated g102test stack (127.0.0.1:18299).
Stdlib only. Each check prints PASS/FAIL; exit code = number of failures."""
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


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    return out.stdout.strip()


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


exec1 = guest()          # EX-01 executive
exec2 = ex02_client()    # EX-02 executive (fixture)
manager = demo(2)        # SM-03 store_manager
finance = demo(3)        # FN-01 finance

# --- branches -------------------------------------------------------------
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
check("T03 MAIN inactivate 422", status == 422, str(body)[:160])
status, body = exec1.call("PATCH", f"/api/rental/g102/branches/{branch_id}",
                          {"branch_name": "テスト支店2", "version": 1})
check("T03b branch rename 200", status == 200
      and body["branch_name"] == "テスト支店2", str(body)[:160])

# --- fund accounts ----------------------------------------------------------
status, body = exec1.call("GET", "/api/rental/g102/fund-accounts")
escrow = next((a for a in body if a["account_code"] == "ESCROW"), None)
check("T05 escrow simulated masked", escrow is not None
      and escrow["is_simulated"] is True
      and escrow["bank_account_number"] is None, str(escrow)[:200])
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
status, body = exec1.call("POST", f"/api/rental/g102/fund-accounts/{ra1}/close",
                          {"version": 1})
check("T10a close zero-balance account 200", status == 200
      and body["status"] == "CLOSED", str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "RA-3", "account_name": "実口座3", "account_type": "OWNER_FUNDS",
    "is_simulated": False, "bank_code": "0001", "branch_code": "001",
    "bank_account_type": "ORDINARY", "bank_account_number": "1234567",
    "bank_account_holder": "テスト"})
check("T10b recreate identity of CLOSED warns", status == 201
      and "warning" in body, str(body)[:200])

# --- manual transfers -------------------------------------------------------
escrow_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
company_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='COMPANY'"))
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替"})
check("T11a cross-type by finance 403", status == 403, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替"})
check("T11b cross-type exec without business_ref 422", status == 422,
      str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 5000,
    "posting_date": "2026-11-30", "reason": "テスト振替",
    "business_ref": "TEST-FACT-001"})
check("T11c cross-type exec with ref 201", status == 201
      and len(body["entry_ids"]) == 2, str(body)[:200])
if status == 201:
    rows = sql(f"""SELECT COUNT(DISTINCT transaction_group_id),
                   GROUP_CONCAT(direction ORDER BY direction), SUM(amount)
                   FROM fund_ledger_entries WHERE id IN
                   ({body['entry_ids'][0]},{body['entry_ids'][1]})""")
    check("T11d paired entries one group", rows.startswith("1\t")
          and "IN,OUT" in rows and rows.endswith("10000"), rows)
for code in ("SA-1", "SA-2"):
    exec1.call("POST", "/api/rental/g102/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": True})
sa1 = int(sql("SELECT id FROM fund_accounts WHERE account_code='SA-1'"))
sa2 = int(sql("SELECT id FROM fund_accounts WHERE account_code='SA-2'"))
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": sa1, "to_account_id": sa2, "amount": 1000,
    "posting_date": "2026-11-30", "reason": "同種振替"})
check("T12 same-type transfer by finance 201", status == 201, str(body)[:160])

# --- ownership shares + gate --------------------------------------------------
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2026-04-01", "valid_to": None,
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})
check("T13a single holder replace 200", status == 200, str(body)[:200])
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2026-04-01", "valid_to": None,
    "acquisition_reason": "INHERITANCE",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 2},
               {"party_id": 3, "numerator": 1, "denominator": 2}]})
check("T13b shared period over ACTIVE contract 422", status == 422,
      str(body)[:200])
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2027-01-01", "valid_to": None,
    "acquisition_reason": "SALE",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 3},
               {"party_id": 3, "numerator": 1, "denominator": 3}]})
check("T13c share sum != 1 422", status == 422, str(body)[:160])

# gate on settlement generate (shares forced via SQL fixture)
sql("""INSERT INTO ownership_shares (tenant_id, unit_id, party_id,
       share_numerator, share_denominator, valid_from, valid_to,
       acquisition_reason, created_by, updated_by)
       VALUES (1, 1, 3, 1, 2, '2026-04-01', NULL, 'FIXTURE', 4, 4)""")
sql("UPDATE units SET share_mode='EXPLICIT' WHERE id=1")
status, body = finance.call("POST", "/api/rental/settlements", {
    "management_contract_id": 2, "settlement_month": "2026-11"})
check("T14 settlement generate blocked by share gate 422", status == 422,
      str(body)[:200])
sql("DELETE FROM ownership_shares WHERE acquisition_reason='FIXTURE'")
sql("""DELETE FROM ownership_shares WHERE unit_id=1;
       UPDATE units SET share_mode='LEGACY_SINGLE' WHERE id=1""")

# --- amendments ---------------------------------------------------------------
status, body = manager.call(
    "POST", "/api/rental/g102/management-contracts/2/amendments", {
        "change_type": "TERMS", "changes": {"remittance_day": 15},
        "reason": "テスト変更", "effective_date": "2026-12-01"})
check("T15a amendment create 201 PENDING", status == 201
      and body["approval_status"] == "PENDING", str(body)[:200])
amendment_id = body["id"] if status == 201 else 0
status, body = manager.call(
    "POST", "/api/rental/g102/management-contracts/2/amendments", {
        "change_type": "TERMS", "changes": {"owner_party_id": 5},
        "reason": "x", "effective_date": "2026-12-01"})
check("T15b owner change hard reject 422", status == 422, str(body)[:160])
status, body = manager.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{amendment_id}/confirm",
    {})
check("T15c confirm by creator 422", status == 422, str(body)[:160])
status, body = exec1.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{amendment_id}/confirm",
    {})
check("T15d confirm by other executive 200", status == 200
      and body["approval_status"] == "APPROVED", str(body)[:200])
versions = sql("""SELECT COUNT(*), MAX(terms_version) FROM contract_terms_versions
                  WHERE contract_id=2""")
check("T15e terms V2 generated", versions == "2\t2", versions)
status, body = exec1.call(
    "GET", "/api/rental/g102/management-contracts/2/terms-versions")
check("T15f terms versions list", status == 200 and len(body) == 2,
      str(body)[:120])

# --- remittance destinations --------------------------------------------------
status, body = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": 2, "bank_code": "0009", "branch_code": "002",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "オーナー", "effective_from": "2026-12-01"})
check("T16a destination create PENDING_CONFIRMATION", status == 201
      and body["status"] == "PENDING_CONFIRMATION"
      and body["bank_account_number"] == "****321", str(body)[:200])
dest_id = body["id"] if status == 201 else 0
status, body = finance.call(
    "POST", f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
    {"version": 1})
check("T16b confirm by finance 403", status == 403, str(status))
status, body = exec1.call(
    "POST", f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
    {"version": 1})
check("T16c confirm by executive 200 ACTIVE", status == 200
      and body["status"] == "ACTIVE", str(body)[:160])

# --- migration batches ----------------------------------------------------------
status, body = exec1.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-T1", "migration_kind": "OPENING_BALANCE",
    "source_description": "テスト移行", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 1000}})
check("T17a batch create DRAFT", status == 201
      and body["status"] == "DRAFT", str(body)[:160])
batch_id = body["id"] if status == 201 else 0
item = {"source_system": "LEGACY", "source_namespace": "deposits",
        "source_record_key": "D-001", "object_category": "DEPOSIT",
        "source_amount": 1000}
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/items", item)
check("T17b root item add 201", status == 201
      and body["item_role"] == "ROOT", str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-T2", "migration_kind": "OPENING_BALANCE",
    "source_description": "x", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {}})
batch2 = body["id"] if status == 201 else 0
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch2}/items", item)
check("T17c duplicate ROOT identity across batches 409", status == 409,
      str(status))
for action, expect in (("validate", 200), ("post", 200)):
    status, body = exec1.call(
        "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
        {"action": action})
    check(f"T17d batch {action} {expect}", status == expect, str(body)[:160])
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "reconcile"})
check("T17e reconcile by poster 422", status == 422, str(body)[:160])
status, body = exec2.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "reconcile"})
check("T17f reconcile by second executive 200", status == 200
      and body["status"] == "RECONCILED", str(body)[:160])

# --- files + links --------------------------------------------------------------
sha = "a" * 64
status, body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/file-1.pdf", "original_name": "file-1.pdf",
    "mime_type": "application/pdf", "size_bytes": 1234, "sha256": sha})
check("T18a file register 201", status == 201, str(body)[:160])
file_id = body["id"] if status == 201 else 0
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "management_contract", "entity_id": 2,
    "link_role": "EVIDENCE"})
check("T18b link create 201", status == 201, str(body)[:160])
link_id = body["id"] if status == 201 else 0
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "not_a_thing", "entity_id": 2, "link_role": "EVIDENCE"})
check("T18c unregistered entity_type 422", status == 422, str(body)[:160])
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "management_contract", "entity_id": 2,
    "link_role": "CONFIRMED_FACT"})
fact_link = body["id"] if status == 201 else 0
status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{fact_link}")
check("T18d confirmed-fact unlink 422", status == 422, str(body)[:160])
status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{link_id}")
check("T18e normal unlink 200", status == 200, str(body)[:120])

# --- contract-month dispositions --------------------------------------------------
status, body = manager.call(
    "POST", "/api/rental/g102/contract-month-dispositions", {
        "management_contract_id": 2, "period_month": "2026-11-01",
        "result": "SKIPPED", "reason": "対象月事実あり"})
check("T19a SKIPPED with facts in month 422", status == 422, str(body)[:160])
status, body = manager.call(
    "POST", "/api/rental/g102/contract-month-dispositions", {
        "management_contract_id": 2, "period_month": "2030-01-01",
        "result": "SKIPPED", "reason": "空月"})
check("T19b SKIPPED empty month 201 REGISTERED", status == 201
      and body["status"] == "REGISTERED", str(body)[:200])
disp_id = body["id"] if status == 201 else 0
status, body = manager.call(
    "POST", f"/api/rental/g102/contract-month-dispositions/{disp_id}/confirm",
    {"version": 1})
check("T19c confirm by registrar 422", status == 422, str(body)[:160])
status, body = exec1.call(
    "POST", f"/api/rental/g102/contract-month-dispositions/{disp_id}/confirm",
    {"version": 1})
check("T19d confirm by executive 200 CONFIRMED", status == 200
      and body["status"] == "CONFIRMED", str(body)[:160])
status, body = manager.call(
    "POST", "/api/rental/g102/contract-month-dispositions", {
        "management_contract_id": 2, "period_month": "2030-01-01",
        "result": "SKIPPED", "reason": "二重登録"})
disp2 = body["id"] if status == 201 else 0
status, body = exec1.call(
    "POST", f"/api/rental/g102/contract-month-dispositions/{disp2}/confirm",
    {"version": 1})
check("T19e second CONFIRMED same month 409", status == 409, str(status))

# --- recalc endpoints --------------------------------------------------------------
status, body = finance.call(
    "GET", "/api/rental/g102/recalc/management-fee"
           "?management_contract_id=2&month=2026-11-01")
check("T20a fee recalc zeros", status == 200 and body["A_accrued"] == 0
      and body["B_balance"] == 0, str(body)[:200])
sql("""INSERT INTO expense_items (tenant_id, source_type, management_contract_id,
       description, amount, tax_amount, status, created_by, updated_by)
       VALUES (1, 'TEST', 2, ' recalc fixture', 10000, 0, 'CONFIRMED', 4, 4)""")
item_id = sql("SELECT MAX(id) FROM expense_items")
sql(f"""INSERT INTO expense_liabilities (tenant_id, expense_item_id,
        cost_bearer_type, cost_bearer_party_id, amount, tax_amount,
        created_by, updated_by)
        VALUES (1, {item_id}, 'OWNER', 2, 10000, 0, 4, 4)""")
liab_id = sql("SELECT MAX(id) FROM expense_liabilities")
sql(f"""INSERT INTO liability_fulfillments (tenant_id, liability_id,
        fulfillment_type, amount, matched_amount, pending_amount, source_kind,
        source_id, idempotency_key, created_by, updated_by)
        VALUES (1, {liab_id}, 'TENANT_PAYMENT_ALLOCATED', 6000, 4000, 2000,
                'payment', 1, 'test-ful-1', 4, 4)""")
sql(f"""INSERT INTO expense_payments (tenant_id, expense_item_id, liability_id,
        paid_date, paid_amount, payer_fund_source, payee_party_id,
        idempotency_key, t_consumed_amount, created_by, updated_by)
        VALUES (1, {item_id}, {liab_id}, '2026-11-15', 6000, 'COMPANY_FUNDS',
                3, 'test-pay-1', 500, 4, 4)""")
status, body = finance.call(
    "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liab_id}")
check("T20b expense recalc arithmetic", status == 200
      and body["C_confirmed"] == 10000 and body["F_fulfilled"] == 6000
      and body["U_unfulfilled"] == 4000 and body["P_paid"] == 6000
      and body["D_advance"] == 6500 and body["Wt_pending_transfer"] == 2000,
      str(body)[:240])

print(f"\n{len(FAILURES)} failure(s): {FAILURES}")
sys.exit(1 if FAILURES else 0)
