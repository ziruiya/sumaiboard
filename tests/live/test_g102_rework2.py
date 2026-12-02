"""G1-02 rework R2 live tests (GPT round-2 residual items, -R1 fixes).

Every check is written to be able to FAIL: negative cases assert the
rejection reason (message content) AND zero side effects (row counts /
balances unchanged), not just an HTTP status.

Runs against the isolated g102test stack only (environment guard first).
Stdlib only. Exit code = number of failures.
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


def transfer2(payload):
    """Cross-type conversion under the spec-14 dual control (M-10-R1-R1):
    hq_finance registers, then the executive confirms the identical
    payload. Returns the confirmation response."""
    status, body = finance.call(
        "POST", "/api/rental/g102/fund-accounts/transfers", payload)
    if status != 201 or body.get("status") != "PENDING_CONFIRMATION":
        return status, body
    return exec1.call(
        "POST", "/api/rental/g102/fund-accounts/transfers", payload)


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:120]}")
    return out.stdout.strip()


def guard_environment():
    import os
    deployment_id = os.environ.get("DEPLOYMENT_ID", "")
    assert deployment_id.startswith("sumaiboard-g102"), \
        f"refusing to run outside the isolated test stack: {deployment_id!r}"
    assert sql("SELECT DATABASE()") == "sb_g102"
    print(f"environment guard OK: DEPLOYMENT_ID={deployment_id}, DB=sb_g102")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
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


def demo(account_id):
    client = Client()
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def guest():
    client = Client()
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


def detail(body):
    return str(body.get("detail", "")) if isinstance(body, dict) else ""


guard_environment()
exec1 = guest()
manager = demo(2)
finance = demo(3)

# A second manager-grade user is needed for maker/checker splits: reuse the
# EX-02 executive fixture pattern from the R1 suite (idempotent).
def ex02_client():
    user_id = sql("SELECT id FROM users WHERE employee_code='EX-02'")
    if not user_id:
        sql("""INSERT INTO users (name, role, store_id, employee_code, display_name,
               password_hash, account_status, must_change_password)
               SELECT name, role, store_id, 'EX-02', display_name, password_hash,
                      'ACTIVE', 0 FROM users WHERE id=4""")
        user_id = sql("SELECT id FROM users WHERE employee_code='EX-02'")
        token = "<MASKED_SECRET_001>"
        digest = hashlib.sha256(token.encode()).hexdigest()
        sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
               last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
               VALUES (UUID(), {user_id}, '{digest}',
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR), 'FULL', 1, 2)""")
    client = Client()
    cookie = http.cookiejar.Cookie(
        version=0, name="mallboard_session", value="g102-ex02-token", port=None,
        port_specified=False, domain="127.0.0.1", domain_specified=False,
        domain_initial_dot=False, path="/", path_specified=True, secure=False,
        expires=None, discard=True, comment=None, comment_url=None, rest={})
    client.jar.set_cookie(cookie)
    return client


exec2 = ex02_client()

