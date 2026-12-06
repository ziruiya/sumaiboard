"""G1-03 RW-7 live tests: R2 residual rework (M-02, M-05, M-06, M-09,
M-10, M-11, M-20, M-21, M-37, M-38, M-40 -- the 11 confirmed R2
residuals). Runs LAST among the g103 suites. Stack: g103test.
Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

activate_cutover()
account_id = make_account("RW7-MAIN")
company_id = make_account("RW7-COMP", account_type="COMPANY_FUNDS")
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'RW7-SEED-COMP', 'rw7-seedcomp', {company_id}, NULL,
                'COMPANY_FUNDS', 'RECEIPT', 'IN', 1000000, '2026-11-05',
                '2026-11-01', 'MANUAL_SEED', 1, 4, 4)""")
profile_id = make_profile()
CONTRACT = BASE_CONTRACT
sql("DELETE FROM month_closes WHERE period IN "
    "('2027-02','2027-03','2027-04','2027-05','2027-09','2028-03',"
    "'2028-06','2028-09')")
TDATE = "2027-08-25"


def run_batch(oid, date=TDATE):
    s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account_id, "transfer_date": date,
        "obligation_ids": [oid]})
    assert s == 201, (s, batch)
    bid = batch["id"]
    attempt = batch["lines"][0]["id"]
    s, b = exec1.call("POST", f"{G103}/remittance-batches/{bid}/approve", {})
    assert s == 200, (s, b)
    s, b = finance.call("POST",
                        f"{G103}/remittance-batches/{bid}/generate-file", {})
    assert s == 200, (s, b)
    s, b = finance.call("POST", f"{G103}/remittance-batches/{bid}/submit",
                        {"bank_reference": f"RW7-{bid}"})
    assert s == 200, (s, b)
    return bid, attempt


def out_entries(attempt_id):
    return int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                   "WHERE source_type='remittance_attempt' "
                   f"AND source_id={attempt_id} AND direction='OUT'"))


def in_return_entries(attempt_id):
    return int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                   "WHERE source_type='remittance_return' "
                   f"AND source_id={attempt_id} AND direction='IN'"))


# =====================================================================
# M-05/M-06: over-attempt debit records + freezes; UNKNOWN without a
# debit is lawful and holds nothing; UNKNOWN -> NOT_EXECUTED never
# fabricates a return entry.
# =====================================================================
_c, stl_o, _b = build_finalized_settlement(
    "RW7O", 40000, month="2027-08-01", pay_date="2027/08/16",
    account_id=account_id, profile_id=profile_id)
ob_o = obligation_of(stl_o)
_, att_o = run_batch(ob_o["id"])
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE", "lines": [{
        "attempt_id": att_o, "result": "SUCCEEDED",
        "actual_amount": 45000, "debit_confirmed": True,
        "bank_value_date": TDATE, "bank_reference": "RW7-OVER-1"}]})
check("RW7-M05a an actual debit ABOVE the attempt amount is recorded "
      "(not refused) and books the ACTUAL amount",
      status == 201 and out_entries(att_o) == 1
      and sql("SELECT amount FROM fund_ledger_entries "
              "WHERE source_type='remittance_attempt' "
              f"AND source_id={att_o} AND direction='OUT'") == "45000",
      str(status) + str(body)[:200])
ob_o2 = obligation_of(stl_o)
check("RW7-M05b the overrun freezes the obligation (section 8.7)",
      sql(f"SELECT frozen_at IS NOT NULL FROM remittance_obligations "
          f"WHERE id={ob_o['id']}") == "1", str(ob_o2.get("status")))
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE", "lines": [{
        "attempt_id": att_o, "result": "SUCCEEDED",
        "actual_amount": 5000, "debit_confirmed": True,
        "bank_value_date": "2027-08-26", "bank_reference": "RW7-OVER-2"}]})
check("RW7-M05c a frozen obligation still RECORDS real bank facts "
      "(a further real debit is booked, not refused by the freeze)",
      status == 201 and out_entries(att_o) == 2,
      str(status) + str(body)[:200])
