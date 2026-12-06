"""G1-03 RW-9 live tests: R2-RW8 residual rework (M-02, M-05, M-06,
M-10, M-20, M-21, M-37, M-38, M-39, M-40 -- the 10 confirmed P0
residuals of MARKER SUMAIBOARD-G1-03-CODE-R2-RW8-20261203).
Runs LAST among the g103 suites. Stack: g103test. Exit = failures.
"""
import sys, os, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403


def make_fact_source(account, direction, amount, date, file_id, fact_ref):
    path = f"{G103}/transfers/fact-sources"
    status, body = finance.call("POST", path, {
        "account_id": account, "direction": direction, "amount": amount,
        "funds_date": date, "evidence_file_id": file_id, "fact_ref": fact_ref})
    assert status == 201 and body["status"] == "PENDING", (status, body)
    source_id = body["id"]
    status, body = exec1.call("POST", f"{path}/{source_id}/verify", {})
    assert status == 200 and body["status"] == "VERIFIED", (status, body)
    return source_id

activate_cutover()
account_id = make_account("RW9-MAIN")
company_id = make_account("RW9-COMP", account_type="COMPANY_FUNDS")
comp2_id = make_account("RW9-COMP2", account_type="COMPANY_FUNDS")
profile_id = make_profile()
sql("DELETE FROM month_closes WHERE period IN "
    "('2029-01','2029-02','2029-03','2029-04','2029-05','2029-06',"
    "'2029-07','2029-08','2029-09','2029-10','2029-11','2029-12')")
sql("""UPDATE system_configs SET value_json='"ACTIVATED"'
       WHERE config_key='cutover_state:remittance'""")


def seed_account(account, amount, code, contract="NULL",
                 category="OWNER_FUNDS"):
    sql(f"""INSERT INTO fund_ledger_entries
            (tenant_id, entry_code, transaction_group_id,
             fund_account_id, management_contract_id, fund_category,
             entry_type, direction, amount, posting_date,
             accounting_month, source_type, source_id, created_by,
             updated_by)
            VALUES (1, '{code}', '{code.lower()}', {account}, {contract},
                    '{category}', 'RECEIPT', 'IN', {amount},
                    '2029-01-05', '2029-01-01', 'MANUAL_SEED', 1, 4, 4)""")


def ledger_balance(account):
    return int(sql(
        "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
        "ELSE -amount END),0) FROM fund_ledger_entries "
        f"WHERE fund_account_id={account}"))


def drain_account(account, keep, code):
    out = ledger_balance(account) - keep
    if out > 0:
        sql(f"""INSERT INTO fund_ledger_entries
                (tenant_id, entry_code, transaction_group_id,
                 fund_account_id, management_contract_id,
                 fund_category, entry_type, direction, amount,
                 posting_date, accounting_month, source_type,
                 source_id, created_by, updated_by)
                VALUES (1, '{code}', '{code.lower()}', {account},
                        NULL, 'OWNER_FUNDS', 'MANUAL_ADJUSTMENT',
                        'OUT', {out}, '2029-01-06', '2029-01-01',
                        'MANUAL_SEED', 1, 4, 4)""")


def run_batch(oid, account, date, submit=True):
    s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account, "transfer_date": date,
        "obligation_ids": [oid]})
    assert s == 201, (s, batch)
    bid = batch["id"]
    attempt = batch["lines"][0]["id"]
    s, b = exec1.call("POST", f"{G103}/remittance-batches/{bid}/approve",
                      {})
    assert s == 200, (s, b)
    s, b = finance.call(
        "POST", f"{G103}/remittance-batches/{bid}/generate-file", {})
    assert s == 200, (s, b)
    if submit:
        s, b = finance.call(
            "POST", f"{G103}/remittance-batches/{bid}/submit",
            {"bank_reference": f"RW9-{bid}"})
        assert s == 200, (s, b)
    return bid, attempt


def import_lines(lines, client=None):
    return (client or finance).call(
        "POST", f"{G103}/remittance-results/import", {
            "evidence_type": "BANK_RESULT_FILE", "lines": lines})


def attempt_out(attempt):
    return int(sql(
        "SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
        "WHERE source_type='remittance_attempt' AND direction='OUT' "
        f"AND source_id={attempt}"))


def bank_txn9(account, direction, amount, date, ref=None):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, bank_transaction_ref,
             transaction_date, direction, amount, counterparty_name,
             dedup_status, status, created_by, updated_by)
            VALUES (1, {account}, {("'" + ref + "'") if ref else "NULL"},
                    '{date}', '{direction}', {amount}, 'RW9',
                    'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account} "
                   f"AND direction='{direction}' AND amount={amount}"))