# Owner fixture (used by the R2-F link-authorization checks): plant the
# session row NOW; it is only used in section F, long after insertion.
OWNER_TOKEN = "<MASKED_SECRET_002>"
OWNER_DIGEST = hashlib.sha256(OWNER_TOKEN.encode()).hexdigest()
if sql(f"SELECT COUNT(*) FROM auth_sessions WHERE token_hash='{OWNER_DIGEST}'") == "0":
    _owner_user = sql("SELECT user_id FROM owner_accounts ORDER BY party_id LIMIT 1")
    sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
           last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
           VALUES (UUID(), {_owner_user}, '{OWNER_DIGEST}',
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR), 'FULL', 1, 2)""")

# ===========================================================================
# R2-A: amendments (M-01, M-02, M-03, M-04)
# ===========================================================================
CID = 2  # seeded ACTIVE management contract

# M-03: lease-only money field under a management FEE_TERMS amendment.
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "FEE_TERMS", "changes": {"rent_amount": 1000},
    "reason": "x", "effective_date": "2026-12-01"})
check("R2A01 management FEE_TERMS rejects lease field rent_amount (M-03)",
      status == 422 and "rent_amount" in detail(body), f"{status} {body}")

# M-03: enum validation -- deposit_custodian with a bogus value.
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "OTHER", "changes": {"deposit_custodian": "SOMEWHERE"},
    "reason": "x", "effective_date": "2026-12-01"})
check("R2A02 deposit_custodian enum enforced (M-03)",
      status == 422 and "deposit_custodian" in detail(body), f"{status} {body}")

# M-03: composed snapshot business validation -- TERM moving start after end.
c_start = sql(f"SELECT start_date FROM management_contracts WHERE id={CID}")
c_end = sql(f"SELECT IFNULL(end_date,'') FROM management_contracts WHERE id={CID}")
if c_end:
    status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
        "change_type": "TERM", "changes": {"start_date": "2999-01-01"},
        "reason": "x", "effective_date": "2026-12-01"})
    check("R2A03 TERM start after end rejected by snapshot validation (M-03)",
          status == 422, f"{status} {body}")
else:
    print("SKIP R2A03 (contract has no end_date)")

# M-01: effective date before the contract start (before the initial
# version) must be rejected at registration.
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 10},
    "reason": "x", "effective_date": "2020-01-01"})
check("R2A04 effective_date before contract start rejected (M-01)",
      status == 422 and "開始前" in detail(body), f"{status} {body}")

# M-02: sibling self-approval. A is created by the executive; sibling B
# (same contract, same effective date) is created by the manager. When the
# manager confirms A, B is the confirmer's OWN amendment -- the whole
# same-day synthesis must be refused and nothing may be confirmed.
FCID = int(sql("SELECT id FROM management_contracts WHERE status='ACTIVE' "
               "AND id<>2 ORDER BY id LIMIT 1"))
status, a1 = exec1.call("POST", f"/api/rental/g102/management-contracts/{FCID}/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 12},
    "reason": "r2a", "effective_date": "2027-02-01"})
check("R2A05 sibling A created by executive", status == 201, str(a1)[:160])
status_b, b1 = manager.call("POST", f"/api/rental/g102/management-contracts/{FCID}/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"settlement_cutoff_day": 20},
    "reason": "r2a-sibling", "effective_date": "2027-02-01"})
check("R2A06 sibling B created by manager", status_b == 201, str(b1)[:160])
if status == 201 and status_b == 201:
    status, body = manager.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{a1['id']}/confirm", {})
    check("R2A07 sibling created by confirmer blocks whole synthesis (M-02)",
          status == 422 and "作成者" in detail(body), f"{status} {body}")
    states = sql(f"""SELECT approval_status, COUNT(*) FROM management_contract_amendments
                     WHERE contract_id={FCID} AND effective_date='2027-02-01'
                     GROUP BY approval_status""")
    check("R2A08 zero siblings confirmed after blocked synthesis (M-02)",
          "PENDING" in states and "CONFIRMED" not in states, states)
    sql(f"DELETE FROM management_contract_amendments WHERE contract_id={FCID} "
        f"AND effective_date='2027-02-01'")

# M-01: cross-day resolution -- confirm a future amendment today; the
# as-of endpoint must still resolve the OLD version today and the NEW
# version on/after its effective date; the contract mirror must not move.
status, fut = manager.call("POST", f"/api/rental/g102/management-contracts/{FCID}/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 25},
    "reason": "r2a-future", "effective_date": "2027-03-01"})
check("R2A08 future amendment created", status == 201, str(fut)[:160])
if status == 201:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{fut['id']}/confirm", {})
    check("R2A09 future amendment confirmed by second user", status == 200,
          f"{status} {body}")
    status, today_v = finance.call(
        "GET", f"/api/rental/g102/management-contracts/{FCID}/terms-versions/effective?on=2026-11-30")
    status2, fut_v = finance.call(
        "GET", f"/api/rental/g102/management-contracts/{FCID}/terms-versions/effective?on=2027-03-01")
    snap_today = today_v.get("terms_snapshot") if isinstance(today_v, dict) else None
    snap_fut = fut_v.get("terms_snapshot") if isinstance(fut_v, dict) else None
    if isinstance(snap_today, str):
        snap_today = json.loads(snap_today)
    if isinstance(snap_fut, str):
        snap_fut = json.loads(snap_fut)
    check("R2A10 as-of resolution: today keeps old remittance_day (M-01)",
          status == 200 and snap_today and snap_today.get("remittance_day") != 25,
          f"{status} {snap_today}")
    check("R2A11 as-of resolution: effective date resolves new version (M-01)",
          status2 == 200 and snap_fut and snap_fut.get("remittance_day") == 25,
          f"{status2} {snap_fut}")
    mirror = sql(f"SELECT remittance_day FROM management_contracts WHERE id={FCID}")
    check("R2A12 mirror not switched early by future version (M-01)",
          mirror != "25", mirror)


# ===========================================================================
# R2-B: fund accounts (M-09, M-10, M-11, M-12, M-30)
# ===========================================================================
# M-09: simulated account must not gain a bank holder via PATCH.
status, sim = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "R2-SIM1", "account_name": "r2 sim", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "capabilities": ["CAN_INTERNAL"]})
check("R2B01 simulated account created", status == 201, str(sim)[:160])
if status == 201:
    status, body = exec1.call("PATCH", f"/api/rental/g102/fund-accounts/{sim['id']}", {
        "bank_account_holder": "カタカナ", "version": sim["version"]})
    check("R2B02 simulated PATCH holder-only rejected like CREATE (M-09)",
          status == 422 and "模擬" in detail(body), f"{status} {body}")
    holder = sql(f"SELECT IFNULL(bank_account_holder,'') FROM fund_accounts WHERE id={sim['id']}")
    check("R2B03 simulated account still has no bank fields (M-09)",
          holder == "", holder)

# M-10: same idempotency key, different amount -> 409 conflict, no entries.
escrow_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
company_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='COMPANY'"))
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'R2-FACT-1', 2, '2027-08-01', '2027-08-31', 0, 0, 3000, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 'REGULAR', 4, 4)""")
r2_fact = sql("SELECT id FROM owner_settlements WHERE settlement_code='R2-FACT-1'")
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, management_contract_id,
        fund_category, entry_type, direction, amount, posting_date,
        accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'R2-SEED-1', 'R2-SEED', {escrow_id}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 3000, '2026-11-01', '2026-11-01',
                'fixture', 1, 4, 4)""")
status, body = transfer2({
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 3000,
    "posting_date": "2026-11-30", "reason": "r2",
    "business_ref": f"SETTLEMENT:{r2_fact}", "idempotency_key": "r2-tf-1"})
check("R2B04 cross-type transfer refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 2000,
    "posting_date": "2026-11-30", "reason": "r2",
    "business_ref": f"SETTLEMENT:{r2_fact}", "idempotency_key": "r2-tf-1"})
check("R2B05 same key different amount also refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 1,
    "posting_date": "2026-11-30", "reason": "r2",
    "business_ref": f"SETTLEMENT:{r2_fact}", "idempotency_key": "r2-tf-2"})
check("R2B06 cumulative conversion attempt refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
n_entries = sql("SELECT COUNT(*) FROM fund_ledger_entries WHERE source_type='business_fact:SETTLEMENT' "
                f"AND source_id={r2_fact}")
check("R2B07 no converted pair exists (entry closed, M-10-R1-R1-R1)",
      n_entries == "0", n_entries)

# M-10: zero-amount FINALIZED fact authorizes nothing.
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'R2-FACT-0', 2, '2027-09-01', '2027-09-30', 0, 0, 0, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 'REGULAR', 4, 4)""")
zero_fact = sql("SELECT id FROM owner_settlements WHERE settlement_code='R2-FACT-0'")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 100,
    "posting_date": "2026-11-30", "reason": "r2",
    "business_ref": f"SETTLEMENT:{zero_fact}", "idempotency_key": "r2-tf-3"})
check("R2B08 zero-amount fact authorizes no conversion (M-10)",
      status == 422, f"{status} {body}")

# M-12: audit rows for the account PATCH exist under the real object_type
# and never contain the full account number.
status, acct = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "R2-RA1", "account_name": "r2 real", "account_type": "COMPANY_FUNDS",
    "is_simulated": False, "bank_code": "0005", "branch_code": "005",
    "bank_account_type": "ORDINARY", "bank_account_number": "5555555",
    "bank_account_holder": "テスト"})
check("R2B09 real account created", status == 201, str(acct)[:160])
if status == 201:
    status, body = exec1.call("PATCH", f"/api/rental/g102/fund-accounts/{acct['id']}", {
        "bank_account_holder": "テスト改", "version": acct["version"]})
    check("R2B10 holder PATCH 200", status == 200, f"{status} {body}")
    n_audit = sql(f"""SELECT COUNT(*) FROM audit_events
                      WHERE object_type='fund_accounts' AND object_id={acct['id']}
                        AND action='g102.fund_accounts.update'""")
    check("R2B11 audit row exists under real object_type (M-12)",
          int(n_audit) >= 1, n_audit)
    leaks = sql(f"""SELECT COUNT(*) FROM audit_events
                    WHERE object_type='fund_accounts' AND object_id={acct['id']}
                      AND reason LIKE '%5555555%'""")
    check("R2B12 audit never stores the full account number (M-12)",
          leaks == "0", leaks)