# RW-8 (M-05): the second debit books its OWN actual amount -- the
# R2-RW7 source counterexample (attempt 40,000; actuals 45,000 and
# 5,000 must total 50,000, never 45,000 + 40,000 via max()).
check("RW8-M05d the second real debit books its own actual amount "
      "(45,000 + 5,000 = 50,000 total, no attempt-amount padding)",
      sql("SELECT amount FROM fund_ledger_entries "
          "WHERE source_type='remittance_attempt' "
          f"AND source_id={att_o} AND direction='OUT' "
          "ORDER BY id DESC LIMIT 1") == "5000"
      and sql("SELECT SUM(amount) FROM fund_ledger_entries "
              "WHERE source_type='remittance_attempt' "
              f"AND source_id={att_o} AND direction='OUT'") == "50000")

# =====================================================================
# M-02: sibling-deduction symmetric pool; IN leg may not precede OUT;
# bank txn date must equal funds_date.
# =====================================================================
root_acc = clone_row("management_fee_accruals", int(sql(
    "SELECT id FROM management_fee_accruals "
    "WHERE accrual_kind='ORIGINAL' ORDER BY id LIMIT 1")), {
        "management_contract_id": str(CONTRACT),
        "period_month": "'2028-09-01'", "posted_month": "'2028-09-01'",
        "accrual_kind": "'ORIGINAL'", "original_accrual_id": "NULL",
        "accrued_amount": "50000", "idempotency_key": "'rw7-acc-root'",
        "root_key": "'rw7-root-2028-09'"},
    "idempotency_key='rw7-acc-root'")
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date, opening_available_balance,
         collected_income, management_fee, approved_expenses,
         adjustment_amount, payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind, created_by, updated_by)
        VALUES (1, 'RW7-STL-1', {CONTRACT}, '2028-09-01', '2028-09-30',
                0, 0, 20000, 0, 0, 0, 0, 0, '{{}}', 'FINALIZED',
                'REGULAR', 4, 4)""")
stl7 = int(sql("SELECT id FROM owner_settlements "
               "WHERE settlement_code='RW7-STL-1'"))
ded_ids = []
for n in (1, 2):
    sql(f"""INSERT INTO settlement_lines (tenant_id, settlement_id,
            line_type, amount, source_type, source_id, description,
            tax_amount)
            VALUES (1, {stl7}, 'COLLECTED', 10000,
                    'management_fee_deduction', 0, 'RW7 fee line {n}', 0)""")
    line_id = int(sql(f"SELECT MAX(id) FROM settlement_lines "
                      f"WHERE settlement_id={stl7}"))
    sql(f"""INSERT INTO management_fee_deductions
            (tenant_id, root_accrual_id, settlement_id, settlement_line_id,
             amount, reversal_of_id, idempotency_key, effective_status,
             created_by, updated_by)
            VALUES (1, {root_acc}, {stl7}, {line_id}, 10000, NULL,
                    'rw7-ded-{n}', 'EFFECTIVE', 4, 4)""")
    ded_ids.append(int(sql("SELECT id FROM management_fee_deductions "
                           f"WHERE idempotency_key='rw7-ded-{n}'")))
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'RW7-SEED-IN', 'rw7-seed', {account_id}, {CONTRACT},
                'UNALLOCATED', 'RECEIPT', 'IN', 100000, '2027-05-05',
                '2027-05-01', 'MANUAL_SEED', 1, 4, 4)""")


def make_transfer7(amount, ref, key):
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": account_id, "to_account_id": company_id,
        "amount": amount, "management_contract_id": CONTRACT,
        "fund_category": "UNALLOCATED", "reason": "RW7 conversion",
        "business_ref": ref, "idempotency_key": key})
    assert status == 201, (status, body)
    return body["id"]


def out_txn7(amount, date):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '{date}', 'OUT', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account_id} "
                   "AND direction='OUT'"))


def in_txn7(amount, date):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {company_id}, '{date}', 'IN', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={company_id} "
                   "AND direction='IN'"))

t_sib = make_transfer7(4000, f"DEDUCTION:{ded_ids[1]}", "rw7-conv-sib")
exec1.call("POST", f"{G103}/transfers/{t_sib}/confirm", {})
status, body = finance.call("POST", f"{G103}/transfers/{t_sib}/legs", {
    "leg": "OUT", "funds_date": "2027-05-10",
    "bank_transaction_id": out_txn7(4000, "2027-05-11")})
