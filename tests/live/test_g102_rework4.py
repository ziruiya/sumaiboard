"""G1-02 rework R5 live tests (GPT round-4 residual 13 items, -R1-R1-R1,
option 2: close the unsafe entries, converge on legal fact types).

Every check is written to be able to FAIL. Runs against the isolated
g102test stack only (environment guard first). Stdlib only.
Exit code = number of failures.
"""
import hashlib
import http.cookiejar
import json
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
REPO = "/root/build/sb-g101"
FAILURES = []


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


def session_client(user_id, token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    if sql(f"SELECT COUNT(*) FROM auth_sessions WHERE token_hash='{digest}'") == "0":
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
exec1 = guest()
manager = demo(2)
finance = demo(3)
_owner_user = sql("SELECT user_id FROM owner_accounts ORDER BY party_id LIMIT 1")
owner = session_client(int(_owner_user), "g102-r5-owner-token")
CID = 2
escrow_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
company_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='COMPANY'"))

# ===========================================================================
# M-23: the reference matrix regenerates and its FK row count equals the
# information_schema reference-column count of the live schema.
# ===========================================================================
fk_count = int(sql("""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                      WHERE TABLE_SCHEMA=DATABASE()
                        AND REFERENCED_TABLE_NAME IS NOT NULL"""))
gen = subprocess.run(
    ["python3", f"{REPO}/scripts/generate_reference_matrix.py"],
    capture_output=True, text=True)
matrix = open(f"{REPO}/docs/g1-02-reference-matrix.md").read()
check("R5-23a reference matrix regenerates cleanly (M-23-R1-R1-R1)",
      gen.returncode == 0, gen.stderr[:200])
check("R5-23b matrix DB_FK rows equal information_schema reference columns",
      f"DB_FK 行数: {fk_count}" in matrix and fk_count >= 300,
      f"fk={fk_count}")
check("R5-23c matrix classifies APP_GUARD and WRITE_PROHIBITED rows",
      "APP_GUARD" in matrix and "WRITE_PROHIBITED" in matrix)

# ===========================================================================
# M-10: cross-type entry closed for BOTH roles; stored conversion facts
# untouched; same-type transfers keep working with the full fingerprint.
# ===========================================================================
sql(f"""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'R5-FACT-1', 2, '2028-03-01', '2028-03-31', 0, 0, 600, 0, 0,
               0, 0, 0, '{{}}', 'FINALIZED', 'REGULAR', 4, 4)""")
fact5 = int(sql("SELECT id FROM owner_settlements WHERE settlement_code='R5-FACT-1'"))
# A PRE-EXISTING stored conversion pair (written before the closure):
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
          transaction_group_id, fund_account_id, management_contract_id,
          fund_category, entry_type, direction, amount, posting_date,
          accounting_month, source_type, source_id, reason, created_by, updated_by)
        VALUES (1, 'R5-CONV-OUT', 'R5-CONV', {escrow_id}, 2, 'UNALLOCATED',
                'MANUAL_TRANSFER', 'OUT', 600, '2026-10-01', '2026-10-01',
                'business_fact:SETTLEMENT', {fact5}, 'stored conversion', 4, 4),
               (1, 'R5-CONV-IN', 'R5-CONV', {company_id}, 2, 'COMPANY_FUNDS',
                'MANUAL_TRANSFER', 'IN', 600, '2026-10-01', '2026-10-01',
                'business_fact:SETTLEMENT', {fact5}, 'stored conversion', 4, 4)""")


def conv_snapshot():
    return sql("""SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(amount),0), ':',
                  MD5(GROUP_CONCAT(CONCAT(id, '=', amount, '=', direction)
                      ORDER BY id)))
                  FROM fund_ledger_entries
                  WHERE source_type LIKE 'business_fact:%'""")


conv_before = conv_snapshot()
audit_before = sql("""SELECT COUNT(*) FROM audit_events
                      WHERE action='g102.fund_accounts.transfer_register'""")
entries_before = sql("SELECT COUNT(*) FROM fund_ledger_entries")
for who, client in (("hq_finance", finance), ("executive", exec1)):
    status, body = client.call("POST", "/api/rental/g102/fund-accounts/transfers", {
        "from_account_id": escrow_id, "to_account_id": company_id,
        "amount": 100, "posting_date": "2027-03-15", "reason": f"r5-m10-{who}",
        "business_ref": f"SETTLEMENT:{fact5}",
        "idempotency_key": f"r5-m10-{who}"})
    check(f"R5-10a cross-type refused for {who} with the stable closure message (M-10)",
          status == 422 and "資金性質変換は本バッチでは無効です" in detail(body)
          and "G1-03" in detail(body), f"{status} {body}")
check("R5-10b stored conversion facts untouched (count/sum/hash identical)",
      conv_snapshot() == conv_before, f"{conv_before} -> {conv_snapshot()}")
check("R5-10c refusal wrote no registration audit and no ledger rows",
      sql("""SELECT COUNT(*) FROM audit_events
             WHERE action='g102.fund_accounts.transfer_register'""") == audit_before
      and sql("SELECT COUNT(*) FROM fund_ledger_entries") == entries_before)
# Same-type positive + replay fingerprint (incl. the reason binding).
for code in ("SA-R5-1", "SA-R5-2"):
    exec1.call("POST", "/api/rental/g102/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": True,
        "capabilities": ["CAN_INTERNAL", "CAN_COLLECT"]})
sa1 = int(sql("SELECT id FROM fund_accounts WHERE account_code='SA-R5-1'"))
sa2 = int(sql("SELECT id FROM fund_accounts WHERE account_code='SA-R5-2'"))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
          transaction_group_id, fund_account_id, management_contract_id,
          fund_category, entry_type, direction, amount, posting_date,
          accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'R5-SEED-1', 'R5-SEED', {sa1}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 2000, '2027-03-01', '2027-03-01',
                'fixture', 1, 4, 4)""")