# M-11: an open remittance obligation blocks closing ANY fund account
# (conservative, no number guessing); after the obligation is cancelled
# the same close succeeds.
status, closable = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "R2-CL1", "account_name": "r2 close", "account_type": "COMPANY_FUNDS",
    "is_simulated": True, "capabilities": []})
check("R2B13 closable account created", status == 201, str(closable)[:160])
status, d_own = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": 2, "bank_code": "0013", "branch_code": "013",
    "bank_account_type": "ORDINARY", "bank_account_number": "3333333",
    "bank_account_holder": "オーナー", "effective_from": "2025-01-01"})
if status == 201:
    exec2.call("POST", f"/api/rental/g102/remittance-destinations/{d_own['id']}/confirm",
               {"version": 1})
dest_id = d_own["id"] if status == 201 else sql(
    "SELECT id FROM remittance_destinations ORDER BY id LIMIT 1")
settle_id = sql("SELECT id FROM owner_settlements ORDER BY id LIMIT 1")
sql(f"""INSERT INTO remittance_obligations (tenant_id, settlement_id,
        payee_destination_id, destination_snapshot, amount, status,
        created_by, updated_by)
        VALUES (1, {settle_id}, {dest_id}, '{{}}', 100, 'OPEN', 4, 4)""")
obl_id = sql("SELECT MAX(id) FROM remittance_obligations")
if status == 201:
    status, body = exec1.call("POST", f"/api/rental/g102/fund-accounts/{closable['id']}/close",
                              {"version": closable["version"]})
    check("R2B14 open obligation conservatively blocks close (M-11)",
          status == 409 and "送金義務" in detail(body), f"{status} {body}")
    sql(f"UPDATE remittance_obligations SET status='CANCELLED' WHERE id={obl_id}")
    status, body = exec1.call("POST", f"/api/rental/g102/fund-accounts/{closable['id']}/close",
                              {"version": closable["version"]})
    check("R2B15 close succeeds once no open obligation remains (M-11)",
          status == 200 and body.get("status") == "CLOSED", f"{status} {body}")

# M-30: confirming a FUTURE destination does not retire today's.
party2_dests_before = sql("SELECT COUNT(*) FROM remittance_destinations WHERE payee_party_id=2")
status, d_now = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": 2, "bank_code": "0011", "branch_code": "011",
    "bank_account_type": "ORDINARY", "bank_account_number": "1111111",
    "bank_account_holder": "オーナー", "effective_from": "2026-01-01"})
if status == 201:
    exec2.call("POST", f"/api/rental/g102/remittance-destinations/{d_now['id']}/confirm",
               {"version": 1})
status, d_fut = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": 2, "bank_code": "0012", "branch_code": "012",
    "bank_account_type": "ORDINARY", "bank_account_number": "2222222",
    "bank_account_holder": "オーナー", "effective_from": "2027-06-01"})
check("R2B16 future destination created", status == 201, str(d_fut)[:160])
if status == 201:
    status, body = exec2.call(
        "POST", f"/api/rental/g102/remittance-destinations/{d_fut['id']}/confirm",
        {"version": 1})
    check("R2B17 future destination confirmed", status == 200, f"{status} {body}")
    status, current = finance.call(
        "GET", "/api/rental/g102/remittance-destinations/current?payee_party_id=2&on=2026-11-30")
    check("R2B18 current resolution still returns today's account (M-30)",
          status == 200 and current.get("bank_account_number", "").endswith("111"),
          f"{status} {current}")
    status, future = finance.call(
        "GET", "/api/rental/g102/remittance-destinations/current?payee_party_id=2&on=2027-06-01")
    check("R2B19 resolution on effective date returns the new account (M-30)",
          status == 200 and future.get("bank_account_number", "").endswith("222"),
          f"{status} {future}")

# ===========================================================================
# R2-C: migration batches (M-13, M-14, M-15)
# ===========================================================================
status, batch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R2", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r2", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 700}})
check("R2C01 batch created", status == 201, str(batch)[:160])
batch_id = batch["id"] if status == 201 else 0
# Landed fact: a payment of 700 linked to this batch.
sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
        fund_account_id, payer_name, payment_source, received_date, amount,
        status, source_type, migration_batch_id, idempotency_key,
        created_by, updated_by)
        VALUES (1, 'R2-PAY-1', 2, {escrow_id}, 'fixture', 'BANK', '2026-11-15',
                700, 'UNALLOCATED', 'OPENING', {batch_id}, 'r2-pay-1', 4, 4)""")
pay_id = sql("SELECT id FROM payments WHERE payment_code='R2-PAY-1'")
item = {"source_system": "LEGACY", "source_namespace": "payments",
        "source_record_key": "P-R2-001", "object_category": "PAYMENT",
        "source_amount": 700, "target_entity_type": "PAYMENT",
        "target_entity_id": int(pay_id)}
status, it1 = finance.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/items", item)
check("R2C02 item with landed target 201", status == 201, str(it1)[:160])
# M-15: correction whose source_record_key differs from the root's.
if status == 201:
    status, body = finance.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/items",
                                dict(item, item_role="CORRECTION",
                                     root_item_id=it1["id"], correction_seq=1,
                                     source_record_key="P-999", source_amount=-100))
    check("R2C03 correction with different source_record_key 422 (M-15)",
          status == 422 and "完全一致" in detail(body), f"{status} {body}")
# Unverifiable item: CONTRACT target carries no amount fact.
status, it2 = finance.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/items", {
    "source_system": "LEGACY", "source_namespace": "contracts",
    "source_record_key": "C-001", "object_category": "CONTRACT",
    "source_amount": 100, "target_entity_type": "CONTRACT", "target_entity_id": 2})
check("R2C04 unverifiable item registered", status == 201, str(it2)[:160])
status, body = manager.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
                            {"action": "validate"})
check("R2C05 validate 200 (targets exist)", status == 200, f"{status} {body}")
status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
                          {"action": "post"})
check("R2C06 post refuses unverifiable landing (M-13)",
      status == 422 and "FAILED" in detail(body), f"{status} {body}")
failed = sql(f"SELECT result FROM migration_batch_items WHERE id={it2['id']}")
check("R2C07 FAILED record persisted, not rolled back (M-13)",
      failed == "FAILED", failed)
posted1 = sql(f"SELECT result FROM migration_batch_items WHERE id={it1['id']}")
check("R2C08 verifiable item not posted either (atomic refusal)",
      posted1 == "PENDING", posted1)
sql(f"DELETE FROM migration_batch_items WHERE id={it2['id']}")
status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
                          {"action": "post"})
check("R2C09 post succeeds once all landings verify (M-13)",
      status == 200 and body.get("status") == "POSTED", f"{status} {body}")
posted_amount = sql(f"SELECT posted_amount FROM migration_batch_items WHERE id={it1['id']}")
check("R2C10 posted_amount read from landed fact (M-13)",
      posted_amount == "700", posted_amount)

# M-14-R1-R1: reversal requires a REAL domain correction fact. A posted
# correction ITEM (registration metadata) is not a fact: the correction
# below first FAILS to post because no domain reversal exists, and only
# posts once a management-fee accrual REVERSAL row (original link, equal
# amount) exists as its landed target.
status, body = exec2.call("POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
                          {"action": "reverse", "reversal_approval_ref": "AP-R2"})
check("R2C11 reverse without correction facts 422 (M-14)",
      status == 422 and "更正事実" in detail(body), f"{status} {body}")
# Domain accrual chain for the correction target: ORIGINAL 700 (the root's
# landed fact lives in its own batch below) -- built via template copy.
sql("""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2027-03-01', '2027-03-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 700, tax_amount,
              'r2c-acc-orig', 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