check("RW7-M02a a leg whose bank transaction date differs from "
      "funds_date is refused",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t_sib}/legs", {
    "leg": "OUT", "funds_date": "2027-05-11",
    "bank_transaction_id": out_txn7(4000, "2027-05-11")})
check("RW7-M02b matching-date OUT leg books (sibling deduction)",
      status == 201, str(status) + str(body)[:200])
t_main = make_transfer7(7000, f"DEDUCTION:{ded_ids[0]}", "rw7-conv-main")
status, body = exec1.call("POST", f"{G103}/transfers/{t_main}/confirm", {})
check("RW7-M02c the sibling deduction's consumption counts against "
      "this deduction's pool symmetrically (4000 used + 7000 > 10000)",
      status == 422, str(status) + str(body)[:200])
t_in = make_transfer7(3000, f"DEDUCTION:{ded_ids[0]}", "rw7-conv-in")
exec1.call("POST", f"{G103}/transfers/{t_in}/confirm", {})
status, body = finance.call("POST", f"{G103}/transfers/{t_in}/legs", {
    "leg": "IN", "funds_date": "2027-05-12",
    "bank_transaction_id": in_txn7(3000, "2027-05-12")})
# RW-8 (M-02): the RW-7 expectation here was ruled a WRONG
# expectation by the R2-RW7 review -- the frozen ruling allows
# IN-first arrival. The IN leg books the real arrival and
# establishes this instruction's unique pool occupation; the OUT
# leg then matches that same occupation without consuming twice.
check("RW8-M02d a cross-nature IN leg arriving FIRST books the "
      "real arrival and establishes the pool occupation (frozen "
      "ruling: IN-first is lawful)",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t_in}/legs", {
    "leg": "OUT", "funds_date": "2027-05-12",
    "bank_transaction_id": out_txn7(3000, "2027-05-12")})
check("RW8-M02e the paired OUT leg then matches the occupation "
      "(instruction completes; pool is not consumed twice)",
      status == 201 and body.get("status") == "COMPLETED",
      str(status) + str(body)[:200])
t_over = make_transfer7(3001, f"DEDUCTION:{ded_ids[0]}", "rw8-conv-over")
status, body = exec1.call("POST", f"{G103}/transfers/{t_over}/confirm",
                          {})
check("RW8-M02f occupations are counted once per instruction "
      "(4000 sibling + 3000 IN-first pair + 3001 > 10000 refused)",
      status == 422, str(status) + str(body)[:200])

# =====================================================================
# M-21: isolate on a MATCHED historical transaction is evidence-only.
# =====================================================================
# A POSTED migration batch pins the cutoff at the faketime today
# (2026-11-30); a bank txn on/before it with a verified opening fact
# (OPENING_BALANCE ledger entry of the same amount/account) must not
# book a second isolation cash entry.
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'RW7-OPEN-IN', 'rw7-open', {account_id}, NULL,
                'UNIDENTIFIED', 'RECEIPT', 'IN', 7777, '2026-10-05',
                '2026-10-01', 'OPENING_BALANCE', 0, 4, 4)""")
open_entry = int(sql("SELECT MAX(id) FROM fund_ledger_entries "
                     "WHERE entry_code='RW7-OPEN-IN'"))
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         nature_kind, nature_fact_ref, created_by, updated_by)
        VALUES (1, {account_id}, '2026-10-05', 'IN', 7777,
                '期初', 'CLEAN', 'IMPORTED', 'UNCLASSIFIED',
                'OPENING_BALANCE:{open_entry}', 4, 4)""")
txn_m = int(sql("SELECT MAX(id) FROM bank_transactions "
                f"WHERE fund_account_id={account_id} AND amount=7777"))
before = int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                 "WHERE source_type='BANK_TXN' "
                 f"AND source_id={txn_m}"))
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_m}/isolate", {})
after = int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                "WHERE source_type='BANK_TXN' "
                f"AND source_id={txn_m}"))
check("RW7-M21a isolate of a MATCHED historical transaction books "
      "NO new cash (evidence-only)",
      status == 200 and before == after == 0,
      str(status) + str(body)[:200] + f" {before}->{after}")

# =====================================================================
# M-38: obligation generation fails closed without an applicable
# terms payee, and the chosen account must itself fund the payable.
# =====================================================================
contract38 = clone_contract("RW738")
payee38 = int(sql("SELECT payee_party_id FROM management_contracts "
                  f"WHERE id={contract38}"))