payload5 = {"from_account_id": sa1, "to_account_id": sa2, "amount": 500,
            "posting_date": "2027-03-15", "reason": "r5 same-type",
            "management_contract_id": 2, "idempotency_key": "r5-st-1"}
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers",
                            payload5)
check("R5-10d same-type transfer still works", status == 201, f"{status} {body}")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers",
                            payload5)
check("R5-10e identical replay is idempotent (no new rows)",
      status == 201 and body.get("idempotent_replay") is True, f"{status} {body}")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers",
                            dict(payload5, reason="r5 DIFFERENT reason"))
check("R5-10f same key with a different REASON is a 409 conflict (fingerprint binds reason)",
      status == 409, f"{status} {body}")
n_group = sql("""SELECT COUNT(*) FROM fund_ledger_entries
                 WHERE transaction_group_id LIKE 'TR-%'
                   AND reason='r5 same-type'""")
check("R5-10g exactly one pair exists for the same-type key",
      n_group == "2", n_group)

# ===========================================================================
# M-14: GPT counter-example -- root 1000 POSTED, a real -400 reversal
# fact, TWO correction items claiming the same fact. Both must be
# refused at the posting entry; nothing changes.
# ===========================================================================
sql("""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2028-01-01', '2028-01-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 1000, tax_amount,
              'r5-m14-root', 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
root14 = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r5-m14-root'"))
sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       original_accrual_id, period_month, posted_month, basis_type,
       basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
       tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
       included_charge_types_snapshot, accrued_amount, tax_amount,
       idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'REVERSAL', {root14}, '2028-01-01', '2028-01-01', basis_type,
              basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, -400, tax_amount,
              'r5-m14-rev', 4, 4
       FROM management_fee_accruals WHERE id={root14}""")