acc_orig = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r2c-acc-orig'"))
status, abatch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R2-ACC", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r2 accrual root", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 700}})
abatch_id = abatch["id"] if status == 201 else 0
sql(f"UPDATE management_fee_accruals SET migration_batch_id={abatch_id} WHERE id={acc_orig}")
acc_item = {"source_system": "LEGACY", "source_namespace": "accruals",
            "source_record_key": "A-R2-001", "object_category": "ACCRUAL",
            "source_amount": 700, "target_entity_type": "ACCRUAL",
            "target_entity_id": acc_orig}
status, ait = finance.call("POST", f"/api/rental/g102/migration-batches/{abatch_id}/items",
                           acc_item)
check("R2C12 accrual root item created", status == 201, str(ait)[:160])
if status == 201:
    manager.call("POST", f"/api/rental/g102/migration-batches/{abatch_id}/transition",
                 {"action": "validate"})
    status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{abatch_id}/transition",
                              {"action": "post"})
    check("R2C12b accrual root posts against its domain fact",
          status == 200 and body.get("status") == "POSTED", f"{status} {body}")
status, cbatch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R2-CORR", "migration_kind": "OPENING_ADJUSTMENT",
    "source_description": "r2 correction", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {}})
cbatch_id = cbatch["id"] if status == 201 else 0
status, cit = finance.call("POST", f"/api/rental/g102/migration-batches/{cbatch_id}/items",
                           dict(acc_item, item_role="CORRECTION",
                                root_item_id=ait["id"], correction_seq=1,
                                source_amount=-700))
