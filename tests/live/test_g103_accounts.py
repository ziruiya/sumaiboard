"""G1-03 B1 live tests: fund accounts, defaults, close blockers, reveal
audit, identity-duplicate discipline, transfer instruction/occurrence
separation, the cross-nature conversion engine, and reconciliations.

Runs against the isolated g103test stack (127.0.0.1:18299, DB sb_g103)
with DEPLOYMENT_ID=sumaiboard-g103test. Financial fixtures are built as
real fact chains (seeded contracts + ledger entries + bank transaction
rows) and every derived number is recomputed independently in SQL.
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
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:120]}")
    return out.stdout.strip()


def guard_environment():
    out = subprocess.run(["docker", "exec", "g103test-app", "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g103test", out.stdout
    assert sql("SELECT DATABASE()") == "sb_g103"
    print("environment guard OK: DEPLOYMENT_ID=sumaiboard-g103test, DB=sb_g103")


class Client:
    def __init__(self):
        self._login = None
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        # Under libfaketime the app's monotonic clock is frozen, so the
        # sample write limiter's 60s window never drains within a session.
        # Auth routes are exempt from the limiter: on 429, re-login to get
        # a fresh session bucket and retry (B3 harness fix, same as the
        # B3 suites).
        status, body = None, None
        for _attempt in range(6):
            status, body = self._call_once(method, path, payload)
            if status == 429 and self._login is not None:
                lmethod, lpath, lpayload = self._login
                self._call_once(lmethod, lpath, lpayload)
                continue
            return status, body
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
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    client._login = ("POST", "/api/auth/guest-login", {})
    return client


def demo(account_id):
    client = Client()
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    client._login = ("POST", "/api/auth/demo-login",
                     {"account_id": account_id})
    return client


def ex02_client():
    sql("""INSERT INTO users (name, role, store_id, employee_code,
           display_name, password_hash, account_status, must_change_password)
           SELECT name, role, store_id, 'EX-02', display_name, password_hash,
                  'ACTIVE', 0 FROM users WHERE id=4""")
    user_id = sql("SELECT id FROM users WHERE employee_code='EX-02'")
    token = "g103-ex02-token"
    digest = hashlib.sha256(token.encode()).hexdigest()
    sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
           last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
           VALUES (UUID(), {user_id}, '{digest}',
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                   DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR),
                   'FULL', 1, 2)""")
    client = Client()
    cookie = http.cookiejar.Cookie(
        version=0, name="mallboard_session", value=token, port=None,
        port_specified=False, domain="127.0.0.1", domain_specified=False,
        domain_initial_dot=False, path="/", path_specified=True,
        secure=False, expires=None, discard=True, comment=None,
        comment_url=None, rest={})
    client.jar.set_cookie(cookie)
    return client, int(user_id)


def blockers_of(body):
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        return detail.get("blockers", [])
    return []


def ledger_balance(account_id, upto="2026-10-31"):
    return int(sql(f"""SELECT COALESCE(SUM(CASE direction WHEN 'IN'
                       THEN amount ELSE -amount END),0)
                       FROM fund_ledger_entries WHERE tenant_id=1
                         AND fund_account_id={account_id}
                         AND accounting_month<='{upto}'"""))


guard_environment()