def stored_file9(key, name="rw9-evidence.pdf"):
    sql(f"""INSERT INTO stored_files
            (tenant_id, storage_key, original_name, mime_type,
             size_bytes, sha256, uploaded_by, status, created_by,
             updated_by)
            VALUES (1, '{key}', '{name}', 'application/pdf', 100,
                    REPEAT('c', 64), 4, 'ACTIVE', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM stored_files "
                   f"WHERE storage_key='{key}'"))


def statement_file9(account, file_id, tag, period_from, period_to,
                    total_in, total_out):
    sql(f"""INSERT INTO bank_statement_files
            (tenant_id, fund_account_id, file_id, file_hash,
             period_from, period_to, coverage_from, coverage_to,
             balance_as_of_date, row_count, total_in_amount,
             total_out_amount, closing_balance, status,
             idempotency_key, created_by, updated_by)
            VALUES (1, {account}, {file_id}, REPEAT('d', 64),
                    '{period_from}', '{period_to}', '{period_from}',
                    '{period_to}', '{period_to}', 3, {total_in},
                    {total_out}, 0, 'CONFIRMED', 'rw9-stmt-{tag}', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_statement_files "
                   f"WHERE idempotency_key='rw9-stmt-{tag}'"))


def make_transfer9(amount, key, from_acct=None, to_acct=None):
    s, b = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": from_acct or company_id,
        "to_account_id": to_acct or comp2_id,
        "amount": amount, "reason": "RW9 transfer",
        "management_contract_id": BASE_CONTRACT,
        "fund_category": "COMPANY_FUNDS",
        "idempotency_key": key})
    assert s == 201, (s, b)
    return b["id"]


seed_account(company_id, 1000000, "RW9-SEED-COMP",
             contract=BASE_CONTRACT, category="COMPANY_FUNDS")
seed_account(account_id, 1000000, "RW9-SEED-MAIN")

# =====================================================================
# M-05 (debit/arrival separation + shortfall cash attribute) and
# M-06 (fulfilled from qualified distinct facts, excess separate).
# =====================================================================
_c, stl_a, _b = build_finalized_settlement(
    "RW9A", 68750, month="2029-01-01", pay_date="2029/01/16",
    account_id=account_id, profile_id=profile_id)
ob_a = obligation_of(stl_a)
_bid, att_a = run_batch(ob_a["id"], account_id, "2029-01-20")
status, body = import_lines([{
    "attempt_id": att_a, "result": "SUCCEEDED",
    "actual_amount": 60000, "debit_amount": 68750,
    "debit_confirmed": True, "bank_value_date": "2029-01-25",
    "bank_reference": "RW9-DEBIT-1"}])
assert status == 201, (status, body)
ob_a = obligation_of(stl_a)
dims_a = ob_a["dimensions"]
check("RW9-M05a debit and arrival are independent facts: the OUT "
      "ledger books the DEBIT 68,750 while fulfilment is the "
      "ARRIVAL 60,000",
      attempt_out(att_a) == 68750 and dims_a["fulfilled"] == 60000,
      str(dims_a))
check("RW9-M05b the 8,750 shortfall (debited but never arrived) is "
      "a CASH difference by fact, not excluded by its kind label",
      dims_a["difference_open"] == 8750
      and dims_a["difference_open_cash"] == 8750
      and dims_a["difference_open_cash_shortfall"] == 8750
      and dims_a["net_cash_out"] == 68750,
      str(dims_a))

# M-05c: an unreferenced debit is its own fund fact -- a later
# referenced line of the SAME amount is a second real debit, never
# an amount-equality annotation merge.
_c, stl_b, _b = build_finalized_settlement(
    "RW9B", 50000, month="2029-02-01", pay_date="2029/02/16",
    account_id=account_id, profile_id=profile_id)
ob_b = obligation_of(stl_b)
_bid, att_b = run_batch(ob_b["id"], account_id, "2029-02-20")
status, body = import_lines([{
    "attempt_id": att_b, "result": "SUCCEEDED",
    "actual_amount": 50000, "debit_confirmed": True,
    "bank_value_date": "2029-02-25"}])
assert status == 201, (status, body)
status, body = import_lines([{
    "attempt_id": att_b, "result": "SUCCEEDED",
    "actual_amount": 50000, "debit_confirmed": True,
    "bank_value_date": "2029-02-26", "bank_reference": "RW9-REF-B"}])
check("RW9-M05c a referenced line is NOT merged into an earlier "
      "unreferenced debit by amount equality: both real debits are "
      "booked (OUT total 100,000)",
      status == 201 and attempt_out(att_b) == 100000,
      str(status) + str(body)[:200])