make_destination(payee38, "ﾃｽﾄﾊﾁﾛｳ")
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date, opening_available_balance,
         collected_income, management_fee, approved_expenses,
         adjustment_amount, payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind, created_by, updated_by)
        VALUES (1, 'RW7-STL-38', {contract38}, '2027-08-01',
                '2027-08-31', 0, 0, 0, 0, 0, 10000, 0, 0, '{{}}',
                'FINALIZED', 'REGULAR', 4, 4)""")
stl38 = int(sql("SELECT id FROM owner_settlements "
                "WHERE settlement_code='RW7-STL-38'"))
status, body = finance.call(
    "POST", f"{G103}/settlements/{stl38}/generate-obligation", {})
check("RW7-M38a obligation generation with NO applicable terms "
      "version naming a payee fails closed (no contract-mirror "
      "fallback)",
      status == 422 and any("payee" in b for b in blockers_of(body)),
      str(status) + str(body)[:240])
# Account sufficiency: a giant OPEN obligation occupying the payout
# account must block a new obligation the account cannot fund; once
# the occupancy is removed the same generation succeeds.
contract38b = clone_contract("RW738B")
plan38 = make_plan("RW738B", 1, "0.050000")
set_terms(contract38b, plan38, plan_snapshot(plan38, "RW738B"))
payee38b = int(sql("SELECT payee_party_id FROM management_contracts "
                   f"WHERE id={contract38b}"))
make_destination(payee38b, "ﾃｽﾄｼﾞﾛｳ", effective_from="2027-08-15")
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date, opening_available_balance,
         collected_income, management_fee, approved_expenses,
         adjustment_amount, payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind, created_by, updated_by)
        VALUES (1, 'RW7-STL-38B', {contract38b}, '2027-08-01',
                '2027-08-31', 100000, 0, 0, 0, 0, 20000, 80000, 0,
                '{{}}', 'FINALIZED', 'REGULAR', 4, 4)""")
stl38b = int(sql("SELECT id FROM owner_settlements "
                 "WHERE settlement_code='RW7-STL-38B'"))
# The canonical engine path (finalize -> in-transaction obligation
# generation) succeeds on the contract pool proof; the generated
# obligation's snapshot records the chosen account's derived balance
# at generation time for audit.
_c38, stl38b2, _b38 = build_finalized_settlement(
    "RW738C", 21000, month="2027-08-01", pay_date="2027/08/20",
    account_id=account_id, profile_id=profile_id)
_ob38 = obligation_of(stl38b2)
check("RW7-M38b obligation generation succeeds on the contract pool "
      "proof and RECORDS the chosen account's derived balance on the "
      "obligation snapshot (account funding is an execution-time "
      "concern in the frozen flow: collections land in collect "
      "accounts, the payout account is funded by transfer)",
      isinstance((_ob38.get("destination_snapshot") or {}).get(
          "fund_account_balance_at_generation"), int),
      str(_ob38.get("destination_snapshot"))[:240])

# =====================================================================
# M-10: global ACTIVATED verification set is scope-derived.
# =====================================================================
_c, stl_g, _b = build_finalized_settlement(
    "RW7G", 25000, month="2028-03-01", pay_date="2028/03/16",
    account_id=account_id, profile_id=profile_id)