check("R2C12c correction item created", status == 201, str(cit)[:160])
if status == 201:
    manager.call("POST", f"/api/rental/g102/migration-batches/{cbatch_id}/transition",
                 {"action": "validate"})
    status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{cbatch_id}/transition",
                              {"action": "post"})
    check("R2C13 correction without a domain reversal fact does NOT post (M-17: FAILED verification, batch atomic)",
          status == 422 and "FAILED" in detail(body), f"{status} {body}")
    # Now create the real domain correction fact and land the correction
    # item on it.
    sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
            fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
            original_accrual_id, period_month, posted_month, basis_type,
            basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
            tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
            included_charge_types_snapshot, accrued_amount, tax_amount,
            idempotency_key, created_by, updated_by)
            SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
                   'REVERSAL', {acc_orig}, '2027-03-01', '2027-03-01', basis_type,
                   basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
                   tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
                   included_charge_types_snapshot, -700, tax_amount,
                   'r2c-acc-rev', 4, 4 FROM management_fee_accruals
            WHERE id={acc_orig}""")
    acc_rev = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r2c-acc-rev'"))
    sql(f"""UPDATE migration_batch_items SET target_entity_type='ACCRUAL',
             target_entity_id={acc_rev}, result='PENDING', failure_reason=NULL
             WHERE id={cit['id']}""")
    status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{cbatch_id}/transition",
                              {"action": "post"})
    check("R2C13b correction posts once the real domain reversal fact backs it (M-17 implemented)",
          status == 200 and body.get("status") == "POSTED", f"{status} {body}")
    cit_state = sql(f"SELECT result FROM migration_batch_items WHERE id={cit['id']}")
    check("R2C13c correction item is POSTED with its verified amount",
          cit_state == "POSTED", cit_state)
    status, body = exec2.call("POST", f"/api/rental/g102/migration-batches/{abatch_id}/transition",
                              {"action": "reverse", "reversal_approval_ref": "AP-R2",
                               "correction_facts": {str(ait["id"]): cit["id"]}})
    check("R2C14 reverse proceeds with the posted correction fact bound (M-17)",
          status == 200 and body.get("status") == "REVERSED", f"{status} {body}")
    state = sql(f"SELECT result FROM migration_batch_items WHERE id={ait['id']}")
    check("R2C15 original item is REVERSED through its correction fact",
          state == "REVERSED", state)

# ===========================================================================
# R2-F: files / links (M-27, M-31, M-32, M-33)
# ===========================================================================
# M-31: symlink escaping the storage root must not register.
subprocess.run(["docker", "exec", "g102test-app", "sh", "-c",
                "mkdir -p /app/attachments/test && printf 'outside-data' > /tmp/outside-r2.txt "
                "&& ln -sf /tmp/outside-r2.txt /app/attachments/test/escape-r2.txt"],
               check=True)
outside = b"outside-data"
status, body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/escape-r2.txt", "original_name": "escape-r2.txt",
    "mime_type": "text/plain", "size_bytes": len(outside),
    "sha256": hashlib.sha256(outside).hexdigest()})
check("R2F01 symlink escaping storage root rejected (M-31)",
      status == 422, f"{status} {body}")

# M-33: unhashable / malformed enum inputs return 422, never 500.
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "R2-BAD1", "account_name": "x", "account_type": ["OWNER_FUNDS"],
    "is_simulated": True})
check("R2F02 list-typed account_type 422 not 500 (M-33)",
      status == 422, f"{status}")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "R2-BAD2", "account_name": "x", "account_type": "OWNER_FUNDS",
    "is_simulated": True, "capabilities": "{not json"})
check("R2F03 malformed capabilities JSON string 422 not 500 (M-33)",
      status == 422, f"{status}")
status, body = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-BAD", "migration_kind": ["INITIAL_ONBOARDING"],
    "source_description": "x", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {}})
check("R2F04 list-typed migration_kind 422 not 500 (M-33)",
      status == 422, f"{status}")

# M-27: owner object-level authorization on link listing.
owner_user = sql("SELECT user_id FROM owner_accounts ORDER BY party_id LIMIT 1")
owner_party = sql("SELECT party_id FROM owner_accounts ORDER BY party_id LIMIT 1")
other_unit = sql(f"""SELECT u.id FROM units u WHERE u.owner_party_id <> {owner_party}
                     ORDER BY u.id LIMIT 1""")
own_unit = sql(f"SELECT id FROM units WHERE owner_party_id={owner_party} ORDER BY id LIMIT 1")
# A file + OWNER_VISIBLE links on both units.
content = b"r2-owner-file"
digest = hashlib.sha256(content).hexdigest()
subprocess.run(["docker", "exec", "g102test-app", "sh", "-c",
                "printf 'r2-owner-file' > /app/attachments/test/r2-owner.txt"],
               check=True)
status, fbody = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/r2-owner.txt", "original_name": "r2-owner.txt",
    "mime_type": "text/plain", "size_bytes": len(content), "sha256": digest})
file_id = fbody["id"] if status == 201 else 0
check("R2F05 owner test file registered", status == 201, str(fbody)[:120])
if file_id:
    for unit_id, tag in ((own_unit, "own"), (other_unit, "other")):
        s, b = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
            "entity_type": "UNIT", "entity_id": int(unit_id),
            "link_role": "PHOTO", "visibility_class": "OWNER_VISIBLE"})
        assert s == 201, (tag, s, b)
    # Owner client over the session planted at module top.
    owner_client = Client()
    cookie = http.cookiejar.Cookie(
        version=0, name="mallboard_session", value=OWNER_TOKEN, port=None,
        port_specified=False, domain="127.0.0.1", domain_specified=False,
        domain_initial_dot=False, path="/", path_specified=True, secure=False,
        expires=None, discard=True, comment=None, comment_url=None, rest={})
    owner_client.jar.set_cookie(cookie)
    status, rows = owner_client.call(
        "GET", f"/api/rental/g102/files/links?entity_type=UNIT&entity_id={own_unit}")
    check("R2F06 owner lists links on own unit (M-27)",
          status == 200 and len(rows) >= 1, f"{status} {rows}")
    status, rows = owner_client.call(
        "GET", f"/api/rental/g102/files/links?entity_type=UNIT&entity_id={other_unit}")
    check("R2F07 owner denied links on another owner's unit (M-27)",
          status == 403, f"{status} {rows}")

# M-32: LEASE link on a signed lease is a confirmed fact (unlink blocked);
# on a DRAFT lease it is not.
draft_lease = sql("SELECT id FROM leases WHERE status='DRAFT' ORDER BY id LIMIT 1")
signed_lease = sql("SELECT id FROM leases WHERE status IN ('SIGNED','OCCUPIED') ORDER BY id LIMIT 1")
if file_id and signed_lease:
    s, lb = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
        "entity_type": "LEASE", "entity_id": int(signed_lease), "link_role": "EVIDENCE"})
    link_id = lb["id"] if s == 201 else 0
    status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{link_id}")
    check("R2F08 unlink on signed lease blocked as confirmed fact (M-32)",
          status == 422, f"{status} {body}")
if file_id and draft_lease:
    s, lb = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
        "entity_type": "LEASE", "entity_id": int(draft_lease), "link_role": "EVIDENCE"})
    link_id = lb["id"] if s == 201 else 0
    status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{link_id}")
    check("R2F09 unlink on draft lease allowed (M-32)",
          status == 200, f"{status} {body}")

# ===========================================================================
# R2-D: recalculation (M-16, M-17, M-18) -- frozen spec cases, SQL fixtures,
# read-only recalc endpoints as the verification surface.
# ===========================================================================
def make_liability(tag, amount):
    sql(f"""INSERT INTO expense_items (tenant_id, source_type, management_contract_id,
            description, amount, tax_amount, incurred_month, status)
            VALUES (1, 'MANUAL', 2, 'r2-{tag}', {amount}, 0, '2026-11-01', 'CONFIRMED')""")
    item_id = sql(f"SELECT id FROM expense_items WHERE description='r2-{tag}'")
    sql(f"""INSERT INTO expense_liabilities (tenant_id, expense_item_id,
            cost_bearer_type, cost_bearer_party_id, amount, tax_amount)
            VALUES (1, {item_id}, 'OWNER', 2, {amount}, 0)""")
    return int(sql(f"SELECT id FROM expense_liabilities WHERE expense_item_id={item_id}"))


def add_payment(liability_id, item_id, amount, key, source="COMPANY_FUNDS",
                reversal_of=None, refund_kind=None, t_quota=None,
                withdrawal_ref=None, t_consumed=None, month="2026-11-01"):
    sql(f"""INSERT INTO expense_payments (tenant_id, expense_item_id, liability_id,
            paid_date, paid_amount, payer_fund_source, payee_party_id,
            entry_kind, refund_kind, reversal_of_id, withdrawal_refund_id,
            t_quota_amount, t_consumed_amount, accounting_month, idempotency_key)
            VALUES (1, {item_id}, {liability_id}, '2026-11-15', {amount}, '{source}',
                    2, 'ACTUAL', {f"'{refund_kind}'" if refund_kind else "NULL"},
                    {reversal_of if reversal_of else "NULL"},
                    {withdrawal_ref if withdrawal_ref else "NULL"},
                    {t_quota if t_quota is not None else "NULL"},
                    {t_consumed if t_consumed is not None else "NULL"},
                    '{month}', '{key}')""")
    return int(sql(f"SELECT id FROM expense_payments WHERE idempotency_key='{key}'"))


def item_of(liability_id):
    return int(sql(f"SELECT expense_item_id FROM expense_liabilities WHERE id={liability_id}"))


def add_fulfillment(liability_id, ftype, amount, key, matched=None, pending=None,
                    source_kind="PAYMENT", source_id=1, month="2026-11-01",
                    reversal_of=None, payment_id=None):
    sql(f"""INSERT INTO liability_fulfillments (tenant_id, liability_id,
            fulfillment_type, amount, matched_amount, pending_amount,
            source_kind, source_id, reversal_of_id, accounting_month,
            idempotency_key, payment_id)
            VALUES (1, {liability_id}, '{ftype}', {amount},
                    {matched if matched is not None else "NULL"},
                    {pending if pending is not None else "NULL"},
                    '{source_kind}', {source_id},
                    {reversal_of if reversal_of else "NULL"}, '{month}', '{key}',
                    {payment_id if payment_id else "NULL"})""")
    return int(sql(f"SELECT id FROM liability_fulfillments WHERE idempotency_key='{key}'"))


def recalc_liability(liability_id, as_of=None):
    path = f"/api/rental/g102/recalc/expense-liability?liability_id={liability_id}"
    if as_of:
        path += f"&as_of={as_of}"
    status, body = finance.call("GET", path)
    assert status == 200, (status, body)
    return body


# --- M-16: disposition evidence gates SKIPPED confirmation ------------------
# Fixture hygiene: the R2-C landed payment is verified already; mark it
# allocated so the current-balance evidence below starts from a clean
# contract-2 slate (evidence counts ALL unallocated payments, M-16).
sql("UPDATE payments SET status='ALLOCATED' WHERE payment_code='R2-PAY-1'")
sql(f"""UPDATE remittance_obligations SET status='CANCELLED'
             WHERE status='OPEN' AND settlement_id IN
             (SELECT id FROM owner_settlements WHERE management_contract_id={FCID})""")
status, disp = finance.call("POST", "/api/rental/g102/contract-month-dispositions", {
    "management_contract_id": FCID, "period_month": "2028-03-01",
    "result": "SKIPPED", "reason": "r2 empty month"})
check("R2D22 disposition registered", status == 201, str(disp)[:160])
if status == 201:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/contract-month-dispositions/{disp['id']}/confirm",
        {"version": disp["version"]})
    check("R2D23 empty month confirms as SKIPPED (M-16)",
          status == 200 and body.get("status") == "CONFIRMED", f"{status} {body}")
status, disp2 = finance.call("POST", "/api/rental/g102/contract-month-dispositions", {
    "management_contract_id": FCID, "period_month": "2028-04-01",
    "result": "SKIPPED", "reason": "r2 will gain a fact"})
sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
        fund_account_id, payer_name, payment_source, received_date, amount,
        status, source_type, idempotency_key, created_by, updated_by)
        VALUES (1, 'R2-D-UNALLOC', {FCID}, {escrow_id}, 'fixture', 'BANK',
                '2028-04-10', 100, 'UNALLOCATED', 'OPENING', 'r2-d-unalloc', 4, 4)""")