# Premise (B3 harness note): with libfaketime restored, the seed closes
# 2026-10 and prepares 2026-11 -- the inverse of the B1-era real-clock
# seed this suite was written against. Normalize to the suite premise:
# 2026-10 open, 2026-11 CLOSED (A31 checks a leg into a CLOSED month).
sql("DELETE FROM month_closes WHERE period IN ('2026-10', '2026-11')")
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at,
       closed_by, closed_at)
       SELECT COALESCE(MAX(id),0)+1, '2026-11', 1, 'CLOSED', '{}', 'seed',
              1, NOW(), 1, NOW() FROM month_closes""")
exec1 = guest()            # EX-01 executive (user 4)
exec2, exec2_id = ex02_client()   # second executive
finance = demo(3)          # FN-01 finance (user 3)
manager = demo(2)          # SM-03 manager

G103 = "/api/rental/g103"
ALL_CAPS = ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]


def create_account(client, code, account_type, bank, branch, atype, number,
                   holder, caps=ALL_CAPS, **extra):
    payload = {"account_code": code, "account_name": f"口座{code}",
               "account_type": account_type, "is_simulated": False,
               "bank_code": bank, "branch_code": branch,
               "bank_account_type": atype, "bank_account_number": number,
               "bank_account_holder": holder, "capabilities": caps}
    payload.update(extra)
    return client.call("POST", f"{G103}/fund-accounts", payload)


# --- account registration / masking / validation ---------------------------
status, body = create_account(exec1, "G103-A1", "OWNER_FUNDS", "0001",
                              "001", "ORDINARY", "1111111", "テストイチ")
check("A01 real account create 201, number masked to last 2 digits",
      status == 201 and body["bank_account_number"] == "*****11",
      str(body)[:200])
a1 = body["id"]
status, body = create_account(exec1, "G103-A2", "OWNER_FUNDS", "0002",
                              "002", "ORDINARY", "2222222", "テストニ")
a2 = body["id"] if status == 201 else 0
check("A02 second account 201", status == 201, str(body)[:160])
status, body = create_account(exec1, "G103-A3", "COMPANY_FUNDS", "0003",
                              "003", "CURRENT", "3333333", "テストサン")
a3 = body["id"] if status == 201 else 0
check("A03 company account 201", status == 201, str(body)[:160])
status, body = create_account(exec1, "G103-DUP", "OWNER_FUNDS", "0001",
                              "001", "ORDINARY", "1111111", "別名義")
check("A04 duplicate ACTIVE identity rejected with blockers",
      status == 422 and any("身份鍵" in b for b in blockers_of(body)),
      str(body)[:200])
status, body = create_account(exec1, "G103-BAD", "OWNER_FUNDS", "123",
                              "001", "ORDINARY", "1111111", "x")
check("A05 bad bank_code 422", status == 422, str(body)[:160])
status, body = exec1.call("POST", f"{G103}/fund-accounts", {
    "account_code": "G103-SIM", "account_name": "x",
    "account_type": "OWNER_FUNDS", "is_simulated": True,
    "bank_code": "0001"})
check("A06 simulated account with bank fields 422", status == 422,
      str(body)[:160])
status, body = manager.call("GET", f"{G103}/fund-accounts")
check("A07 manager sees name-only accounts",
      status == 200 and all("bank_account_number" not in a for a in body),
      str(body)[:160])
status, body = finance.call("GET", f"{G103}/fund-accounts/{a1}")
check("A08 detail carries derived balance + unreconciled count",
      status == 200 and body["ledger_balance"] == 0
      and body["unreconciled_count"] == 0, str(body)[:200])

# --- defaults: atomic swap, no dual default --------------------------------
status, body = exec1.call("POST", f"{G103}/fund-accounts/{a1}/set-default",
                          {"purpose": "COLLECT"})
check("A09 set default collect on A1", status == 200
      and body["is_default_collect"] is True, str(body)[:160])
status, body = exec1.call("POST", f"{G103}/fund-accounts/{a2}/set-default",
                          {"purpose": "COLLECT"})
check("A10 set default collect on A2 (atomic handover)",
      status == 200 and body["is_default_collect"] is True,
      str(body)[:160])
defaults = sql("""SELECT id FROM fund_accounts WHERE tenant_id=1
                  AND account_type='OWNER_FUNDS' AND is_default_collect=1""")
check("A11 exactly one OWNER_FUNDS collect default and it is A2",
      defaults == str(a2), defaults)
dual = sql("""SELECT COUNT(*) FROM (SELECT account_type FROM fund_accounts
              WHERE tenant_id=1 AND is_default_collect=1
              GROUP BY account_type HAVING COUNT(*)>1) d""")
check("A12 dual default is impossible in stored state", dual == "0", dual)
status, body = create_account(exec1, "G103-A4", "OWNER_FUNDS", "0004",
                              "004", "ORDINARY", "4444444", "テストヨン",
                              caps=[])
a4 = body["id"] if status == 201 else 0
check("A13 no-capability account 201", status == 201, str(body)[:160])
status, body = exec1.call("POST", f"{G103}/fund-accounts/{a4}/set-default",
                          {"purpose": "COLLECT"})
check("A14 default without CAN_COLLECT rejected with blockers",
      status == 422 and any("CAN_COLLECT" in b for b in blockers_of(body)),
      str(body)[:200])

# --- identity immutability after fund facts --------------------------------
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, management_contract_id,
        fund_category, entry_type, direction, amount, posting_date,
        accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'G103-SEED-A1', 'G103-SEED', {a1}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 50000, '2026-10-01', '2026-10-01',
                'fixture', 1, 4, 4)""")