ob_b = obligation_of(stl_b)
check("RW9-M06a fulfilment is capped at the authorised amount and "
      "the excess actual is recorded separately (never via max())",
      ob_b["dimensions"]["fulfilled"] == 50000
      and ob_b["dimensions"]["fulfilment_excess_actual"] == 50000,
      str(ob_b["dimensions"]))

# M-06b: two distinct partial facts sum into qualified fulfilment.
_c, stl_c, _b = build_finalized_settlement(
    "RW9C", 40000, month="2029-03-01", pay_date="2029/03/16",
    account_id=account_id, profile_id=profile_id)
ob_c = obligation_of(stl_c)
_bid, att_c = run_batch(ob_c["id"], account_id, "2029-03-20")
status, body = import_lines([{
    "attempt_id": att_c, "result": "SUCCEEDED",
    "actual_amount": 30000, "debit_confirmed": True,
    "bank_value_date": "2029-03-25", "bank_reference": "RW9-PART-1"}])
assert status == 201, (status, body)
status, body = import_lines([{
    "attempt_id": att_c, "result": "SUCCEEDED",
    "actual_amount": 30000, "debit_confirmed": True,
    "bank_value_date": "2029-03-26", "bank_reference": "RW9-PART-2"}])
assert status == 201, (status, body)
ob_c = obligation_of(stl_c)
check("RW9-M06b two distinct partial arrivals (30,000 + 30,000) "
      "fulfil the 40,000 attempt by qualified-fact summation "
      "(old max() read 30,000), excess 20,000 separate",
      ob_c["dimensions"]["fulfilled"] == 40000
      and ob_c["dimensions"]["fulfilment_excess_actual"] == 20000,
      str(ob_c["dimensions"]))
status, body = import_lines([{
    "attempt_id": att_c, "result": "SUCCEEDED",
    "actual_amount": 30000, "debit_confirmed": True,
    "bank_value_date": "2029-03-27", "bank_reference": "RW9-PART-1"}])
check("RW9-M06c the SAME fund fact re-reported is refused (a "
      "duplicate evidence line never counts twice)",
      status == 422, str(status) + str(body)[:200])

# M-05d: the qualification of a pending UNKNOWN by final referenced
# evidence is the SAME debit acquiring its bank identity -- bound by
# the attempt's pending state, never by amount equality.
_c, stl_d9, _b = build_finalized_settlement(
    "RW9D", 20000, month="2029-03-01", pay_date="2029/03/18",
    account_id=account_id, profile_id=profile_id)
ob_d9 = obligation_of(stl_d9)
_bid, att_d9 = run_batch(ob_d9["id"], account_id, "2029-03-20")
status, body = import_lines([{
    "attempt_id": att_d9, "result": "UNKNOWN",
    "actual_amount": 20000, "debit_confirmed": True,
    "bank_value_date": "2029-03-25"}])
assert status == 201, (status, body)
status, body = import_lines([{
    "attempt_id": att_d9, "result": "SUCCEEDED",
    "actual_amount": 20000, "debit_confirmed": True,
    "bank_value_date": "2029-03-26",
    "bank_reference": "RW9-QUAL-1"}], client=exec1)
check("RW9-M05d executive qualification of a pending UNKNOWN "
      "rebinds the provisional debit to its bank identity: exactly "
      "one OUT entry, now grouped under the bank reference",
      status == 201
      and sql("SELECT COUNT(*) FROM fund_ledger_entries "
              "WHERE source_type='remittance_attempt' "
              f"AND source_id={att_d9} AND direction='OUT'") == "1"
      and sql("SELECT transaction_group_id FROM fund_ledger_entries "
              "WHERE source_type='remittance_attempt' "
              f"AND source_id={att_d9} AND direction='OUT'")
      == f"remit-debit:{att_d9}:bankref:RW9-QUAL-1"
      and obligation_of(stl_d9)["status"] == "CONFIRMED",
      str(status) + str(body)[:200])

# =====================================================================
# M-02: ADJUDICATED by GPT R2-RW9 (OPTION_C -- structured manual
# fact confirmation + evidence binding; the file itself need NOT be
# machine-parseable). The RW-9 stop is lifted in RW-10: mere file
# existence + ACTIVE status no longer proves any cash fact, so the
# RW9-M02a baseline assertion is REVERSED (an ACTIVE generic file
# alone is now refused); RW9-M02b (a DELETED file is refused) is
# retained, its fixture now carrying a valid confirmation so the
# DELETED status is the operative refusal reason. The full OPTION_C
# suite lives in test_g103_rework_rw10.py.
# =====================================================================
seed_account(company_id, 500000, "RW9-SEED-COMP2",
             contract=BASE_CONTRACT, category="COMPANY_FUNDS")