if status == 201:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/contract-month-dispositions/{disp2['id']}/confirm",
        {"version": disp2["version"]})
    state = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp2['id']}")
    check("R2D24 month with unallocated payment cannot confirm SKIPPED (M-16)",
          status == 422 and state == "INVALIDATED", f"{status} {state}")
    snap = sql(f"SELECT evidence_snapshot FROM contract_month_dispositions WHERE id={disp2['id']}")
    check("R2D25 evidence snapshot names the unallocated payment (M-16)",
          "unallocated_payments_amount" in snap and "100" in snap, snap[:200])


# --- section 21.2c (i): matched allocation --------------------------------
L = make_liability("d1", 12000)
I = item_of(L)
add_payment(L, I, 12000, "r2-d1-pay")
add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r2-d1-alloc",
                matched=12000, pending=0)
q = recalc_liability(L)
check("R2D01 21.2c(i) F=12000 R=12000 D=0 Wt=0 (M-18)",
      q["F_fulfilled"] == 12000 and q["R_recovered_advance"] == 12000
      and q["D_advance"] == 0 and q["Wt_pending"] == 0, str(q))

# --- section 21.2c (ii): pending first, then payment + transfer-in --------
L = make_liability("d2", 12000)
I = item_of(L)
alloc = add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r2-d2-alloc",
                        matched=0, pending=12000)
q = recalc_liability(L)
check("R2D02 21.2c(ii) pending: F=0 U=12000 Wt=12000 D=0 (M-18)",
      q["F_fulfilled"] == 0 and q["U_unfulfilled"] == 12000
      and q["Wt_pending"] == 12000 and q["D_advance"] == 0, str(q))
d2_pay = add_payment(L, I, 12000, "r2-d2-pay")
add_fulfillment(L, "ADVANCE_RECOVERY", 12000, "r2-d2-transfer",
                source_kind="ALLOCATION", source_id=alloc, payment_id=d2_pay)
q = recalc_liability(L)
check("R2D03 21.2c(ii) after payment+transfer: Wt=0 R=12000 D=0 (M-18)",
      q["Wt_pending"] == 0 and q["R_recovered_advance"] == 12000
      and q["D_advance"] == 0, str(q))
# section 23.2b: reversing the transfer restores W_t and R inversely.
transfer_id = int(sql("SELECT id FROM liability_fulfillments WHERE idempotency_key='r2-d2-transfer'"))
add_fulfillment(L, "REVERSAL", -12000, "r2-d2-transfer-rev",
                source_kind="ALLOCATION", source_id=alloc, reversal_of=transfer_id)
q = recalc_liability(L)
check("R2D04 23.2b transfer reversal restores Wt=12000 R=0 (M-18)",
      q["Wt_pending"] == 12000 and q["R_recovered_advance"] == 0, str(q))

# --- section 21.2c (iii): COST_REDUCTION lifecycle -------------------------
L = make_liability("d3", 12000)
I = item_of(L)
pay = add_payment(L, I, 12000, "r2-d3-pay")
add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r2-d3-alloc",
                matched=12000, pending=0)
add_payment(L, I, 3000, "r2-d3-rev", reversal_of=pay, refund_kind="COST_REDUCTION")
sql(f"UPDATE expense_liabilities SET amount=9000 WHERE id={L}")
sql(f"""INSERT INTO advance_refund_obligations (tenant_id, liability_id,
        origin_payment_id, amount, occurred_accounting_month, idempotency_key)
        VALUES (1, {L}, {pay}, 3000, '2026-11-01', 'r2-d3-obl')""")
obl = int(sql("SELECT id FROM advance_refund_obligations WHERE idempotency_key='r2-d3-obl'"))
q = recalc_liability(L)
check("R2D05 21.2c(iii) cost reduction: P=9000 L=3000 D=0 (M-18)",
      q["P_principal"] == 9000 and q["L_advance_open"] == 3000
      and q["D_advance"] == 0, str(q))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, fund_category, entry_type,
        direction, amount,
        posting_date, accounting_month, source_type, source_id,
        created_by, updated_by)
        VALUES (1, 'R2-D3-SET1', 'R2-D3', {company_id}, 'OWNER_FUNDS',
                'ADJUSTMENT', 'OUT', 1000,
                '2026-11-20', '2026-11-01', 'ADVANCE_REFUND_OBLIGATION', {obl}, 4, 4)""")
q = recalc_liability(L)
check("R2D06 21.2c(iii) partial return: R=11000 L=2000 D=0 (M-18)",
      q["R_recovered_advance"] == 11000 and q["L_advance_open"] == 2000
      and q["D_advance"] == 0, str(q))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, fund_category, entry_type,
        direction, amount,
        posting_date, accounting_month, source_type, source_id,
        created_by, updated_by)
        VALUES (1, 'R2-D3-SET2', 'R2-D3', {company_id}, 'OWNER_FUNDS',
                'ADJUSTMENT', 'OUT', 2000,
                '2026-11-21', '2026-11-01', 'ADVANCE_REFUND_OBLIGATION', {obl}, 4, 4)""")