a1_version = int(sql(f"SELECT version FROM fund_accounts WHERE id={a1}"))
status, body = exec1.call("PATCH", f"{G103}/fund-accounts/{a1}",
                          {"bank_code": "9999", "version": a1_version})
check("A15 bank identity change after fund facts blocked",
      status == 422 and any("銀行身份" in b for b in blockers_of(body)),
      str(body)[:200])
status, body = exec1.call("PATCH", f"{G103}/fund-accounts/{a1}",
                          {"bank_account_holder": "テストイチ改",
                           "version": a1_version})
check("A16 holder (non-identity) change allowed", status == 200
      and body["bank_account_holder"] == "テストイチ改", str(body)[:160])
check("A17 derived balance recomputed from facts = 50000",
      ledger_balance(a1) == 50000
      and finance.call("GET", f"{G103}/fund-accounts/{a1}")[1]
      ["ledger_balance"] == 50000)

# --- reveal: step-up, single use, audit without the number ------------------
status, body = exec1.call("GET", f"{G103}/fund-accounts/{a1}/reveal")
check("A18 reveal without step-up 403", status == 403, str(status))
sql("""UPDATE auth_sessions SET step_up_at =
       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
       WHERE user_id=4 AND revoked_at IS NULL""")
status, body = exec1.call("GET", f"{G103}/fund-accounts/{a1}/reveal")
check("A19 reveal with step-up returns the full number",
      status == 200 and body["bank_account_number"] == "1111111",
      str(body)[:160])
status, body = exec1.call("GET", f"{G103}/fund-accounts/{a1}/reveal")
check("A20 step-up is consumed: second reveal 403", status == 403,
      str(status))
leak = sql("""SELECT COUNT(*) FROM audit_events
              WHERE action='g103.fund_accounts.reveal'
                AND reason LIKE '%1111111%'""")
audit_hit = sql("""SELECT COUNT(*) FROM audit_events
                   WHERE action='g103.fund_accounts.reveal'
                     AND object_id=""" + str(a1))
check("A21 reveal audited once, number never in audit",
      leak == "0" and audit_hit == "1", f"leak={leak} hit={audit_hit}")