bare_file = stored_file9("rw9-bare-file")
t_bare = make_transfer9(12000, "rw9-xfer-bare")
status, body = finance.call("POST", f"{G103}/transfers/{t_bare}/legs", {
    "leg": "OUT", "funds_date": "2029-04-10",
    "evidence_file_id": bare_file})
check("RW9-M02a REVISED BY RW-10 (OPTION_C adjudicated): an ACTIVE "
      "generic stored file ALONE (no structured fact confirmation) "
      "no longer registers the leg",
      status == 422, str(status) + str(body)[:240])
dead_file = stored_file9("rw9-dead-file")
sql(f"UPDATE stored_files SET status='DELETED' WHERE id={dead_file}")
t_dead = make_transfer9(12000, "rw9-xfer-dead")
status, body = exec1.call("POST", f"{G103}/transfers/{t_dead}/legs", {
    "leg": "OUT", "funds_date": "2029-04-10",
    "evidence_file_id": dead_file,
    "fact_confirmation": {
        "confirmer_user_id": 4, "account_id": company_id,
        "direction": "OUT", "amount": 12000,
        "funds_date": "2029-04-10", "evidence_file_id": dead_file,
        "fact_ref": "RW9-M02-DEAD"}})
check("RW9-M02b a DELETED stored file has no evidence standing "
      "and is refused, even with a structured confirmation "
      "(closing condition: deleted/invalid files are refused)",
      status == 422, str(status) + str(body)[:240])

# =====================================================================
# M-21: cutoff is bound to the migration scope (account).
# =====================================================================
def posted_batch(code, cutoff, account, key):
    sql(f"""INSERT INTO migration_batches
            (tenant_id, batch_code, migration_kind,
             source_description, cutoff_date, first_open_month,
             status, control_totals, created_actor_type)
            VALUES (1, '{code}', 'INITIAL_ONBOARDING', 'RW9 scope',
                    '{cutoff}', '2027-07-01', 'POSTED', '{{}}', 'USER')""")
    bid = int(sql("SELECT MAX(id) FROM migration_batches "
                  f"WHERE batch_code='{code}'"))
    sql(f"""INSERT INTO migration_batch_items
            (tenant_id, batch_id, source_system, source_namespace,
             source_record_key, source_identity_key, object_category,
             source_payload, source_payload_hash, source_amount,
             result, created_actor_type)
            VALUES (1, {bid}, 'RW9', 'manual', '{key}', '{key}',
                    'OPENING_BALANCE',
                    '{{"fund_account_id": {account}, "amount": 1000}}',
                    REPEAT('e', 64), 1000, 'POSTED', 'USER')""")
    return bid


acct_a = make_account("RW9-CUT-A")
acct_b = make_account("RW9-CUT-B")
# fixture hygiene: creating an account flips the tenant's default
# payout flag to the newest account, which would silently re-point
# every later settlement's obligation account (payout_account103).
# The M-21 scenarios only need the accounts to EXIST; restore the
# default-payout resolution to the suite's main account.
sql(f"UPDATE fund_accounts SET is_default_payout=0 "
    f"WHERE id IN ({acct_a}, {acct_b})")
sql(f"UPDATE fund_accounts SET is_default_payout=1 "
    f"WHERE id={account_id}")
posted_batch("RW9-CUT-A", "2027-05-31", acct_a, "rw9:cut:a")
posted_batch("RW9-CUT-B", "2027-06-30", acct_b, "rw9:cut:b")
txn_a = bank_txn9(acct_a, "IN", 4321, "2027-06-15")
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_a}/isolate", {})
check("RW9-M21a account A's June receipt is NOT frozen by account "
      "B's later cutoff (scope-bound boundary, not tenant MAX)",
      status == 200
      and sql("SELECT COUNT(*) FROM fund_ledger_entries "
              "WHERE source_type='BANK_TXN' "
              f"AND source_id={txn_a}") == "1",
      str(status) + str(body)[:240])
txn_b = bank_txn9(acct_b, "IN", 4322, "2027-06-15")
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_b}/isolate", {})
check("RW9-M21b account B's June receipt IS held by its own "
      "scope's 2027-06-30 cutoff",
      status == 422
      and sql(f"SELECT status FROM bank_transactions WHERE id={txn_b}")
      == "HELD",
      str(status) + str(body)[:240])