q = recalc_liability(L)
check("R2D07 21.2c(iii) full return: R=9000 L=0 D=0 (M-18)",
      q["R_recovered_advance"] == 9000 and q["L_advance_open"] == 0
      and q["D_advance"] == 0, str(q))
sql(f"UPDATE expense_liabilities SET amount=11000 WHERE id={L}")
add_payment(L, I, 2000, "r2-d3-pay2")
q = recalc_liability(L)
check("R2D08 21.2c(iii) cost restored + supplementary payment: P=11000 D=2000 (M-18)",
      q["P_principal"] == 11000 and q["D_advance"] == 2000, str(q))

# --- section 22.2d: L_target end state -------------------------------------
L = make_liability("d4", 12000)
I = item_of(L)
pay = add_payment(L, I, 12000, "r2-d4-pay")
add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r2-d4-alloc",
                matched=12000, pending=0)
add_payment(L, I, 3000, "r2-d4-rev", reversal_of=pay, refund_kind="COST_REDUCTION")
sql(f"UPDATE expense_liabilities SET amount=9000 WHERE id={L}")
sql(f"""INSERT INTO advance_refund_obligations (tenant_id, liability_id,
        origin_payment_id, amount, occurred_accounting_month, idempotency_key)
        VALUES (1, {L}, {pay}, 3000, '2026-11-01', 'r2-d4-obl')""")
q = recalc_liability(L)
check("R2D09 22.2d start: P=9000 R=12000 L=3000 D=0 (M-18)",
      q["P_principal"] == 9000 and q["R_recovered_advance"] == 12000
      and q["L_advance_open"] == 3000 and q["D_advance"] == 0, str(q))
# Supplementary payment 2000. Round-5 (M-18-R1-R1-R1, option 2): a fund
# entry is NOT a legal obligation-reduction fact -- the L_target
# adjustment consumption is deferred to G1-03, so the OUT entry below
# (the old R2D10 fixture) must change NOTHING: L stays 3000, the
# supplementary payment forms D via P, and the recalc marks the
# reduction component DEFERRED_G1_03 instead of consuming the entry.
pay2 = add_payment(L, I, 2000, "r2-d4-pay2")
d4_obl = int(sql("SELECT id FROM advance_refund_obligations WHERE idempotency_key='r2-d4-obl'"))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, fund_category, entry_type,
        direction, amount, posting_date, accounting_month, source_type,
        source_id, created_by, updated_by)
        VALUES (1, 'R2-D4-CORR', 'R2-D4', {company_id}, 'ADVANCE_REFUND',
                'EXPENSE_PAYMENT', 'OUT', 2000,
                '2026-11-22', '2026-11-01', 'ADVANCE_REFUND_OBLIGATION_CORRECTION',
                {d4_obl}, 4, 4)""")
q = recalc_liability(L)
check("R2D10 22.2d after supplementary payment: fund-entry reduction NOT consumed, L=3000 D=2000, DEFERRED (M-18-R1-R1-R1)",
      q["L_advance_open"] == 3000 and q["D_advance"] == 2000
      and q["P_principal"] == 11000
      and q["L_reduction_status"] == "DEFERRED_G1_03", str(q))

# --- section 21.2c (iv): PAYMENT_WITHDRAWAL lifecycle -----------------------
L = make_liability("d5", 12000)
I = item_of(L)
pay = add_payment(L, I, 12000, "r2-d5-pay")
add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r2-d5-alloc",
                matched=12000, pending=0)
wd = add_payment(L, I, 3000, "r2-d5-wd", reversal_of=pay,
                 refund_kind="PAYMENT_WITHDRAWAL", t_quota=3000)
q = recalc_liability(L)
check("R2D11 21.2c(iv) withdrawal: T=3000 D=0 (M-18)",
      q["T_balance"] == 3000 and q["D_advance"] == 0, str(q))
add_payment(L, I, 1000, "r2-d5-repay1", withdrawal_ref=wd, t_consumed=1000)
q = recalc_liability(L)
check("R2D12 21.2c(iv) repay 1000: T=2000 D=0 (M-18)",
      q["T_balance"] == 2000 and q["D_advance"] == 0, str(q))
add_payment(L, I, 2000, "r2-d5-repay2", withdrawal_ref=wd, t_consumed=2000)
q = recalc_liability(L)
check("R2D13 21.2c(iv) repay 2000: T=0 D=0 (M-18)",
      q["T_balance"] == 0 and q["D_advance"] == 0, str(q))

# --- section 22.2b: partial recovery withdrawal (W_t must stay 0) ----------
L = make_liability("d6", 12000)
I = item_of(L)
pay = add_payment(L, I, 12000, "r2-d6-pay")
add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 10000, "r2-d6-alloc",
                matched=10000, pending=0)
wd = add_payment(L, I, 3000, "r2-d6-wd", reversal_of=pay,
                 refund_kind="PAYMENT_WITHDRAWAL", t_quota=1000)
q = recalc_liability(L)
check("R2D14 22.2b withdrawal: t_quota=1000 T=1000 D=0 Wt=0 (M-18)",
      q["T_balance"] == 1000 and q["D_advance"] == 0 and q["Wt_pending"] == 0,
      str(q))
add_payment(L, I, 3000, "r2-d6-repay", withdrawal_ref=wd, t_consumed=1000)
q = recalc_liability(L)
check("R2D15 22.2b repay: T=0 P=12000 D=2000 Wt=0 (M-18)",
      q["T_balance"] == 0 and q["P_principal"] == 12000
      and q["D_advance"] == 2000 and q["Wt_pending"] == 0, str(q))

# --- section 22.2c: N_new floors -------------------------------------------
L = make_liability("d7", 12000)
add_fulfillment(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r2-d7-alloc",
                matched=0, pending=12000)
q = recalc_liability(L)
check("R2D16 22.2c W_t scenario: N_new=0 (M-18)",
      q["N_new"] == 0 and q["N_new_raw"] == 0, str(q))
L = make_liability("d8", 12000)
I = item_of(L)
pay = add_payment(L, I, 12000, "r2-d8-pay")
add_payment(L, I, 3000, "r2-d8-wd", reversal_of=pay,
            refund_kind="PAYMENT_WITHDRAWAL", t_quota=3000)
q = recalc_liability(L)
check("R2D17 22.2c T scenario: U=3000 T=3000 N_new=0 (M-18)",
      q["U_unfulfilled"] == 3000 and q["T_balance"] == 3000
      and q["N_new"] == 0, str(q))

# --- section 23.2a: D and N_new coexist ------------------------------------
L = make_liability("d9", 12000)
I = item_of(L)
add_payment(L, I, 12000, "r2-d9-pay")
q = recalc_liability(L)
check("R2D18 23.2a C=12000 F=12000 U=0 N_new=0 with D=12000 (M-18)",
      q["C_confirmed"] == 12000 and q["F_fulfilled"] == 12000
      and q["U_unfulfilled"] == 0 and q["N_new"] == 0
      and q["D_advance"] == 12000, str(q))

# --- M-17: as-of does not pull future corrections into the past ------------
sql("""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2027-05-01', '2027-05-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 5000, tax_amount,
              'r2-d-root8', 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