# --- same-nature transfer: instruction != occurrence, two legs, two days ---
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
        transaction_group_id, fund_account_id, management_contract_id,
        fund_category, entry_type, direction, amount, posting_date,
        accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'G103-SEED-A2', 'G103-SEED', {a2}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 30000, '2026-10-01', '2026-10-01',
                'fixture', 1, 4, 4)""")
sql(f"""INSERT INTO bank_transactions (tenant_id, fund_account_id,
        transaction_date, direction, amount, counterparty_name,
        dedup_status, status, created_by, updated_by)
        VALUES (1, {a2}, '2026-10-15', 'OUT', 10000, '振替', 'CLEAN',
                'IMPORTED', 4, 4)""")
txn_out_a2 = int(sql("SELECT MAX(id) FROM bank_transactions "
                     f"WHERE fund_account_id={a2}"))
sql(f"""INSERT INTO bank_transactions (tenant_id, fund_account_id,
        transaction_date, direction, amount, counterparty_name,
        dedup_status, status, created_by, updated_by)
        VALUES (1, {a1}, '2026-10-17', 'IN', 10000, '振替', 'CLEAN',
                'IMPORTED', 4, 4)""")
txn_in_a1 = int(sql("SELECT MAX(id) FROM bank_transactions "
                    f"WHERE fund_account_id={a1}"))
entries_before = int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
status, body = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": a2, "to_account_id": a1, "amount": 10000,
    "management_contract_id": 2, "fund_category": "UNALLOCATED",
    "reason": "同性質振替テスト", "idempotency_key": "g103-t1"})
t1 = body["id"] if status == 201 else 0
check("A22 transfer instruction created INSTRUCTED",
      status == 201 and body["status"] == "INSTRUCTED", str(body)[:200])
entries_after = int(sql("SELECT COUNT(*) FROM fund_ledger_entries"))
check("A23 instruction alone creates NO ledger entries",
      entries_after == entries_before,
      f"{entries_before} -> {entries_after}")
status, body = finance.call("POST", f"{G103}/transfers/{t1}/legs", {
    "leg": "OUT", "funds_date": "2026-10-15"})
check("A24 leg without evidence rejected with blockers",
      status == 422 and len(blockers_of(body)) >= 1, str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t1}/legs", {
    "leg": "OUT", "funds_date": "2026-10-15",
    "bank_transaction_id": txn_out_a2})
check("A25 OUT leg registered -> IN_TRANSIT",
      status == 201 and body["status"] == "IN_TRANSIT", str(body)[:200])
check("A26 balances after OUT leg only (A2 20000 / A1 50000)",
      ledger_balance(a2) == 20000 and ledger_balance(a1) == 50000,
      f"{ledger_balance(a2)}/{ledger_balance(a1)}")
status, body = finance.call("POST", f"{G103}/transfers/{t1}/legs", {
    "leg": "IN", "funds_date": "2026-10-17",
    "bank_transaction_id": txn_in_a1})
check("A27 IN leg on a different day -> COMPLETED",
      status == 201 and body["status"] == "COMPLETED", str(body)[:200])
pair = sql(f"""SELECT COUNT(*), COUNT(DISTINCT transaction_group_id)
               FROM fund_ledger_entries
               WHERE transaction_group_id =
                 (SELECT transaction_group_id FROM fund_transfer_instructions
                  WHERE id={t1})""")
check("A28 both legs share one transaction_group_id",
      pair == "2\t1", pair)
check("A29 balances after completion (A2 20000 / A1 60000)",
      ledger_balance(a2) == 20000 and ledger_balance(a1) == 60000,
      f"{ledger_balance(a2)}/{ledger_balance(a1)}")
status, body = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": a2, "to_account_id": a1, "amount": 10000,
    "management_contract_id": 2, "fund_category": "UNALLOCATED",
    "reason": "二重關聯テスト", "idempotency_key": "g103-t2"})
t2 = body["id"] if status == 201 else 0
status, body = finance.call("POST", f"{G103}/transfers/{t2}/legs", {
    "leg": "OUT", "funds_date": "2026-10-15",
    "bank_transaction_id": txn_out_a2})
check("A30 one bank transaction cannot serve two transfer legs",
      status == 422 and any("一つの振替腿" in b for b in blockers_of(body)),
      str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t2}/legs", {
    "leg": "OUT", "funds_date": "2026-11-15", "evidence_file_id": 1})
check("A31 leg into a CLOSED month rejected 423",
      status == 423, str(status))

# --- cross-nature conversion engine (carryover item 1) ----------------------
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by,
       updated_by)
       VALUES (1, 'G103-TF-1', 2, '2027-06-01', '2027-06-30', 0, 0, 5000,
               0, 0, 0, 0, 0, '{}', 'FINALIZED', 'REGULAR', 4, 4)""")
fact_id = sql("SELECT id FROM owner_settlements "
              "WHERE settlement_code='G103-TF-1'")
status, body = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": a1, "to_account_id": a3, "amount": 5000,
    "fund_category": "UNALLOCATED", "reason": "跨性质テスト",
    "idempotency_key": "g103-x0"})
check("A32 cross-nature without business fact rejected with blockers",
      status == 422 and any("業務事実" in b for b in blockers_of(body)),
      str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": a1, "to_account_id": a3, "amount": 5000,
    "management_contract_id": 2,
    "fund_category": "UNALLOCATED", "reason": "跨性质テスト",
    "business_ref": f"SETTLEMENT:{fact_id}", "idempotency_key": "g103-x1"})
x1 = body["id"] if status == 201 else 0
check("A33 cross-nature instruction with fact created",
      status == 201 and body["cross_nature"] is True, str(body)[:200])