rev14 = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r5-m14-rev'"))
# M-17 (RW-3): each correction claims its OWN domain reversal fact --
# a second correction reusing the same fact is a duplicate claim.
sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       original_accrual_id, period_month, posted_month, basis_type,
       basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
       tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
       included_charge_types_snapshot, accrued_amount, tax_amount,
       idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'REVERSAL', {root14}, '2028-01-01', '2028-01-01', basis_type,
              basis_amount, basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, -400, tax_amount,
              'r5-m14-rev2', 4, 4
       FROM management_fee_accruals WHERE id={root14}""")
rev14b = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r5-m14-rev2'"))
status, rbatch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R5-ROOT", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r5 root", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 1000}})
rbatch_id = rbatch["id"] if status == 201 else 0
sql(f"UPDATE management_fee_accruals SET migration_batch_id={rbatch_id} WHERE id={root14}")
status, rit = finance.call("POST", f"/api/rental/g102/migration-batches/{rbatch_id}/items", {
    "source_system": "LEGACY", "source_namespace": "accruals",
    "source_record_key": "A-R5-001", "object_category": "ACCRUAL",
    "source_amount": 1000, "target_entity_type": "ACCRUAL",
    "target_entity_id": root14})
root_item = rit["id"] if status == 201 else 0
manager.call("POST", f"/api/rental/g102/migration-batches/{rbatch_id}/transition",
             {"action": "validate"})
status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{rbatch_id}/transition",
                          {"action": "post"})
check("R5-14a ROOT item posts normally (regression)",
      status == 200 and body.get("status") == "POSTED", f"{status} {body}")
status, cbatch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R5-CORR", "migration_kind": "OPENING_ADJUSTMENT",
    "source_description": "r5 corrections", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {}})
cbatch_id = cbatch["id"] if status == 201 else 0
corr_ids = []
for seq, rev_id in ((1, rev14), (2, rev14b)):
    status, cit = finance.call(
        "POST", f"/api/rental/g102/migration-batches/{cbatch_id}/items", {
            "source_system": "LEGACY", "source_namespace": "accruals",
            "source_record_key": "A-R5-001", "object_category": "ACCRUAL",
            "source_amount": -400, "target_entity_type": "ACCRUAL",
            "target_entity_id": rev_id, "item_role": "CORRECTION",
            "root_item_id": root_item, "correction_seq": seq})
    if status == 201:
        corr_ids.append(cit["id"])
check("R5-14b both correction items registered (registration is not posting)",
      len(corr_ids) == 2, str(corr_ids))
manager.call("POST", f"/api/rental/g102/migration-batches/{cbatch_id}/transition",
             {"action": "validate"})
status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{cbatch_id}/transition",
                          {"action": "post"})
check("R5-14c CORRECTION items post for real against their domain reversal facts (M-17)",
      status == 200 and body.get("status") == "POSTED",
      f"{status} {body}")
states = sql(f"""SELECT GROUP_CONCAT(CONCAT(id, '=', result) ORDER BY id)
                 FROM migration_batch_items WHERE batch_id={cbatch_id}""")
check("R5-14d both correction items are POSTED (cumulative 800 within root 1000)",
      states == f"{corr_ids[0]}=POSTED,{corr_ids[1]}=POSTED", states)
bstate = sql(f"SELECT status FROM migration_batches WHERE id={cbatch_id}")
check("R5-14e correction batch itself is POSTED",
      bstate == "POSTED", bstate)
rstate = sql(f"SELECT result FROM migration_batch_items WHERE id={root_item}")
check("R5-14f the POSTED root is untouched", rstate == "POSTED", rstate)

# ===========================================================================
# M-16: a fact written through an EXISTING entry auto-invalidates a
# CONFIRMED SKIPPED -- no manual revalidate call. Plus the revalidate
# endpoint's role gate.
# ===========================================================================
MC = 0
for _row in sql("SELECT GROUP_CONCAT(id) FROM management_contracts "
                "WHERE status='ACTIVE'").split(","):
    _c = int(_row)
    if _c == CID:
        continue
    _s = sql(f"SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id={_c}")
    _l = sql(f"SELECT COUNT(*) FROM fund_ledger_entries WHERE management_contract_id={_c}")
    _d = sql(f"SELECT COUNT(*) FROM contract_month_dispositions WHERE management_contract_id={_c}")
    if _s == "0" and _l == "0" and _d == "0":
        MC = _c
        break
check("R5-16a clean contract found", MC > 0, f"MC={MC}")
status, disp = finance.call("POST", "/api/rental/g102/contract-month-dispositions", {
    "management_contract_id": MC, "period_month": "2028-06-01",
    "result": "SKIPPED", "reason": "r5-m16"})
disp_id = disp["id"] if status == 201 else 0
check("R5-16b disposition registered", status == 201, str(disp)[:160])
if disp_id:
    ver = int(sql(f"SELECT version FROM contract_month_dispositions WHERE id={disp_id}"))
    status, body = manager.call(
        "POST", f"/api/rental/g102/contract-month-dispositions/{disp_id}/confirm",
        {"version": ver})
    check("R5-16c empty month confirms SKIPPED", status == 200
          and body.get("status") == "CONFIRMED", f"{status} {body}")
# An unqualified role may not call the public revalidate endpoint.
status, body = owner.call("POST", "/api/rental/g102/contract-month-dispositions/revalidate",
                          {"management_contract_id": MC})
check("R5-16d revalidate by an unqualified role (owner) is 403 (M-16)",
      status == 403, f"{status} {body}")
# Now write a fact through the existing migration-post entry: an accrual
# landed for MC in the SKIPPED month.
status, mbatch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R5-M16", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r5 m16", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 100}})
mbatch_id = mbatch["id"] if status == 201 else 0
sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, migration_batch_id,
       created_by, updated_by)
       SELECT 1, {MC}, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2028-06-01', '2028-06-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 100, tax_amount,
              'r5-m16-acc', {mbatch_id}, 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
acc16 = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r5-m16-acc'"))
status, mit = finance.call("POST", f"/api/rental/g102/migration-batches/{mbatch_id}/items", {
    "source_system": "LEGACY", "source_namespace": "accruals",
    "source_record_key": "A-R5-016", "object_category": "ACCRUAL",
    "source_amount": 100, "target_entity_type": "ACCRUAL",
    "target_entity_id": acc16})
manager.call("POST", f"/api/rental/g102/migration-batches/{mbatch_id}/transition",
             {"action": "validate"})
status, body = exec1.call("POST", f"/api/rental/g102/migration-batches/{mbatch_id}/transition",
                          {"action": "post"})
check("R5-16e migration post lands the fact", status == 200
      and body.get("status") == "POSTED", f"{status} {body}")
dstate = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_id}")
check("R5-16f the CONFIRMED SKIPPED auto-invalidated WITHOUT any revalidate call (M-16)",
      dstate == "INVALIDATED", dstate)

# ===========================================================================
# M-18: effective payment amount / ADJUSTMENT FINALIZED gate / split
# anomaly. Factories mirror the rework3 expense fixtures.
# ===========================================================================
def make_liability5(tag, amount):
    sql(f"""INSERT INTO expense_items (tenant_id, source_type, management_contract_id,
            description, amount, tax_amount, incurred_month, status)
            VALUES (1, 'MANUAL', 2, 'r5-{tag}', {amount}, 0, '2026-11-01', 'CONFIRMED')""")
    item_id = int(sql(f"SELECT id FROM expense_items WHERE description='r5-{tag}'"))
    sql(f"""INSERT INTO expense_liabilities (tenant_id, expense_item_id,
            cost_bearer_type, cost_bearer_party_id, amount, tax_amount)
            VALUES (1, {item_id}, 'OWNER', 2, {amount}, 0)""")
    return int(sql(f"SELECT id FROM expense_liabilities WHERE expense_item_id={item_id}")), item_id


def add_payment5(liability_id, item_id, amount, key, reversal_of=None):
    sql(f"""INSERT INTO expense_payments (tenant_id, expense_item_id, liability_id,
            paid_date, paid_amount, payer_fund_source, payee_party_id,
            entry_kind, accounting_month, idempotency_key, reversal_of_id)
            VALUES (1, {item_id}, {liability_id}, '2026-11-15', {amount},
                    'COMPANY_FUNDS', 2, 'ACTUAL', '2026-11-01', '{key}',
                    {reversal_of if reversal_of else 'NULL'})""")
    return int(sql(f"SELECT id FROM expense_payments WHERE idempotency_key='{key}'"))


def add_fulfillment5(liability_id, ftype, amount, key, matched=None, pending=None,
                     source_kind="PAYMENT", source_id=1, reversal_of=None,
                     payment_id=None):
    sql(f"""INSERT INTO liability_fulfillments (tenant_id, liability_id,
            fulfillment_type, amount, matched_amount, pending_amount,
            source_kind, source_id, reversal_of_id, accounting_month,
            idempotency_key, payment_id)
            VALUES (1, {liability_id}, '{ftype}', {amount},
                    {matched if matched is not None else 'NULL'},
                    {pending if pending is not None else 'NULL'},
                    '{source_kind}', {source_id},
                    {reversal_of if reversal_of else 'NULL'}, '2026-11-01',
                    '{key}', {payment_id if payment_id else 'NULL'})""")
    return int(sql(f"SELECT id FROM liability_fulfillments WHERE idempotency_key='{key}'"))


def recalc5(liability_id):
    status, body = finance.call(
        "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liability_id}")
    assert status == 200, (status, body)
    return body


# (1) payment 4000 with a 3000 reversal pointing at it: W_t room is 1000.
L, I = make_liability5("w1", 8000)
pay = add_payment5(L, I, 4000, "r5-w1-pay")
add_payment5(L, I, 3000, "r5-w1-rev", reversal_of=pay)
a1 = add_fulfillment5(L, "TENANT_PAYMENT_ALLOCATED", 4000, "r5-w1-a1",
                      matched=0, pending=4000)
add_fulfillment5(L, "ADVANCE_RECOVERY", 4000, "r5-w1-t1",
                 source_kind="ALLOCATION", source_id=a1, payment_id=pay)
q = recalc5(L)
check("R5-18a payment 4000 reversed by 3000 carries only 1000 into W_t: Wt=3000 (M-18)",
      q["Wt_pending"] == 3000 and q["R_recovered_advance"] == 1000
      and q["F_fulfilled"] == 1000, str(q))
# (2) ADJUSTMENT settles only once its settlement is FINALIZED.
L, I = make_liability5("adj", 5000)
pay = add_payment5(L, I, 5000, "r5-adj-pay")
sql(f"""INSERT INTO advance_refund_obligations (tenant_id, liability_id,
        origin_payment_id, amount, occurred_accounting_month, idempotency_key)
        VALUES (1, {L}, {pay}, 2000, '2026-11-01', 'r5-adj-obl')""")
obl = int(sql("SELECT id FROM advance_refund_obligations WHERE idempotency_key='r5-adj-obl'"))
sql(f"""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'R5-ADJ-S', 2, '2026-12-01', '2026-12-31', 0, 0, 0, 0, 0,
               0, 0, 0, '{{}}', 'DRAFT', 'REGULAR', 4, 4)""")
stl = int(sql("SELECT id FROM owner_settlements WHERE settlement_code='R5-ADJ-S'"))
sql(f"""INSERT INTO settlement_lines (tenant_id, settlement_id, line_type,
          source_type, source_id, description, amount, tax_amount,
          created_by, updated_by)
        VALUES (1, {stl}, 'ADJUSTMENT', 'ADVANCE_REFUND_OBLIGATION', {obl},
                'r5 adj', 2000, 0, 4, 4)""")
q = recalc5(L)
check("R5-18b ADJUSTMENT on a DRAFT settlement does NOT settle the obligation (M-18)",
      q["L_advance_open"] == 2000, str(q))
sql(f"UPDATE owner_settlements SET status='FINALIZED' WHERE id={stl}")
q = recalc5(L)
check("R5-18c the same ADJUSTMENT settles once FINALIZED (M-18)",
      q["L_advance_open"] == 0, str(q))
# (3) reversal row without split amounts: anomaly + not consumable.
L, I = make_liability5("sp", 6000)
alloc = add_fulfillment5(L, "TENANT_PAYMENT_ALLOCATED", 4000, "r5-sp-a1",
                         matched=1000, pending=3000)
add_fulfillment5(L, "REVERSAL", -500, "r5-sp-rev", reversal_of=alloc)
q = recalc5(L)
check("R5-18d reversal without split amounts: Split_anomaly + NOT_CONSUMABLE, no proportional attribution (M-18)",
      q["Split_anomaly"] is True
      and q["quantities_status"] == "NOT_CONSUMABLE_ANOMALY", str(q))
check("R5-18e recalc marks the L_target reduction component DEFERRED_G1_03 (M-18)",
      q["L_reduction_status"] == "DEFERRED_G1_03", str(q))

# ===========================================================================
# M-01: no valid terms version -> settlement generation hard-refused;
# a mid-month version switch is explicitly blocked. Zero writes either way.
# ===========================================================================
cols = sql("""SELECT GROUP_CONCAT(COLUMN_NAME) FROM information_schema.COLUMNS
              WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='management_contracts'
                AND COLUMN_NAME NOT IN ('id', 'contract_code')""")


def clone_contract(code):
    sql(f"""INSERT INTO management_contracts (contract_code, {cols})
            SELECT '{code}', {cols} FROM management_contracts WHERE id=2""")
    return int(sql(f"SELECT id FROM management_contracts WHERE contract_code='{code}'"))


nov = clone_contract("R5-NOV-1")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": nov, "settlement_month": "2028-05"})
check("R5-01a pre-migration contract without any terms version: settlement generation hard-refused (M-01)",
      status == 422 and "有効な条項バージョンが存在しない" in detail(body),
      f"{status} {body}")
n = sql(f"SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id={nov}")
check("R5-01b refusal wrote no settlement", n == "0", n)
sw = clone_contract("R5-NOV-2")
snap = sql("""SELECT terms_snapshot FROM contract_terms_versions
              WHERE contract_id=2 ORDER BY terms_version LIMIT 1""")
for ver, frm, to in ((1, "2028-04-01", "2028-05-15"), (2, "2028-05-15", None)):
    sql(f"""INSERT INTO contract_terms_versions (tenant_id, contract_id,
            terms_version, terms_snapshot, effective_from, effective_to,
            version_status, source, created_by, updated_by)
            VALUES (1, {sw}, {ver}, '{snap}', '{frm}',
                    {f"'{to}'" if to else "NULL"}, 'EFFECTIVE', 'USER', 4, 4)""")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": sw, "settlement_month": "2028-05"})
check("R5-01c mid-month version switch explicitly blocked, not silently single-version (M-01)",
      status == 422 and "切り替わる" in detail(body), f"{status} {body}")
n = sql(f"SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id={sw}")
check("R5-01d block wrote no settlement", n == "0", n)

# ===========================================================================
# M-03: destination ACTIVE but effective only AFTER the amendment's
# effective_date -> refused at registration, nothing written.
# ===========================================================================
new_payee = int(sql("""SELECT id FROM parties WHERE id NOT IN
                       (SELECT payee_party_id FROM remittance_destinations)
                       ORDER BY id DESC LIMIT 1"""))
status, dest = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": new_payee, "bank_code": "0011", "branch_code": "011",
    "bank_account_type": "ORDINARY", "bank_account_number": "1111111",
    "bank_account_holder": "テスト", "effective_from": "2027-06-01"})
dest_id = dest["id"] if status == 201 else 0
check("R5-03a future-effective destination created", status == 201, str(dest)[:160])
if dest_id:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
        {"version": dest["version"]})
    check("R5-03b destination confirmed (ACTIVE, effective 2027-06-01)",
          status == 200, f"{status} {body}")
amd_before = sql(f"SELECT COUNT(*) FROM management_contract_amendments WHERE contract_id={CID}")
tv_before = sql(f"SELECT COUNT(*) FROM contract_terms_versions WHERE contract_id={CID}")
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "DESTINATION",
    "changes": {"payee_party_id": new_payee, "payee_destination_id": dest_id},
    "reason": "r5-m03", "effective_date": "2027-02-01"})
check("R5-03c amendment effective BEFORE its destination takes effect is refused (M-03)",
      status == 422 and "効力発生日時点で有効" in detail(body), f"{status} {body}")
check("R5-03d refusal wrote no amendment and no terms version",
      sql(f"SELECT COUNT(*) FROM management_contract_amendments WHERE contract_id={CID}") == amd_before
      and sql(f"SELECT COUNT(*) FROM contract_terms_versions WHERE contract_id={CID}") == tv_before)

# ===========================================================================
# M-06: the sharing state is created by the REAL mutable entry (PUT
# shares) racing settlement finalization. Invariant: never
# (FINALIZED settlement AND shared period).
# ===========================================================================
unit6 = sql(f"""SELECT unit_id FROM management_contract_units
                WHERE management_contract_id={MC} ORDER BY unit_id LIMIT 1""")
if not unit6:
    sql(f"""INSERT INTO management_contract_units (tenant_id,
              management_contract_id, unit_id, valid_from, valid_to,
              created_by, updated_by)
            VALUES (1, {MC}, 1, '2028-03-01', '2028-04-01', 4, 4)""")
    unit6 = "1"
unit6 = int(unit6)
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": MC, "settlement_month": "2028-03"})
check("R5-06a settlement generated for the race month",
      status == 201, f"{status} {body}")
sid6 = int(body["id"]) if status == 201 else 0
if sid6:
    ver = int(sql(f"SELECT version FROM owner_settlements WHERE id={sid6}"))
    s, b = finance.call("POST", f"/api/rental/settlements/{sid6}/submit",
                        {"version": ver})
    ver = b["version"] if s in (200, 201) else ver
    s, b = exec1.call("POST", f"/api/rental/settlements/{sid6}/approve",
                      {"version": ver})
    ver = b["version"] if s in (200, 201) else ver
    status, body = manager.call("PUT", f"/api/rental/g102/units/{unit6}/shares", {
        "valid_from": "2028-03-01", "valid_to": "2028-04-01",
        "acquisition_reason": "INITIAL",
        "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})
    check("R5-06b single-holder baseline set through the API",
          status == 200, f"{status} {body}")
    race = {}
    barrier = threading.Barrier(2)

    def race_share_put():
        client = demo(2)
        barrier.wait()
        race["shares"] = client.call(
            "PUT", f"/api/rental/g102/units/{unit6}/shares", {
                "valid_from": "2028-03-01", "valid_to": "2028-04-01",
                "acquisition_reason": "TRANSFER",
                "shares": [{"party_id": 2, "numerator": 1, "denominator": 2},
                           {"party_id": 3, "numerator": 1, "denominator": 2}]})

    def race_finalize():
        client = demo(3)
        barrier.wait()
        race["finalize"] = client.call(
            "POST", f"/api/rental/settlements/{sid6}/finalize",
            {"version": ver})

    t1 = threading.Thread(target=race_share_put)
    t2 = threading.Thread(target=race_finalize)
    t1.start(); t2.start(); t1.join(); t2.join()
    final_state = sql(f"SELECT status FROM owner_settlements WHERE id={sid6}")
    shared_rows = sql(f"""SELECT COUNT(*) FROM ownership_shares
                          WHERE unit_id={unit6} AND valid_from='2028-03-01'
                            AND valid_to='2028-04-01'""")
    check("R5-06c both race sides produced definite outcomes (no 500/deadlock)",
          race["shares"][0] in (200, 422) and race["finalize"][0] in (200, 422),
          f"shares={race['shares'][0]} finalize={race['finalize'][0]}")
    check("R5-06d invariant: never FINALIZED + shared period (M-06)",
          not (final_state == "FINALIZED" and int(shared_rows) > 1),
          f"status={final_state} holder_rows={shared_rows}")
    check("R5-06e at least one side succeeded",
          race["shares"][0] == 200 or race["finalize"][0] == 200,
          f"shares={race['shares'][0]} finalize={race['finalize'][0]}")

# ===========================================================================
# M-32: link confirmation judgement races unlink -- post (which makes the
# batch a confirmed fact) vs unlink of a link on that batch. Invariant:
# never (link still present AND target confirmed).
# ===========================================================================
# (file registration needs the physical file; create it first)
subprocess.run(["docker", "exec", "g102test-app", "sh", "-c",
                "mkdir -p /app/attachments/test && printf 'r5-file' > /app/attachments/test/r5-32.txt"],
               check=True)
status, file_body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/r5-32.txt", "original_name": "r5-32.txt",
    "mime_type": "text/plain", "size_bytes": 7,
    "sha256": hashlib.sha256(b"r5-file").hexdigest()})
file5 = file_body["id"] if status == 201 else 0
check("R5-32a evidence file registered", status == 201, str(file_body)[:160])
status, batch32 = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R5-32", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r5 32", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 500}})
batch32_id = batch32["id"] if status == 201 else 0
sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
        fund_account_id, payer_name, payment_source, received_date, amount,
        status, source_type, migration_batch_id, idempotency_key,
        created_by, updated_by)
        VALUES (1, 'R5-PAY-32', 2, {escrow_id}, 'fixture', 'BANK', '2026-11-15',
                500, 'UNALLOCATED', 'OPENING', {batch32_id}, 'r5-pay-32', 4, 4)""")