# =====================================================================
# M-37: L / APPROVED occupation / executable balance are separate.
# =====================================================================
def advance_fixture9(tag, month, settle_status, amount=7000):
    contract = clone_contract(tag)
    plan = make_plan(tag, 1, "0.050000")
    set_terms(contract, plan, plan_snapshot(plan, tag))
    s, b = finance.call("POST", f"{G103}/expenses", {
        "management_contract_id": contract, "source_type": "MANUAL",
        "source_reference": f"RW9-{tag}",
        "description": f"RW9費用 {tag}",
        "amount": amount, "tax_amount": 0})
    assert s == 201, (s, b)
    item = b["id"]
    s, b = finance.call("POST", f"{G103}/expenses/{item}/liabilities",
                        {"liabilities": [{"cost_bearer_type": "OWNER",
                                          "amount": amount,
                                          "tax_amount": 0}]})
    assert s == 201, (s, b)
    liab = b["liability_ids"][0]
    finance.call("POST", f"{G103}/expenses/{item}/confirm", {})
    sql(f"""INSERT INTO expense_payments
            (tenant_id, expense_item_id, liability_id, paid_date,
             paid_amount, payer_fund_source, fund_account_id,
             payee_party_id, entry_kind, payment_group_id,
             accounting_month, idempotency_key, created_by,
             updated_by)
            VALUES (1, {item}, {liab}, '{month}', {amount},
                    'COMPANY_FUNDS', {company_id}, {PAYEE_PARTY},
                    'ACTUAL', 'RW9-ADV-{tag}', '{month}',
                    'rw9-adv-pay-{tag}', 4, 4)""")
    pay = int(sql("SELECT MAX(id) FROM expense_payments "
                  f"WHERE idempotency_key='rw9-adv-pay-{tag}'"))
    sql(f"""INSERT INTO advance_refund_obligations
            (tenant_id, liability_id, origin_payment_id, amount,
             occurred_accounting_month, status, idempotency_key,
             created_by, updated_by)
            VALUES (1, {liab}, {pay}, {amount}, '{month}', 'OPEN',
                    'rw9-adv-{tag}', 4, 4)""")
    obl = int(sql("SELECT MAX(id) FROM advance_refund_obligations "
                  f"WHERE liability_id={liab}"))
    sql(f"""INSERT INTO owner_settlements
            (tenant_id, settlement_code, management_contract_id,
             settlement_month, cutoff_date,
             opening_available_balance, collected_income,
             management_fee, approved_expenses, adjustment_amount,
             payable_amount, closing_available_balance,
             outstanding_expense_balance, calculation_snapshot,
             status, settlement_kind, created_by, updated_by)
            VALUES (1, 'RW9-STL-{tag}', {contract}, '{month}',
                    '{month}', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}',
                    '{settle_status}', 'REGULAR', 4, 4)""")
    stl = int(sql("SELECT MAX(id) FROM owner_settlements "
                  f"WHERE settlement_code='RW9-STL-{tag}'"))
    sql(f"""INSERT INTO settlement_lines
            (tenant_id, settlement_id, line_type, source_type,
             source_id, amount, tax_amount, description, created_by,
             updated_by)
            VALUES (1, {stl}, 'ADJUSTMENT', 'ADVANCE_REFUND_OBLIGATION',
                    {obl}, {amount}, 0, 'RW9 fixture offset line', 4, 4)""")
    return liab, obl


def quantities9(liability_id):
    s, b = finance.call("GET", f"{G103}/expenses")
    assert s == 200, (s, b)
    for item in b["items"]:
        for liab in item.get("liabilities", []):
            if liab["id"] == liability_id:
                return liab["quantities"]
    raise AssertionError(f"liability {liability_id} not found")


liab_app, _obl_app = advance_fixture9("RW9M37A", "2029-05-01", "APPROVED")
q_app = quantities9(liab_app)
check("RW9-M37a an APPROVED offset is occupation only: legal L "
      "stays 7,000, occupation is 7,000, executable balance is 0 "
      "(three values, separately expressed)",
      q_app["L_advance_open"] == 7000
      and q_app["Approved_occupation"] == 7000
      and q_app["L_executable_open"] == 0,
      str(q_app))
liab_fin, _obl_fin = advance_fixture9("RW9M37B", "2029-06-01", "FINALIZED")
q_fin = quantities9(liab_fin)
check("RW9-M37b a FINALIZED offset settles L by fact: L = 0 with "
      "no occupation",
      q_fin["L_advance_open"] == 0
      and q_fin["Approved_occupation"] == 0,
      str(q_fin))

# =====================================================================
# M-38: sufficiency from attempts' remaining unexecuted occupation.
# =====================================================================
_c, stl_x1, _b = build_finalized_settlement(
    "RW9X1", 30000, month="2029-07-01", pay_date="2029/07/16",
    account_id=account_id, profile_id=profile_id)
ob_x1 = obligation_of(stl_x1)
_bid_x1, att_x1 = run_batch(ob_x1["id"], account_id, "2029-07-20")
status, body = import_lines([{
    "attempt_id": att_x1, "result": "UNKNOWN",
    "actual_amount": 10000, "debit_confirmed": True,
    "bank_value_date": "2029-07-25", "bank_reference": "RW9-X1-UNK"}])