sql(f"""INSERT INTO bank_transactions (tenant_id, fund_account_id,
        transaction_date, direction, amount, counterparty_name,
        dedup_status, status, created_by, updated_by)
        VALUES (1, {a1}, '2026-10-16', 'OUT', 5000, '振替', 'CLEAN',
                'IMPORTED', 4, 4)""")
txn_out_x = int(sql("SELECT MAX(id) FROM bank_transactions "
                    f"WHERE fund_account_id={a1} AND direction='OUT'"))
status, body = finance.call("POST", f"{G103}/transfers/{x1}/legs", {
    "leg": "OUT", "funds_date": "2026-10-16",
    "bank_transaction_id": txn_out_x})
check("A34 cross-nature leg before executive confirmation blocked",
      status == 422 and any("確認後" in b for b in blockers_of(body)),
      str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{x1}/confirm", {})
check("A35 confirmation by non-executive 403", status == 403,
      str(status))
status, body = exec1.call("POST", f"{G103}/transfers/{x1}/confirm", {})
check("A36 executive confirmation succeeds",
      status == 200 and body["status"] == "CONFIRMED", str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{x1}/legs", {
    "leg": "OUT", "funds_date": "2026-10-16",
    "bank_transaction_id": txn_out_x})
check("A37 OUT leg after confirmation", status == 201
      and body["status"] == "IN_TRANSIT", str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": a1, "to_account_id": a3, "amount": 1,
    "management_contract_id": 2,
    "fund_category": "UNALLOCATED", "reason": "額度超過テスト",
    "business_ref": f"SETTLEMENT:{fact_id}", "idempotency_key": "g103-x2"})
x2 = body["id"] if status == 201 else 0
status, body = exec1.call("POST", f"{G103}/transfers/{x2}/confirm", {})
check("A38 conversion beyond the fact's effective amount blocked",
      status == 422 and any("額度" in b for b in blockers_of(body)),
      str(body)[:200])
sql(f"""INSERT INTO bank_transactions (tenant_id, fund_account_id,
        transaction_date, direction, amount, counterparty_name,
        dedup_status, status, created_by, updated_by)
        VALUES (1, {a3}, '2026-10-18', 'IN', 5000, '振替', 'CLEAN',
                'IMPORTED', 4, 4)""")
txn_in_x = int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={a3}"))
status, body = finance.call("POST", f"{G103}/transfers/{x1}/legs", {
    "leg": "IN", "funds_date": "2026-10-18",
    "bank_transaction_id": txn_in_x})
check("A39 cross-nature IN leg completes the conversion",
      status == 201 and body["status"] == "COMPLETED", str(body)[:200])
check("A40 conversion balances (A1 55000 / A3 5000)",
      ledger_balance(a1) == 55000 and ledger_balance(a3) == 5000,
      f"{ledger_balance(a1)}/{ledger_balance(a3)}")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": a1, "to_account_id": a3, "amount": 100,
    "management_contract_id": 2,
    "posting_date": "2026-10-20", "reason": "x",
    "business_ref": f"SETTLEMENT:{fact_id}", "idempotency_key": "g103-pt"})
check("A41 g102 endpoint refuses cross-nature and points to g103 engine",
      status == 422 and "資金性質変換は本バッチでは無効" in str(body)
      and "g103/transfers" in str(body), str(body)[:240])

# --- reconciliations ---------------------------------------------------------
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": a1, "period_month": "2026-10-01"})
r1 = body["id"] if status == 201 else 0
check("A42 DRAFT generated; rule 3: balance undeterminable without files",
      status == 201 and body["statement_balance"] is None
      and body["ledger_balance"] == 55000, str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r1}/confirm",
                            {"bridge_items": []})
check("A43 confirm blocked when the bank balance cannot be determined",
      status == 422 and len(blockers_of(body)) >= 1, str(body)[:200])
sql(f"""INSERT INTO stored_files (tenant_id, storage_key, original_name,
        mime_type, size_bytes, sha256, uploaded_by, status,
        created_by, updated_by)
        VALUES (1, 'g103-evidence-1', 'stmt-oct.pdf', 'application/pdf',
                100, REPEAT('a', 64), 4, 'ACTIVE', 4, 4)""")