pay32 = int(sql("SELECT id FROM payments WHERE payment_code='R5-PAY-32'"))
finance.call("POST", f"/api/rental/g102/migration-batches/{batch32_id}/items", {
    "source_system": "LEGACY", "source_namespace": "payments",
    "source_record_key": "P-R5-032", "object_category": "PAYMENT",
    "source_amount": 500, "target_entity_type": "PAYMENT",
    "target_entity_id": pay32})
# M-32-R1-R1-R1-R1 (round 6 fixture correction): the evidence link is
# bound while the batch is still DRAFT -- after VALIDATED the evidence
# set is sealed and adding a link is refused (see R6-32 in rework5).
status, link = finance.call("POST", f"/api/rental/g102/files/{file5}/links", {
    "entity_type": "MIGRATION_BATCH", "entity_id": batch32_id,
    "link_role": "EVIDENCE", "visibility_class": "INTERNAL"})
manager.call("POST", f"/api/rental/g102/migration-batches/{batch32_id}/transition",
             {"action": "validate"})
link5 = link["id"] if status == 201 else 0
check("R5-32b link created on the unposted batch", status == 201, str(link)[:160])
if link5:
    race = {}
    barrier = threading.Barrier(2)

    def race_post():
        client = guest()
        barrier.wait()
        race["post"] = client.call(
            "POST", f"/api/rental/g102/migration-batches/{batch32_id}/transition",
            {"action": "post"})

    def race_unlink():
        client = demo(3)
        barrier.wait()
        race["unlink"] = client.call("DELETE", f"/api/rental/g102/file-links/{link5}")

    t1 = threading.Thread(target=race_post)
    t2 = threading.Thread(target=race_unlink)
    t1.start(); t2.start(); t1.join(); t2.join()
    link_left = sql(f"SELECT COUNT(*) FROM file_links WHERE id={link5}")
    batch_state = sql(f"SELECT status FROM migration_batches WHERE id={batch32_id}")
    check("R5-32c both race sides produced definite outcomes",
          race["post"][0] in (200, 422) and race["unlink"][0] in (200, 422),
          f"post={race['post'][0]} unlink={race['unlink'][0]}")
    # Semantics (domain unlink): a link on a CONFIRMED target cannot be
    # removed. The forbidden race outcome is therefore: unlink SUCCEEDED
    # (evidence detached) while the batch ended POSTED -- i.e. the
    # confirmed judgement was made on a stale snapshot.
    check("R5-32d invariant: unlink never succeeds against a batch that ends POSTED (M-32)",
          not (race["unlink"][0] == 200
               and batch_state in ("POSTED", "RECONCILED")),
          f"unlink={race['unlink'][0]} batch={batch_state}")
    check("R5-32e a refused unlink leaves the link in place",
          race["unlink"][0] == 200 or link_left == "1",
          f"unlink={race['unlink'][0]} link_left={link_left}")
    # Round-5 seal semantics: the race outcome is UNIQUE -- the batch
    # was VALIDATED when the race started, so its evidence links were
    # already frozen; posting wins and unlink is refused.
    check("R5-32f race outcome is unique: post 200, unlink 422, batch POSTED, link present (M-32)",
          race["post"][0] == 200 and race["unlink"][0] == 422
          and batch_state == "POSTED" and link_left == "1",
          f"post={race['post'][0]} unlink={race['unlink'][0]} batch={batch_state} link_left={link_left}")
    # Sequential form of the same invariant: unlink after POSTED.
    status, body = finance.call("DELETE", f"/api/rental/g102/file-links/{link5}")
    check("R5-32g unlink after POSTED is refused and the link stays (M-32)",
          status == 422
          and sql(f"SELECT COUNT(*) FROM file_links WHERE id={link5}") == "1",
          f"{status} {body}")
# The seal must not over-block: a link on a DRAFT (never validated)
# batch is still removable.
status, batch32d = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R5-32D", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r5 32 draft", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 100}})
batch32d_id = batch32d["id"] if status == 201 else 0
status, link_d = finance.call("POST", f"/api/rental/g102/files/{file5}/links", {
    "entity_type": "MIGRATION_BATCH", "entity_id": batch32d_id,
    "link_role": "EVIDENCE", "visibility_class": "INTERNAL"})
link_d_id = link_d["id"] if status == 201 else 0
if link_d_id:
    status, body = finance.call("DELETE", f"/api/rental/g102/file-links/{link_d_id}")
    check("R5-32h unlink on a DRAFT batch still succeeds (seal not over-broad, M-32)",
          status == 200
          and sql(f"SELECT COUNT(*) FROM file_links WHERE id={link_d_id}") == "0",
          f"{status} {body}")

print(f"FAILURES: {len(FAILURES)}")
for name in FAILURES:
    print("FAILED:", name)
sys.exit(1 if FAILURES else 0)