assert status == 201, (status, body)
_c, stl_x2, _b = build_finalized_settlement(
    "RW9X2", 25000, month="2029-08-01", pay_date="2029/08/16",
    account_id=account_id, profile_id=profile_id)
ob_x2 = obligation_of(stl_x2)
s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2029-08-20",
    "obligation_ids": [ob_x2["id"]]})
bid_x2 = batch["id"]
exec1.call("POST", f"{G103}/remittance-batches/{bid_x2}/approve", {})
s, b = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_x2}/generate-file", {})
assert s == 200, (s, b)
drain_account(account_id, 30000, "RW9-DRAIN-X")
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_x2}/submit",
    {"bank_reference": "RW9-X2"})
check("RW9-M38a the partially-resulted batch's REMAINING "
      "occupation (30,000 authorised - 10,000 actually debited = "
      "20,000) still binds: balance 30,000 - 20,000 < 25,000, so "
      "the second batch's submit is refused (batch-status totals "
      "missed the PARTIALLY_UNKNOWN batch entirely)",
      status == 422 and any("実残高が不足" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])
status, body = import_lines([{
    "attempt_id": att_x1, "result": "NOT_EXECUTED",
    "actual_amount": 0, "debit_confirmed": False,
    "bank_value_date": "2029-08-25", "bank_reference": "RW9-X1-FIN"}],
    client=exec1)
assert status == 201, (status, body)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_x2}/submit",
    {"bank_reference": "RW9-X2"})
check("RW9-M38b once the first attempt is proven NOT_EXECUTED its "
      "occupation is released and the second submit succeeds (the "
      "already-booked 10,000 debit is not charged twice)",
      status == 200, str(status) + str(body)[:240])

# =====================================================================
# M-39: publish recovery after commit, before rename.
# =====================================================================
_c, stl_p, _b = build_finalized_settlement(
    "RW9P", 25000, month="2029-09-01", pay_date="2029/09/16",
    account_id=account_id, profile_id=profile_id)
ob_p = obligation_of(stl_p)
bid_p, _att_p = run_batch(ob_p["id"], account_id, "2029-09-20",
                          submit=False)
storage_key = sql("SELECT storage_key FROM stored_files WHERE id="
                  "(SELECT file_id FROM remittance_batches "
                  f"WHERE id={bid_p})")
file_hash = sql("SELECT file_hash FROM remittance_batches "
                f"WHERE id={bid_p}")
subprocess.run(["docker", "exec", "g103test-app", "rm", "-f",
                f"/app/attachments/{storage_key}"], check=True)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_p}/generate-file", {})
check("RW9-M39a after a crash between commit and rename, "
      "generate-file RECOVERS the publication bound to the original "
      "approval hash and file identity",
      status == 200 and body.get("recovered") is True
      and body.get("file_hash") == file_hash,
      str(status) + str(body)[:240])
out = subprocess.run(["docker", "exec", "g103test-app", "sha256sum",
                      f"/app/attachments/{storage_key}"],
                     capture_output=True, text=True)
check("RW9-M39b the recovered file's real hash equals the recorded "
      "file_hash (no different content was published)",
      out.returncode == 0 and out.stdout.split()[0] == file_hash,
      out.stdout + out.stderr)
sql("UPDATE stored_files SET sha256=REPEAT('0', 64) WHERE id="
    "(SELECT file_id FROM remittance_batches "
    f"WHERE id={bid_p})")
subprocess.run(["docker", "exec", "g103test-app", "rm", "-f",
                f"/app/attachments/{storage_key}"], check=True)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_p}/generate-file", {})
check("RW9-M39c recovery is refused when the rebuilt content does "
      "not match the recorded file identity (no substitute content)",
      status == 409, str(status) + str(body)[:240])
sql(f"UPDATE stored_files SET sha256='{file_hash}' WHERE id="
    "(SELECT file_id FROM remittance_batches "
    f"WHERE id={bid_p})")
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_p}/generate-file", {})
check("RW9-M39d with the file identity restored, the recovery "
      "publishes again and leaves a consistent GENERATED batch",
      status == 200 and body.get("recovered") is True,
      str(status) + str(body)[:240])

# =====================================================================
# M-20: bridge state rebuilt at the target month-end.
# =====================================================================
evidence_file = int(sql("SELECT MIN(id) FROM stored_files"))
t_m20 = make_transfer9(5000, "rw9-xfer-m20")
# RW-13 fixture alignment: verify the source for the in-transit OUT leg.
m20_fact_source = make_fact_source(
    company_id, "OUT", 5000, "2029-05-10", evidence_file, "RW9-M20-OUT")