evidence_file = int(sql("SELECT MAX(id) FROM stored_files"))
sql(f"""INSERT INTO bank_statement_files (tenant_id, fund_account_id,
        file_id, file_hash, period_from, period_to, coverage_from,
        coverage_to, balance_as_of_date, row_count, total_in_amount,
        total_out_amount, closing_balance, status, idempotency_key,
        created_by, updated_by)
        VALUES (1, {a1}, {evidence_file}, REPEAT('b', 64), '2026-10-01',
                '2026-10-31', '2026-10-01', '2026-10-31', '2026-10-31',
                3, 60000, 5000, 55000, 'CONFIRMED',
                'g103-stmt-a1-oct', 4, 4)""")
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": a1, "period_month": "2026-10-01"})
r1 = body["id"] if status == 201 else r1
check("A44 rule 1: closing_balance on month-end date is adopted",
      status == 201 and body["statement_balance"] == 55000
      and body["balance_method"] == "RULE1_FILE_CLOSING",
      str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r1}/confirm",
                            {"bridge_items": []})
check("A45 reconciliation CONFIRMED with zero residual",
      status == 200 and body["status"] == "CONFIRMED"
      and body["difference_amount"] == 0, str(body)[:240])
status, body = finance.call("GET",
                            f"{G103}/reconciliations/close-gate"
                            f"?account_id={a1}&period_month=2026-10-01")
check("A46 close gate passes for the confirmed account/month",
      status == 200 and body["ok"] is True, str(body)[:200])

# residual + bridge discipline on A2 (ledger 20000 for 2026-10)
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": a2, "period_month": "2026-10-01",
    "statement_balance": 19000, "statement_evidence_file_id": evidence_file})
r2 = body["id"] if status == 201 else 0
check("A47 DRAFT with manual evidence balance 19000 vs ledger 20000",
      status == 201 and body["statement_balance"] == 19000
      and body["ledger_balance"] == 20000, str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r2}/confirm",
                            {"bridge_items": []})
check("A48 unexplained residual blocks confirmation",
      status == 422 and any("未説明残差" in b for b in blockers_of(body)),
      str(body)[:240])
entry_a2 = int(sql(f"""SELECT id FROM fund_ledger_entries
                       WHERE fund_account_id={a2} ORDER BY id LIMIT 1"""))
bridge = [{"direction": "LEDGER_ONLY", "amount": 1000,
           "fact_ref_type": "LEDGER_ENTRY", "fact_ref_id": entry_a2,
           "evidence_ref": f"stored_file:{evidence_file}",
           "expected_resolution": "翌月に銀行明細へ到達予定"}]
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r2}/confirm",
                            {"bridge_items": bridge})
check("A49 bridge confirmation without executive confirm blocked",
      status == 422 and any("executive" in b for b in blockers_of(body)),
      str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r2}/confirm",
                            {"bridge_items": bridge + bridge})
check("A50 one fact referenced by two bridge items blocked",
      status == 422 and any("同一の資金事実" in b
                            for b in blockers_of(body)), str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r2}/confirm",
                            {"bridge_items": bridge,
                             "executive_confirmed_by": 3})
check("A51 RW-4 M-19: requester-supplied executive_confirmed_by is "
      "rejected outright (deputized approval no longer exists)",
      status == 422 and "executive_confirmed_by" in str(body),
      str(body)[:240])
status, body = exec2.call("POST",
                          f"{G103}/reconciliations/{r2}/approve",
                          {"bridge_items": bridge})
check("A52a RW-4 M-19: a real executive approve call records the "
      "approval fact bound to revision/watermark/bridge",
      status == 200 and body.get("approved_by") == exec2_id,
      str(body)[:240])
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{r2}/confirm",
                            {"bridge_items": bridge})
check("A52 bridge confirmation succeeds on the bound executive "
      "approval fact",
      status == 200 and body["status"] == "CONFIRMED"
      and body["difference_amount"] == 0, str(body)[:240])