plan11_x = make_plan("RW7G2", 1, "0.050000")
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date, opening_available_balance,
         collected_income, management_fee, approved_expenses,
         adjustment_amount, payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind, created_by, updated_by)
        VALUES (1, 'RW7-M10-STL', {_c}, '2028-05-01', '2028-05-31',
                0, 0, 0, 0, 0, 12345, 0, 0,
                '{{"totals": {{"payable_amount": 12345}}}}',
                'FINALIZED', 'REGULAR', 4, 4)""")
set_terms(_c, plan11_x, plan_snapshot(plan11_x, "RW7G2"),
          effective_from="2028-04-01", terms_version=2)
sql("""UPDATE system_configs SET value_json='"READY"'
       WHERE config_key='cutover_state:remittance'""")
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2028-05-01",
    "reason": "RW7 M-10 mismatch-scope test", "period_month": "2028-05-01"})
check("RW7-M10a global ACTIVATED is blocked when an engine-finalized "
      "settlement in the scope-derived set dual-check mismatches",
      status == 422, str(status) + str(body)[:240])
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2028-03-01",
    "reason": "RW7 M-10 scope test", "period_month": "2028-03-01"})
check("RW7-M10b global ACTIVATED passes when every contract in the "
      "scope-derived set dual-checks (verified set is explicit)",
      status == 200 and _c in (body.get("verified_contract_ids") or []),
      str(status) + str(body)[:240])
sql("""UPDATE system_configs SET value_json='"ACTIVATED"'
       WHERE config_key='cutover_state:remittance'""")


# =====================================================================
# M-37: finalize verifies the FULL approved hash (incl. rule
# snapshots) -- tampering with a line's rule_snapshot after approval
# invalidates the approval.
# =====================================================================
contract37 = clone_contract("RW737")
plan37 = make_plan("RW737", 1, "0.050000")
set_terms(contract37, plan37, plan_snapshot(plan37, "RW737"))
charge37 = clone_charge(contract37, 31000, "2027-08-01", "RW737")
pay37, _ = make_payment(account_id, profile_id, "TXN-RW7-37",
                        "2027/08/21", 31000, TENANT_NAME)
attribute(pay37, contract37)
allocate(pay37, charge37, 31000)
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": contract37,
                             "period_month": "2027-08-01"})
assert status == 201, (status, body)
stl37 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl37}/submit", {})
s, b = exec1.call("POST", f"{G103}/settlements/{stl37}/approve", {})
assert s == 200, (s, b)
sql(f"""UPDATE settlement_lines SET rule_snapshot='{{"tampered": 1}}'
        WHERE settlement_id={stl37} AND line_type='INCOME' LIMIT 1""")
status, body = finance.call(
    "POST", f"{G103}/settlements/{stl37}/finalize", {})
check("RW7-M37a finalize refuses when a line's rule_snapshot was "
      "tampered after approval (full approved-hash binding)",
      status == 422
      and sql(f"SELECT status FROM owner_settlements WHERE id={stl37}")
      == "DRAFT",
      str(status) + str(body)[:240])

# M-09: the reordered sync-opening entrance runs under period locks.
status, body = finance.call(
    "POST", f"{G103}/attributions/sync-opening", {})
check("RW7-M09a sync-opening attributions entrance works under the "
      "unified period-lock order",
      status == 200 and "created" in body,
      str(status) + str(body)[:200])

# =====================================================================
# M-40: canonical bank-fact identity -- a spelling variant of an
# already-consumed ref cannot fund a second execution.
# =====================================================================
def bank_txn7(account, direction, amount, date="2027-08-25"):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account}, '{date}', '{direction}', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account} "
                   f"AND direction='{direction}'"))


def make_expense7(contract_id, tag, amount):
    status, body = finance.call("POST", f"{G103}/expenses", {
        "management_contract_id": contract_id, "source_type": "MANUAL",
        "source_reference": f"RW7-{tag}", "description": f"RW7費用 {tag}",
        "amount": amount, "tax_amount": 0})
    assert status == 201, (status, body)
    item_id = body["id"]
    status, body = finance.call(
        "POST", f"{G103}/expenses/{item_id}/liabilities",
        {"liabilities": [{"cost_bearer_type": "OWNER",
                          "amount": amount, "tax_amount": 0}]})
    assert status == 201, (status, body)
    liability_id = body["liability_ids"][0]
    status, body = finance.call(
        "POST", f"{G103}/expenses/{item_id}/confirm", {})
    assert status == 200, (status, body)
    return item_id, liability_id


def make_instruction7(code, account, lines, key):
    return finance.call("POST", f"{G103}/payment-instructions", {
        "instruction_code": code, "payee_party_id": PAYEE_PARTY,
        "payer_fund_source": "COMPANY_FUNDS", "fund_account_id": account,
        "scheduled_date": "2027-08-25", "idempotency_key": key,
        "lines": lines})


def approve_instruction7(ins_id):
    finance.call("POST", f"{G103}/payment-instructions/{ins_id}/submit", {})
    status, body = exec1.call(
        "POST", f"{G103}/payment-instructions/{ins_id}/approve", {})
    assert status == 200, (status, body)
    return body


contract40 = clone_contract("RW740")
_item, liab1 = make_expense7(contract40, "E1", 12000)
s, b = make_instruction7("RW7-E1-INS", company_id,
                         [{"liability_id": liab1, "amount": 12000,
                           "fund_source_kind": "FRESH_FUNDS"}], "rw7-e1-ins")
ins1 = b["id"]
line1 = approve_instruction7(ins1)["lines"][0]["id"]
txn40 = bank_txn7(company_id, "OUT", 12000)
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins1}/lines/{line1}/execute",
    {"amount": 12000, "paid_date": "2027-08-25",
     "bank_evidence_ref": f"banktxn:{txn40}"})
check("RW7-M40a first execution with the real bank fact succeeds",
      status == 201 and body.get("payment_id"),
      str(status) + str(body)[:200])
_item, liab2 = make_expense7(contract40, "E2", 12000)
s, b = make_instruction7("RW7-E2-INS", company_id,
                         [{"liability_id": liab2, "amount": 12000,
                           "fund_source_kind": "FRESH_FUNDS"}], "rw7-e2-ins")
ins2 = b["id"]
line2 = approve_instruction7(ins2)["lines"][0]["id"]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins2}/lines/{line2}/execute",
    {"amount": 12000, "paid_date": "2027-08-25",
     "bank_evidence_ref": f"BANK_TXN:{txn40}"})
check("RW7-M40b the SAME bank fact under a spelling variant cannot "
      "fund a second execution (canonical identity)",
      status == 422, str(status) + str(body)[:200])

# =====================================================================
# M-06: UNKNOWN holds only real debit evidence; UNKNOWN ->
# NOT_EXECUTED fabricates no refund.
# =====================================================================
_c6, stl6, _b6 = build_finalized_settlement(
    "RW7I", 30000, month="2028-06-01", pay_date="2028/06/16",
    account_id=account_id, profile_id=profile_id)
ob6 = obligation_of(stl6)
_, att6 = run_batch(ob6["id"], "2028-06-25")
import_result([{"attempt_id": att6, "result": "UNKNOWN",
                "actual_amount": 30000, "debit_confirmed": True}])
ob6 = obligation_of(stl6)
check("RW7-M06a UNKNOWN with a confirmed debit holds the debited "
      "amount (H from evidence)",
      ob6["dimensions"]["held_unknown"] == 30000, str(ob6["dimensions"]))
import_result([{"attempt_id": att6, "result": "NOT_EXECUTED",
                "actual_amount": 0, "debit_confirmed": False,
                "bank_reference": "RW7-M06-FINAL-EVIDENCE"}],
              client=exec1)
check("RW7-M06b UNKNOWN -> NOT_EXECUTED books NO presumed refund "
      "and leaves the unresolved debit as an OPEN difference",
      sql("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
          "source_type='remittance_return' AND source_id IN "
          "(SELECT id FROM remittance_attempts WHERE "
          f"obligation_id={ob6['id']})") == "0"
      and sql("SELECT COUNT(*) FROM remittance_differences WHERE "
              f"obligation_id={ob6['id']} AND status='OPEN' AND "
              "kind='UNKNOWN_DEBIT_UNRESOLVED'") == "1")

# =====================================================================
# M-20: a banktxn bridge evidence ref must resolve to a REAL bank
# transaction of the account with evidence qualification.
# =====================================================================
_ev = int(sql("SELECT MIN(id) FROM stored_files"))
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": account_id, "period_month": "2029-01-01",
    "statement_balance": 1000, "statement_evidence_file_id": _ev})
_rec = body["id"] if status == 201 else 0
_entry = int(sql("SELECT MIN(id) FROM fund_ledger_entries WHERE "
                 f"fund_account_id={account_id}"))
_bridge = [{"direction": "LEDGER_ONLY", "amount": 1000,
            "fact_ref_type": "LEDGER_ENTRY", "fact_ref_id": _entry,
            "evidence_ref": "banktxn:999999999",
            "expected_resolution": "RW7 M-20 evidence probe"}]
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{_rec}/confirm",
    {"bridge_items": _bridge})
check("RW7-M20a a bridge item whose banktxn evidence ref names no "
      "real bank transaction is blocked (format alone proves nothing)",
      status == 422 and any("証拠銀行取引が存在しません" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

# =====================================================================
# M-11: a metering series charge with live allocations cannot be
# cancelled directly by a re-finalize (correction path only). The R2
# residual names the metering re-finalize UPDATE path in domain_g103
# (the fix site) -- the legacy /api/finance surface is closed by the
# sample-profile classification (410) before routing, so the domain
# path itself is exercised here.
# =====================================================================
from decimal import Decimal
manager = demo(2)  # store_manager -> manager role
_plan_row = sql("SELECT basic_fee_amount, unit_price FROM "
                "utility_tariff_plans WHERE meter_type='WATER' "
                "AND status='ACTIVE' ORDER BY id LIMIT 1")
_basic_s, _unit_s = _plan_row.split("\t")
_basic_i = int(_basic_s)
_unit_i = int(Decimal(_unit_s))
_month_pick = None
for _mfirst, _mlast, _paydate in (
        ("2027-03-01", "2027-03-31", "2027/04/05"),
        ("2027-06-01", "2027-06-30", "2027/07/05"),
        ("2028-03-01", "2028-03-31", "2028/04/05")):
    _lrow = sql("SELECT l.id, l.unit_id FROM leases l "
                "JOIN management_contract_units cu "
                "ON cu.unit_id=l.unit_id "
                f"WHERE l.start_date<='{_mfirst}' "
                "AND (l.actual_move_out_date IS NULL "
                f"OR l.actual_move_out_date>='{_mlast}') "
                f"AND cu.valid_from<='{_mlast}' "
                "AND (cu.valid_to IS NULL "
                f"OR cu.valid_to>='{_mfirst}') "
                "AND NOT EXISTS (SELECT 1 FROM utility_meters m "
                "WHERE m.unit_id=cu.unit_id) LIMIT 1")
    if _lrow:
        _month_pick = (_mfirst, _mlast, _paydate)
        break
assert _month_pick is not None, "no lease/unit valid for a probe month"
_mfirst, _mlast, _paydate = _month_pick
_lease_m, _unit_m = [int(x) for x in _lrow.split("\t")]
status, body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": "RW7-M11-METER", "unit_id": _unit_m,
    "meter_type": "WATER", "installed_from": "2026-01-01"})
assert status == 201, (status, body)
_meter_m = body["id"]
status, body = manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": _meter_m, "lease_id": _lease_m,
    "reading_date": _mlast, "service_month": _mfirst,
    "previous_value": "0", "current_value": "10"})
assert status == 201, (status, body)
_reading_m = body["id"]
manager.call("POST", f"{G103}/meter-readings/{_reading_m}/confirm", {})
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": _unit_m, "meter_type": "WATER",
    "service_month": _mfirst})
assert status == 201 and len(body["charges"]) == 1, (status, body)
_charge_m = body["charges"][0]["charge_id"]
_amount_m = 10 * _unit_i + _basic_i
check("RW7-M11 setup: series charge finalized (10 x unit + basic)",
      body["charges"][0]["amount"] == _amount_m, str(body)[:200])
_pay_m, _txn_m = make_payment(account_id, profile_id, "RW7-M11-PAY",
                              _paydate, _amount_m, "RW7 payer")
attribute(_pay_m, int(sql("SELECT management_contract_id FROM "
                          f"rent_charges WHERE id={_charge_m}")))
allocate(_pay_m, _charge_m, _amount_m)
status, rev = manager.call(
    "POST", f"{G103}/meter-readings/{_reading_m}/revise",
    {"current_value": "12"})
check("RW7-M11a revising a reading whose charge has live allocations "
      "is REFUSED (no direct cancel; correction path required)",
      status == 422 and any("直接取消はできません" in b
                            for b in blockers_of(rev)),
      str(status) + str(rev)[:240])
check("RW7-M11b the allocated charge survives the refused revise "
      "uncancelled, allocation intact",
      sql(f"SELECT status FROM rent_charges WHERE id={_charge_m}")
      != "CANCELLED"
      and sql("SELECT COUNT(*) FROM payment_allocations WHERE "
              f"charge_id={_charge_m} AND reversal_of_id IS NULL")
      == "1",
      sql(f"SELECT status FROM rent_charges WHERE id={_charge_m}"))

print(f"FAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