status, body = exec1.call("POST", f"{G103}/transfers/{t_m20}/legs", {
    "leg": "OUT", "funds_date": "2029-05-10",
    "evidence_file_id": evidence_file,
    # RW-10 (M-02, OPTION_C) fixture adaptation: qualified manual
    # confirmation (executive user 4) for the in-transit OUT leg;
    # the M-20 bridge expectations are unchanged.
    "fact_confirmation": {
        "confirmer_user_id": 4, "account_id": company_id,
        "direction": "OUT", "amount": 5000,
        "funds_date": "2029-05-10", "evidence_file_id": evidence_file,
        "fact_source_id": m20_fact_source,
        "fact_ref": "RW9-M20-OUT"}})
assert status == 201, (status, body)
txn_m20_in = bank_txn9(comp2_id, "IN", 5000, "2029-06-05")
status, body = finance.call("POST", f"{G103}/transfers/{t_m20}/legs", {
    "leg": "IN", "funds_date": "2029-06-05",
    "bank_transaction_id": txn_m20_in})
assert status == 201, (status, body)
# the transfer is COMPLETED now; at 2029-05 month-end it was in transit


def bridge_confirm9(account, month, item, statement_delta=0):
    s, b = finance.call("POST", f"{G103}/reconciliations/generate", {
        "fund_account_id": account, "period_month": month,
        "statement_balance": ledger_balance(account) + statement_delta,
        "statement_evidence_file_id": evidence_file})
    assert s == 201, (s, b)
    rec = b["id"]
    exec1.call("POST", f"{G103}/reconciliations/{rec}/approve",
               {"bridge_items": [item]})
    return finance.call("POST",
                        f"{G103}/reconciliations/{rec}/confirm",
                        {"bridge_items": [item]})


item_m20 = {"direction": "LEDGER_ONLY", "amount": 5000,
            "fact_ref_type": "TRANSFER", "fact_ref_id": t_m20,
            "evidence_ref": f"stored_file:{evidence_file}",
            "expected_resolution": "翌月に銀行側へ到達"}
status, body = bridge_confirm9(company_id, "2029-05-01", item_m20,
                               statement_delta=5000)
check("RW9-M20a a transfer COMPLETED in June still bridges for "
      "May: the in-transit state is rebuilt at the target "
      "month-end, not read from the current status",
      status == 200 and body.get("status") == "CONFIRMED",
      str(status) + str(body)[:240])
t_m20b = make_transfer9(6000, "rw9-xfer-m20b")
txn_m20b = bank_txn9(company_id, "OUT", 6000, "2029-05-11")
status, body = finance.call("POST", f"{G103}/transfers/{t_m20b}/legs", {
    "leg": "OUT", "funds_date": "2029-05-11",
    "bank_transaction_id": txn_m20b})
assert status == 201, (status, body)
# a bank fact of the SAME account that belongs to ANOTHER
# transfer's leg: it passes the account-ownership gate and must
# then fail the leg-fact binding itself.
t_other = make_transfer9(7000, "rw9-xfer-other")
txn_other = bank_txn9(company_id, "OUT", 7000, "2029-05-12")
status, body = finance.call("POST", f"{G103}/transfers/{t_other}/legs", {
    "leg": "OUT", "funds_date": "2029-05-12",
    "bank_transaction_id": txn_other})
assert status == 201, (status, body)
item_m20b = {"direction": "LEDGER_ONLY", "amount": 6000,
             "fact_ref_type": "TRANSFER", "fact_ref_id": t_m20b,
             "evidence_ref": f"banktxn:{txn_other}",
             "expected_resolution": "翌月に銀行側へ到達"}
status, body = bridge_confirm9(company_id, "2029-05-01", item_m20b,
                               statement_delta=6000)