# --- auto-invalidation after a new fact in the confirmed month -------------
sql(f"""INSERT INTO bank_transactions (tenant_id, fund_account_id,
        transaction_date, direction, amount, counterparty_name,
        dedup_status, status, created_by, updated_by)
        VALUES (1, {a2}, '2026-10-20', 'OUT', 5000, '振替', 'CLEAN',
                'IMPORTED', 4, 4)""")
txn_out_t3 = int(sql("SELECT MAX(id) FROM bank_transactions "
                     f"WHERE fund_account_id={a2} AND direction='OUT'"))
sql(f"""INSERT INTO bank_transactions (tenant_id, fund_account_id,
        transaction_date, direction, amount, counterparty_name,
        dedup_status, status, created_by, updated_by)
        VALUES (1, {a1}, '2026-10-21', 'IN', 5000, '振替', 'CLEAN',
                'IMPORTED', 4, 4)""")
txn_in_t3 = int(sql("SELECT MAX(id) FROM bank_transactions "
                    f"WHERE fund_account_id={a1} AND direction='IN'"))
status, body = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": a2, "to_account_id": a1, "amount": 5000,
    "management_contract_id": 2, "fund_category": "UNALLOCATED",
    "reason": "照合失効テスト", "idempotency_key": "g103-t3"})
t3 = body["id"] if status == 201 else 0
status, body = finance.call("POST", f"{G103}/transfers/{t3}/legs", {
    "leg": "OUT", "funds_date": "2026-10-20",
    "bank_transaction_id": txn_out_t3})
check("A53 third transfer OUT leg (A2 now in transit)",
      status == 201 and body["status"] == "IN_TRANSIT", str(body)[:200])

# --- close blockers, itemised ------------------------------------------------
a2_version = int(sql(f"SELECT version FROM fund_accounts WHERE id={a2}"))
status, body = exec1.call("POST", f"{G103}/fund-accounts/{a2}/close",
                          {"version": a2_version})
close_blockers = blockers_of(body)
check("A54 close blocked by in-transit transfer",
      status == 422 and any("在途振替" in b for b in close_blockers),
      str(body)[:300])
check("A55 close blocked by remaining balance",
      any("残高" in b for b in close_blockers), str(body)[:300])
check("A56 close blocked by default designation",
      any("デフォルト" in b for b in close_blockers), str(body)[:300])
status, body = finance.call("POST", f"{G103}/transfers/{t3}/legs", {
    "leg": "IN", "funds_date": "2026-10-21",
    "bank_transaction_id": txn_in_t3})
check("A57 IN leg lands in A1's confirmed month",
      status == 201 and body["status"] == "COMPLETED", str(body)[:200])
recon_status = sql(f"""SELECT status FROM fund_account_reconciliations
                       WHERE id={r1}""")
check("A58 confirmed reconciliation auto-INVALIDATED by the new fact",
      recon_status == "INVALIDATED", recon_status)
status, body = finance.call("GET",
                            f"{G103}/reconciliations/close-gate"
                            f"?account_id={a1}&period_month=2026-10-01")
check("A59 close gate now blocks A1/2026-10",
      status == 200 and body["ok"] is False
      and len(body["blockers"]) >= 1, str(body)[:200])

# --- clean close + CLOSED identity disposition -------------------------------
a4_version = int(sql(f"SELECT version FROM fund_accounts WHERE id={a4}"))
status, body = exec1.call("POST", f"{G103}/fund-accounts/{a4}/close",
                          {"version": a4_version})
check("A60 clean account closes", status == 200
      and body["status"] == "CLOSED", str(body)[:200])
status, body = create_account(exec1, "G103-A5", "OWNER_FUNDS", "0004",
                              "004", "ORDINARY", "4444444", "テストヨン")
check("A61 recreating a CLOSED identity without disposition blocked",
      status == 422 and any("処置完了" in b for b in blockers_of(body)),
      str(body)[:240])
status, body = create_account(
    exec1, "G103-A5", "OWNER_FUNDS", "0004", "004", "ORDINARY", "4444444",
    "テストヨン", identity_disposition_ref="evidence:disposition-a4-2026")
check("A62 recreating with disposition evidence succeeds",
      status == 201, str(body)[:200])

print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
sys.exit(len(FAILURES))