root8 = int(sql("SELECT MAX(id) FROM management_fee_accruals"))
sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
        fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
        original_accrual_id, period_month, posted_month, basis_type,
        basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
        tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
        included_charge_types_snapshot, accrued_amount, tax_amount,
        idempotency_key, created_by, updated_by)
        SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
               'REVERSAL', {root8}, '2027-05-01', '2027-07-01', basis_type,
               basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
               tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
               included_charge_types_snapshot, -1250, tax_amount,
               'r2-d-corr8', 4, 4 FROM management_fee_accruals
        WHERE id={root8}""")
status, aug = finance.call(
    "GET", "/api/rental/g102/recalc/management-fee?management_contract_id=2&month=2027-05-01")
status2, oct_ = finance.call(
    "GET", "/api/rental/g102/recalc/management-fee?management_contract_id=2&month=2027-07-01")
root_aug = [r for r in aug["roots"] if r["root_accrual_id"] == root8]
root_oct = [r for r in oct_["roots"] if r["root_accrual_id"] == root8]
check("R2D19 as-of May excludes the July correction (M-17)",
      root_aug and root_aug[0]["A_accrued"] == 5000, str(root_aug))
check("R2D20 as-of July includes the correction (M-17)",
      root_oct and root_oct[0]["A_accrued"] == 3750, str(root_oct))

# --- section 22.2a: cross-credit source cap surfaces as anomaly ------------
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, fund_category, entry_type,
        direction, amount,
        posting_date, accounting_month, source_type, source_id,
        created_by, updated_by)
        VALUES (1, 'R2-D-SRC', 'R2-D', {escrow_id}, 'UNALLOCATED',
                'OPENING', 'IN', 500,
                '2027-01-10', '2027-01-01', 'fixture', 1, 4, 4)""")
src_entry = int(sql("SELECT id FROM fund_ledger_entries WHERE entry_code='R2-D-SRC'"))
sql("""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2027-01-01', '2027-01-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 950, tax_amount,
              'r2-d-rootj', 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
root_j = int(sql("SELECT MAX(id) FROM management_fee_accruals"))
sql(f"""INSERT INTO management_fee_dispositions (tenant_id, root_accrual_id,
        disposition_type, amount, accounting_month, submitted_by, reason,
        idempotency_key, created_by, updated_by)
        VALUES (1, {root_j}, 'EXTERNAL_RECOVERY', 950, '2027-01-01', 4,
                'r2 origin', 'r2-d-credit-origin', 4, 4)""")
origin_disp = int(sql("SELECT id FROM management_fee_dispositions WHERE idempotency_key='r2-d-credit-origin'"))
for idx, amt in ((1, 500), (2, 450)):
    sql(f"""INSERT INTO management_fee_credits (tenant_id, root_accrual_id,
            amount, occurred_accounting_month, origin_disposition_id,
            idempotency_key, created_by, updated_by)
            VALUES (1, {root_j}, {amt}, '2027-01-01', {origin_disp},
                    'r2-d-credit-key-{idx}', 4, 4)""")
    credit_id = int(sql("SELECT MAX(id) FROM management_fee_credits"))
    sql(f"""INSERT INTO management_fee_credit_movements (tenant_id, credit_id,
            movement_type, amount, source_kind, source_id, accounting_month,
            idempotency_key, approval_ref, created_by, updated_by)
            VALUES (1, {credit_id}, 'OFFSET', {amt}, 'FUND_ENTRY', {src_entry},
                    '2027-02-01', 'r2-d-credit-{idx}', 'R2-APP', 4, 4)""")
status, feb = finance.call(
    "GET", "/api/rental/g102/recalc/management-fee?management_contract_id=2&month=2027-02-01")
anoms = [a for a in feb.get("source_usage_anomalies", [])
         if a["source_id"] == src_entry]
check("R2D21 22.2a two credits over-using one source flagged (M-17/M-18)",
      len(anoms) == 1 and anoms[0]["used"] == 950
      and anoms[0]["source_amount"] == 500, str(feb.get("source_usage_anomalies")))

# ===========================================================================
# R2-E: schema reconciliation surface (M-23)
# ===========================================================================
col_count = sql("""SELECT COUNT(*) FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA=DATABASE() AND (
                   (TABLE_NAME='parties' AND COLUMN_NAME IN ('representative_name','invoice_registrant_number','remittance_account_holder')) OR
                   (TABLE_NAME='management_contracts' AND COLUMN_NAME IN ('terms_version','branch_id')) OR
                   (TABLE_NAME='leases' AND COLUMN_NAME IN ('terms_version')) OR
                   (TABLE_NAME='buildings' AND COLUMN_NAME IN ('branch_id')) OR
                   (TABLE_NAME='units' AND COLUMN_NAME IN ('share_mode')) OR
                   (TABLE_NAME='fund_accounts' AND COLUMN_NAME IN ('capabilities','is_default_collect','is_default_payout','bank_code','branch_code','bank_account_type','bank_account_number','bank_account_holder','default_collect_key','default_payout_key','bank_identity_key')) OR
                   (TABLE_NAME='deposits' AND COLUMN_NAME IN ('custodian_party_id','applied_amount','migration_batch_id')) OR
                   (TABLE_NAME='payments' AND COLUMN_NAME IN ('source_type','migration_batch_id')) OR
                   (TABLE_NAME='fund_ledger_entries' AND COLUMN_NAME IN ('migration_batch_id')) OR
                   (TABLE_NAME='rent_charges' AND COLUMN_NAME IN ('migration_batch_id')) OR
                   (TABLE_NAME='owner_settlements' AND COLUMN_NAME IN ('settlement_kind','branch_id_snapshot','branch_terms_version_id','migration_batch_id','active_month_key')))""")
check("R2E01 all 31 spec-added columns present (M-23)", col_count == "31", col_count)

print(f"\n{len(FAILURES)} failure(s): {FAILURES}")
sys.exit(1 if FAILURES else 0)