check("RW9-M20b bridge evidence naming ANOTHER transfer's bank "
      "fact is refused (evidence must bind the actual leg fact)",
      status == 422 and any("実際の資金事実と一致しません" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

# =====================================================================
# M-40: one public fund-fact claim across every cash entrance.
# =====================================================================
liab_r1, obl_r1 = advance_fixture9("RW9M40A", "2029-10-01", "APPROVED",
                                   amount=3000)
liab_r2, obl_r2 = advance_fixture9("RW9M40B", "2029-11-01", "APPROVED",
                                   amount=3000)
# remove the APPROVED offset lines so both obligations are fully open
sql("DELETE FROM settlement_lines WHERE source_type="
    "'ADVANCE_REFUND_OBLIGATION' AND source_id IN "
    f"({obl_r1}, {obl_r2})")
txn_r = bank_txn9(company_id, "OUT", 3000, "2029-10-25")
status, body = exec1.call(
    "POST", f"{G103}/advance-obligations/{obl_r1}/repay",
    {"amount": 3000, "fund_account_id": company_id, "initiated_by": 3,
     "bank_evidence_ref": f"banktxn:{txn_r}"})
check("RW9-M40a an advance repayment consumes the bank fact "
      "through the public claim",
      status == 201, str(status) + str(body)[:240])
status, body = exec1.call(
    "POST", f"{G103}/advance-obligations/{obl_r2}/repay",
    {"amount": 3000, "fund_account_id": company_id, "initiated_by": 3,
     "bank_evidence_ref": f"banktxn:{txn_r}"})
check("RW9-M40b the SAME bank fact cannot fund a second advance "
      "repayment (the claim is one public fact, not a per-entrance "
      "scan)",
      status == 422 and "同一の銀行資金事実" in str(body),
      str(status) + str(body)[:240])
# A converted bank arrival is claimed for every other entrance:
pay_c, txn_c = make_payment(account_id, profile_id, "RW9-CONV-1",
                            "2029/11/16", 8000, TENANT_NAME)
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_c}/isolate", {})
check("RW9-M40c a bank arrival already converted into a payment "
      "cannot be booked again as isolated cash",
      sql("SELECT COUNT(*) FROM fund_ledger_entries "
          "WHERE source_type='BANK_TXN' "
          f"AND source_id={txn_c}") == "1",
      str(status) + str(body)[:200])

# =====================================================================
# M-10: applicable set from business scope (in-flight included).
# =====================================================================
sql("""UPDATE system_configs SET value_json='"READY"'
       WHERE config_key='cutover_state:remittance'""")
# an in-flight (DRAFT) engine settlement built through the real
# generate path: the contract is applicable (engine settlement fact
# in the month) but neither FINALIZED nor READY-marked.
contract_m10 = clone_contract("RW9M10")
plan_m10 = make_plan("RW9M10", 1, "0.050000")
set_terms(contract_m10, plan_m10, plan_snapshot(plan_m10, "RW9M10"))
charge_m10 = clone_charge(contract_m10, 31000, "2029-12-01", "RW9M10")
pay_m10, _txn_m10 = make_payment(account_id, profile_id, "RW9-M10-1",
                                 "2029/12/16", 31000, TENANT_NAME)
attribute(pay_m10, contract_m10)
allocate(pay_m10, charge_m10, 31000)
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_m10,
    "period_month": "2029-12-01"})
assert status == 201, (status, body)
stl_m10 = body["id"]
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2029-12-01",
    "reason": "RW9 M-10 in-flight scope",
    "period_month": "2029-12-01"})
check("RW9-M10a a contract with only an IN-FLIGHT (APPROVED) "
      "engine settlement is inside the verification set -- "
      "activation verifies it instead of bootstrapping past it",
      status == 200
      and contract_m10 in (body.get("verified_contract_ids") or [])
      and body.get("verified_scope_bootstrap") is False,
      str(status) + str(body)[:300])
# poison the source facts: a new allocated payment the stored
# computation never saw -- fresh recomputation now diverges from
# the stored computation, so the same activation must be refused.
charge_m10b = clone_charge(contract_m10, 4000, "2029-12-01", "RW9M10B")
pay_m10b, _txn_m10b = make_payment(account_id, profile_id,
                                   "RW9-M10-2", "2029/12/17", 4000,
                                   TENANT_NAME)
attribute(pay_m10b, contract_m10)
allocate(pay_m10b, charge_m10b, 4000)
sql("""UPDATE system_configs SET value_json='"READY"'
       WHERE config_key='cutover_state:remittance'""")
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2029-12-01",
    "reason": "RW9 M-10 poisoned in-flight",
    "period_month": "2029-12-01"})
check("RW9-M10b with the in-flight contract's source facts moved, "
      "the two non-posting computations diverge and activation is "
      "refused",
      status == 422, str(status) + str(body)[:300])
sql("""UPDATE system_configs SET value_json='"READY"'
       WHERE config_key='cutover_state:expenses'""")
status, body = exec1.call("POST", f"{G103}/cutover/expenses/state", {
    "state": "ACTIVATED", "first_month": "2030-01-01",
    "reason": "RW9 M-10 empty scope bootstrap",
    "period_month": "2030-01-01"})
check("RW9-M10c bootstrap remains lawful ONLY for a truly empty "
      "applicable set, with every covering exclusion carrying its "
      "recorded basis",
      status == 200
      and body.get("verified_scope_bootstrap") is True
      and all(e.get("basis") for e in
              (body.get("excluded_with_basis") or [])),
      str(status) + str(body)[:300])

print(f"FAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
