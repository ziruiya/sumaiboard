"""G1-03 RW-8 live tests: R2-RW7 residual rework (M-02, M-05, M-06,
M-09, M-10, M-11, M-16, M-20, M-21, M-30, M-37, M-38, M-39, M-40 --
the 14 confirmed residuals of MARKER
SUMAIBOARD-G1-03-CODE-R2-RW7-20261203). Runs LAST among the g103
suites. Stack: g103test. Exit = failure count.
"""
import sys, os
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
account_id = make_account("RW8-MAIN")
company_id = make_account("RW8-COMP", account_type="COMPANY_FUNDS")
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'RW8-SEED-COMP', 'rw8-seedcomp', {company_id}, NULL,
                'COMPANY_FUNDS', 'RECEIPT', 'IN', 1000000, '2026-11-05',
                '2026-11-01', 'MANUAL_SEED', 1, 4, 4)""")
profile_id = make_profile()
sql("DELETE FROM month_closes WHERE period IN "
    "('2028-01','2028-02','2028-03','2028-04','2028-05','2028-06',"
    "'2028-07','2028-08','2028-09')")
sql("""UPDATE system_configs SET value_json='"ACTIVATED"'
       WHERE config_key='cutover_state:remittance'""")
TDATE = "2028-01-25"


def run_batch(oid, account, date=TDATE, submit=True):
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
            {"bank_reference": f"RW8-{bid}"})
        assert s == 200, (s, b)
    return bid, attempt


def step_up(user_id=4):
    sql(f"""UPDATE auth_sessions SET step_up_at =
            DATE_ADD(UTC_TIMESTAMP(), INTERVAL 1 HOUR)
            WHERE user_id={user_id}""")


def drain_account(account, keep, code):
    """Test fixture: book a ledger OUT so the account's derived
    balance falls to `keep` (the batch account must equal the
    obligations' payout account, so the guard is exercised on the
    RW8-MAIN account itself)."""
    bal = int(sql(
        "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
        "ELSE -amount END),0) FROM fund_ledger_entries "
        f"WHERE fund_account_id={account}"))
    out = bal - keep
    if out > 0:
        sql(f"""INSERT INTO fund_ledger_entries
                (tenant_id, entry_code, transaction_group_id,
                 fund_account_id, management_contract_id,
                 fund_category, entry_type, direction, amount,
                 posting_date, accounting_month, source_type,
                 source_id, created_by, updated_by)
                VALUES (1, '{code}', '{code.lower()}', {account},
                        NULL, 'OWNER_FUNDS', 'MANUAL_ADJUSTMENT',
                        'OUT', {out}, '2028-01-06', '2028-01-01',
                        'MANUAL_SEED', 1, 4, 4)""")


def seed_account(account, amount, code):
    sql(f"""INSERT INTO fund_ledger_entries
            (tenant_id, entry_code, transaction_group_id,
             fund_account_id, management_contract_id, fund_category,
             entry_type, direction, amount, posting_date,
             accounting_month, source_type, source_id, created_by,
             updated_by)
            VALUES (1, '{code}', '{code.lower()}', {account}, NULL,
                    'OWNER_FUNDS', 'RECEIPT', 'IN', {amount},
                    '2028-01-05', '2028-01-01', 'MANUAL_SEED', 1, 4, 4)""")


# =====================================================================
# M-06: UNKNOWN with NO confirmed debit still occupies the obligation
# (execution-unresolved occupation, independent of cash H).
# =====================================================================
_c, stl_a, _b = build_finalized_settlement(
    "RW8A", 30000, month="2028-01-01", pay_date="2028/01/16",
    account_id=account_id, profile_id=profile_id)
ob_a = obligation_of(stl_a)
_bid, att_a = run_batch(ob_a["id"], account_id, date="2028-01-20")
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE", "lines": [{
        "attempt_id": att_a, "result": "UNKNOWN",
        "actual_amount": 0, "debit_confirmed": False,
        "bank_value_date": "2028-01-25"}]})
assert status == 201, (status, body)
ob_a = obligation_of(stl_a)
dims_a = ob_a["dimensions"]
check("RW8-M06a an UNKNOWN attempt with ZERO confirmed debit keeps "
      "the obligation UNKNOWN (not OPEN) with the full unresolved "
      "occupation and nothing executable",
      ob_a["status"] == "UNKNOWN"
      and dims_a["unresolved_unknown"] == 30000
      and dims_a["held_unknown"] == 0
      and dims_a["executable_remaining"] == 0,
      str(ob_a["status"]) + str(dims_a))
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob_a['id']}/resend",
    {"amount": 1000, "transfer_date": "2028-01-26"})
check("RW8-M06b resend over an unresolved UNKNOWN attempt is "
      "refused (the occupation is not silently released)",
      status == 422, str(status) + str(body)[:200])

# =====================================================================
# M-06: a SUPPLEMENTARY settlement that never generated its own
# remittance obligation is NOT a lawful release fact for P_d.
# =====================================================================
_c, stl_b, _b = build_finalized_settlement(
    "RW8B", 20000, month="2028-02-01", pay_date="2028/02/16",
    account_id=account_id, profile_id=profile_id)
ob_b = obligation_of(stl_b)
_bid, att_b = run_batch(ob_b["id"], account_id, date="2028-02-20")
import_result([{"attempt_id": att_b, "result": "SUCCEEDED",
                "actual_amount": 15000, "debit_confirmed": True,
                "bank_value_date": "2028-02-25"}])
diff_b = int(sql("SELECT id FROM remittance_differences "
                 f"WHERE obligation_id={ob_b['id']} AND status='OPEN'"))
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date, opening_available_balance,
         collected_income, management_fee, approved_expenses,
         adjustment_amount, payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind, original_settlement_id, created_by,
         updated_by)
        VALUES (1, 'RW8-SUPP-NOOB', {_c}, '2028-02-01', '2028-02-28',
                0, 0, 0, 0, 0, 9000, 0, 0, '{{}}', 'FINALIZED',
                'SUPPLEMENTARY', {stl_b}, 4, 4)""")
supp_b = int(sql("SELECT id FROM owner_settlements "
                 "WHERE settlement_code='RW8-SUPP-NOOB'"))
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_b}/resolve",
    {"bearer": "OWNER", "note": "RW8 supplementary without obligation",
     "disposition_kind": "SUPPLEMENTARY_SETTLEMENT",
     "supplementary_settlement_id": supp_b})
check("RW8-M06c a SUPPLEMENTARY settlement whose finalize never "
      "generated a remittance obligation cannot discharge a "
      "difference (a payable figure alone is not a release fact)",
      status == 422 and any("送金義務が生成されていない" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

# =====================================================================
# M-38: account sufficiency binds at execution authorization
# (submit / first exposure), never at generation.
# =====================================================================
_c, stl_c, _b = build_finalized_settlement(
    "RW8C", 25000, month="2028-03-01", pay_date="2028/03/16",
    account_id=account_id, profile_id=profile_id)
ob_c = obligation_of(stl_c)
drain_account(account_id, 10000, "RW8-DRAIN-C")
s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2028-03-20",
    "obligation_ids": [ob_c["id"]]})
bid_c = batch["id"]
exec1.call("POST", f"{G103}/remittance-batches/{bid_c}/approve", {})
s, b = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_c}/generate-file", {})
check("RW8-M38a file generation is NOT blocked by the payout "
      "account's balance (generation is not the binding point)",
      s == 200, str(s) + str(b)[:200])
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_c}/submit",
    {"bank_reference": "RW8-C"})
check("RW8-M38b submit (execution authorization) on an unfunded "
      "payout account is refused by the sufficiency guard",
      status == 422 and any("実残高が不足" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])
seed_account(account_id, 100000, "RW8-SEED-PAY")
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_c}/submit",
    {"bank_reference": "RW8-C"})
check("RW8-M38c once the account is funded, submit succeeds",
      status == 200, str(status) + str(body)[:200])

_c, stl_d, _b = build_finalized_settlement(
    "RW8D", 25000, month="2028-04-01", pay_date="2028/04/16",
    account_id=account_id, profile_id=profile_id)
ob_d = obligation_of(stl_d)
drain_account(account_id, 10000, "RW8-DRAIN-D")
s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2028-04-20",
    "obligation_ids": [ob_d["id"]]})
bid_d = batch["id"]
exec1.call("POST", f"{G103}/remittance-batches/{bid_d}/approve", {})
finance.call("POST", f"{G103}/remittance-batches/{bid_d}/generate-file",
             {})
step_up()
status, body = exec1.call(
    "GET", f"{G103}/remittance-batches/{bid_d}/file")
check("RW8-M38d the FIRST file exposure is also an execution "
      "authorization point: download on an unfunded account is "
      "refused before any exposure is recorded",
      status == 422 and any("実残高が不足" in b
                            for b in blockers_of(body))
      and sql("SELECT exposed_at IS NULL FROM remittance_batches "
              f"WHERE id={bid_d}") == "1",
      str(status) + str(body)[:240])
seed_account(account_id, 100000, "RW8-SEED-PAY2")
step_up()  # the first download attempt consumed the step-up
status, body = exec1.call(
    "GET", f"{G103}/remittance-batches/{bid_d}/file")
check("RW8-M38e after funding, the download delivers and records "
      "the exposure", status == 200
      and sql("SELECT exposed_at IS NOT NULL FROM remittance_batches "
              f"WHERE id={bid_d}") == "1",
      str(status) + str(body)[:200])

# =====================================================================
# M-39: a commit failure after the temp write leaves NO published
# file and no DB ownership (fault injection on file_links).
# =====================================================================
_c, stl_e, _b = build_finalized_settlement(
    "RW8E", 25000, month="2028-05-01", pay_date="2028/05/16",
    account_id=account_id, profile_id=profile_id)
ob_e = obligation_of(stl_e)
s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2028-05-20",
    "obligation_ids": [ob_e["id"]]})
bid_e = batch["id"]
exec1.call("POST", f"{G103}/remittance-batches/{bid_e}/approve", {})
# Fault injection without SUPER privilege: the file_links table
# vanishes mid-flight, so the generate operation fails AFTER the
# temp file write and the stored_files insert, inside the DB
# transaction -- the rollback boundary the M-39 fix governs.
sql("RENAME TABLE file_links TO file_links_rw8_bak")
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_e}/generate-file", {})
check("RW8-M39a generation with an injected mid-transaction "
      "failure does not complete",
      status >= 400, str(status) + str(body)[:200])
check("RW8-M39b the failed generation leaves the batch APPROVED "
      "and owns no stored file (no orphan publication)",
      sql("SELECT batch_status FROM remittance_batches "
          f"WHERE id={bid_e}") == "APPROVED"
      and sql("SELECT COUNT(*) FROM stored_files "
              f"WHERE storage_key LIKE 'zengin/{bid_e}-%'") == "0")
sql("RENAME TABLE file_links_rw8_bak TO file_links")
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{bid_e}/generate-file", {})
check("RW8-M39c generation recovers cleanly once the fault is "
      "removed", status == 200
      and sql("SELECT batch_status FROM remittance_batches "
              f"WHERE id={bid_e}") == "GENERATED",
      str(status) + str(body)[:200])

# =====================================================================
# M-40: the shared consumption claim also binds the REVERSE order --
# expense execution first, transfer leg second, same bank fact.
# (Helpers mirror the RW-4 suite's local drivers.)
# =====================================================================
def bank_txn8(account, direction, amount, date):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account}, '{date}', '{direction}', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account} "
                   f"AND direction='{direction}'"))


def make_expense8(contract_id, tag, amount):
    status, body = finance.call("POST", f"{G103}/expenses", {
        "management_contract_id": contract_id, "source_type": "MANUAL",
        "source_reference": f"RW8-{tag}",
        "description": f"RW8費用 {tag}",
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


contract_x = clone_contract("RW8X")
plan_x = make_plan("RW8X", 1, "0.050000")
set_terms(contract_x, plan_x, plan_snapshot(plan_x, "RW8X"))
_item_x, liab_x = make_expense8(contract_x, "X", 12000)
s, b = finance.call("POST", f"{G103}/payment-instructions", {
    "instruction_code": "RW8-X-INS", "payee_party_id": PAYEE_PARTY,
    "payer_fund_source": "COMPANY_FUNDS", "fund_account_id": company_id,
    "scheduled_date": "2027-06-25", "idempotency_key": "rw8-x-ins",
    "lines": [{"liability_id": liab_x, "amount": 12000,
               "fund_source_kind": "FRESH_FUNDS"}]})
assert s == 201, (s, b)
ins_x = b["id"]
finance.call("POST", f"{G103}/payment-instructions/{ins_x}/submit", {})
s, b = exec1.call(
    "POST", f"{G103}/payment-instructions/{ins_x}/approve", {})
assert s == 200, (s, b)
line_x = b["lines"][0]["id"]
txn_x = bank_txn8(company_id, "OUT", 12000, "2027-06-25")
status, body = finance.call(
    "POST",
    f"{G103}/payment-instructions/{ins_x}/lines/{line_x}/execute",
    {"amount": 12000, "paid_date": "2027-06-25",
     "bank_evidence_ref": f"banktxn:{txn_x}"})
check("RW8-M40a an expense execution consumes the real bank fact",
      status == 201 and body.get("payment_id"),
      str(status) + str(body)[:200])
comp2_id = make_account("RW8-COMP2", account_type="COMPANY_FUNDS")
s, b = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": company_id, "to_account_id": comp2_id,
    "amount": 12000, "reason": "RW8 M-40 reverse order",
    "management_contract_id": BASE_CONTRACT,
    "fund_category": "COMPANY_FUNDS",
    "idempotency_key": "rw8-xfer-x"})
assert s == 201, (s, b)
xfer_x = b["id"]
status, body = finance.call("POST", f"{G103}/transfers/{xfer_x}/legs", {
    "leg": "OUT", "funds_date": "2027-06-25",
    "bank_transaction_id": txn_x})
check("RW8-M40b the SAME bank fact cannot then fund a transfer leg "
      "(reverse order is inside the shared consumption claim)",
      status == 422 and any("消費されて" in bl
                            for bl in blockers_of(body)),
      str(status) + str(body)[:240])

# =====================================================================
# M-21: an UNPOSTED (draft) migration batch delimits nothing -- a
# post-boundary receipt is not frozen by a merely registered batch.
# =====================================================================
status, body = finance.call("POST", f"{G102}/migration-batches", {
    "batch_code": "RW8-DRAFT-CUT", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "rw8 draft cutoff", "cutoff_date": "2027-12-31",
    "first_open_month": "2028-01-01", "control_totals": {}})
draft_batch = body["id"] if status == 201 else 0
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         created_by, updated_by)
        VALUES (1, {account_id}, '2027-06-15', 'IN', 4321,
                '新規', 'CLEAN', 'IMPORTED', 4, 4)""")
txn_d = int(sql("SELECT MAX(id) FROM bank_transactions "
                f"WHERE fund_account_id={account_id} AND amount=4321"))
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_d}/isolate", {})
check("RW8-M21a a receipt after every POSTED boundary converts "
      "normally even though a DRAFT batch claims a later cutoff "
      "(unapproved batches extend no boundary)",
      status == 200
      and sql("SELECT COUNT(*) FROM fund_ledger_entries "
              "WHERE source_type='BANK_TXN' "
              f"AND source_id={txn_d}") == "1",
      str(status) + str(body)[:200])

# =====================================================================
# M-09: sync-opening writes ONLY into the locked month set -- a
# payment in a PREPARED month is skipped, one in an open month is
# attributed.
# =====================================================================
finance.call("POST", f"{G103}/month-closes/2028-07/prepare", {})


def sql_payment(code, date, key):
    sql(f"""INSERT INTO payments
            (tenant_id, payment_code, received_date, amount,
             payer_name, payment_source, fund_account_id,
             management_contract_id, external_reference,
             idempotency_key, status, created_by, updated_by)
            VALUES (1, '{code}', '{date}', 5000, 'RW8 payer',
                    'BANK_TRANSFER', {account_id}, {BASE_CONTRACT},
                    NULL, '{key}', 'UNALLOCATED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM payments "
                   f"WHERE payment_code='{code}'"))


pay_prep = sql_payment("RW8-PAY-PREP", "2028-07-10", "rw8-pay-prep")
pay_open = sql_payment("RW8-PAY-OPEN", "2028-08-10", "rw8-pay-open")
status, body = finance.call(
    "POST", f"{G103}/attributions/sync-opening", {})
check("RW8-M09a sync-opening skips the payment whose month is "
      "outside the locked set (PREPARED month)",
      sql("SELECT COUNT(*) FROM payment_attributions "
          f"WHERE payment_id={pay_prep}") == "0",
      str(status) + str(body)[:200])
check("RW8-M09b sync-opening attributes the payment in an open "
      "month of the locked set",
      sql("SELECT COUNT(*) FROM payment_attributions "
          f"WHERE payment_id={pay_open}") == "1",
      str(status) + str(body)[:200])

# =====================================================================
# M-37: an APPROVED settlement's offset is an occupation, NOT a
# settled fact -- the month-close snapshot still reports the
# advance-refund obligation as open until FINALIZED.
# =====================================================================
def advance_fixture(tag, month, settle_status):
    contract = clone_contract(tag)
    sql(f"""INSERT INTO expense_items
            (tenant_id, source_type, source_reference,
             management_contract_id, description, amount, tax_amount,
             incurred_month, status, confirmed_at, confirmed_by,
             created_by, updated_by)
            VALUES (1, 'MANUAL', 'RW8-{tag}', {contract},
                    'RW8 advance fixture', 7000, 0, '{month}',
                    'CONFIRMED', UTC_TIMESTAMP(6), 4, 4, 4)""")
    item = int(sql("SELECT MAX(id) FROM expense_items "
                   f"WHERE source_reference='RW8-{tag}'"))
    sql(f"""INSERT INTO expense_liabilities
            (tenant_id, expense_item_id, cost_bearer_type,
             cost_bearer_party_id, amount, tax_amount, created_by,
             updated_by)
            VALUES (1, {item}, 'OWNER', NULL, 7000, 0, 4, 4)""")
    liab = int(sql("SELECT MAX(id) FROM expense_liabilities "
                   f"WHERE expense_item_id={item}"))
    sql(f"""INSERT INTO expense_payments
            (tenant_id, expense_item_id, liability_id, paid_date,
             paid_amount, payer_fund_source, fund_account_id,
             payee_party_id, entry_kind, payment_group_id,
             accounting_month, idempotency_key, created_by,
             updated_by)
            VALUES (1, {item}, {liab}, '{month}', 7000,
                    'COMPANY_FUNDS', {company_id}, {PAYEE_PARTY},
                    'ACTUAL', 'RW8-ADV-{tag}', '{month}',
                    'rw8-adv-pay-{tag}', 4, 4)""")
    pay = int(sql("SELECT MAX(id) FROM expense_payments "
                  f"WHERE idempotency_key='rw8-adv-pay-{tag}'"))
    sql(f"""INSERT INTO advance_refund_obligations
            (tenant_id, liability_id, origin_payment_id, amount,
             occurred_accounting_month, status, idempotency_key,
             created_by, updated_by)
            VALUES (1, {liab}, {pay}, 7000, '{month}', 'OPEN',
                    'rw8-adv-{tag}', 4, 4)""")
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
            VALUES (1, 'RW8-STL-{tag}', {contract}, '{month}',
                    '{month}', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}',
                    '{settle_status}', 'REGULAR', 4, 4)""")
    stl = int(sql("SELECT MAX(id) FROM owner_settlements "
                  f"WHERE settlement_code='RW8-STL-{tag}'"))
    sql(f"""INSERT INTO settlement_lines
            (tenant_id, settlement_id, line_type, source_type,
             source_id, amount, tax_amount, description, created_by, updated_by)
            VALUES (1, {stl}, 'ADJUSTMENT', 'ADVANCE_REFUND_OBLIGATION',
                    {obl}, 7000, 0, 'RW8 fixture offset line', 4, 4)""")
    return obl


def snapshot_open_obligations(period):
    raw = sql("SELECT snapshot_json FROM month_closes "
              f"WHERE period='{period}' "
              "ORDER BY snapshot_version DESC LIMIT 1")
    import json as _json
    snap = _json.loads(raw)
    return {e["obligation_id"]
            for e in snap["advance_refund_obligations_open"]}


obl_app = advance_fixture("RW8M37A", "2028-08-01", "APPROVED")
finance.call("POST", f"{G103}/month-closes/2028-08/prepare", {})
check("RW8-M37a an obligation offset only by an APPROVED "
      "settlement is still OPEN in the close snapshot (approval is "
      "occupation, not settlement)",
      obl_app in snapshot_open_obligations("2028-08"))
obl_fin = advance_fixture("RW8M37B", "2028-09-01", "FINALIZED")
finance.call("POST", f"{G103}/month-closes/2028-09/prepare", {})
check("RW8-M37b the same obligation offset by a FINALIZED "
      "settlement is settled and leaves the open list",
      obl_fin not in snapshot_open_obligations("2028-09"))

# =====================================================================
# M-30: the close premise iterates the FULL applicable contract
# set -- a contract whose only fact is an expense item is checked.
# =====================================================================
contract_m30 = clone_contract("RW8M30")
sql(f"""INSERT INTO expense_items
        (tenant_id, source_type, source_reference,
         management_contract_id, description, amount, tax_amount,
         incurred_month, status, confirmed_at, confirmed_by,
         created_by, updated_by)
        VALUES (1, 'MANUAL', 'RW8-M30', {contract_m30},
                'RW8 expense-only contract', 3000, 0, '2028-06-01',
                'CONFIRMED', UTC_TIMESTAMP(6), 4, 4, 4)""")
finance.call("POST", f"{G103}/month-closes/2028-06/prepare", {})
status, body = exec1.call(
    "POST", f"{G103}/month-closes/2028-06/close", {})
check("RW8-M30a close checks the expense-only contract (no rent "
      "charge in the month): its missing settlement/disposition "
      "is a blocker",
      status == 422 and any(
          f"契约 {contract_m30} の精算が FINALIZED でも" in b
          for b in blockers_of(body)),
      str(status) + str(body)[:300])
sql(f"""INSERT INTO contract_month_dispositions
        (tenant_id, management_contract_id, period_month, result,
         status, revision, evidence_snapshot, created_by, updated_by)
        VALUES (1, {contract_m30}, '2028-06-01', 'SKIPPED',
                'CONFIRMED', 1, '{{}}', 4, 4)""")
status, body = exec1.call(
    "POST", f"{G103}/month-closes/2028-06/close", {})
check("RW8-M30b with a CONFIRMED disposition registered, that "
      "contract's blocker is gone (other premises may still block)",
      not any(f"契约 {contract_m30} の精算が" in b
              for b in blockers_of(body)),
      str(status) + str(body)[:300])

# =====================================================================
# M-16: a confirmed reconciliation is superseded by a NEW revision
# on regeneration (the real revision state machine, EX-25's
# subject) -- not by an unrelated SKIPPED mechanism.
# =====================================================================
m16_account = make_account("RW8-M16", account_type="COMPANY_FUNDS")
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": m16_account, "period_month": "2028-05-01",
    "statement_balance": 0,
    "statement_evidence_file_id": int(sql(
        "SELECT MIN(id) FROM stored_files"))})
assert status == 201, (status, body)
rec1 = body["id"]
rev1 = int(body["revision"])
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{rec1}/confirm",
    {"bridge_items": []})
assert status == 200, (status, body)
# Section 2.4's real revision machine: a NEW ledger fact on the
# account (booked through the real import -> classify -> convert
# path) changes the watermark, the CONFIRMED revision is
# INVALIDATED automatically, and regeneration mints the next
# revision. (SUPERSEDED is not a reconciliation status in this
# product; the earlier draft asserted a state machine the product
# does not have.)
make_payment(m16_account, profile_id, "RW8-M16-PAY", "2028/05/16",
             12345, TENANT_NAME)
new_bal = int(sql(
    "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
    "ELSE -amount END),0) FROM fund_ledger_entries "
    f"WHERE fund_account_id={m16_account}"))
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": m16_account, "period_month": "2028-05-01",
    "statement_balance": new_bal,
    "statement_evidence_file_id": int(sql(
        "SELECT MIN(id) FROM stored_files"))})
check("RW8-M16a a new ledger fact INVALIDATES the confirmed "
      "reconciliation and regeneration mints the next revision "
      "(the real section 2.4 revision state machine)",
      status == 201 and int(body["revision"]) == rev1 + 1
      and sql("SELECT status FROM fund_account_reconciliations "
              f"WHERE id={rec1}") == "INVALIDATED",
      str(status) + str(body)[:240])


# =====================================================================
# M-11: a basic-only series (basic-fee lease without readings) gets
# its identity from the FULL billing facts -- a tariff version
# change mints a new series instead of reusing the old charge.
# =====================================================================
manager = demo(2)
row = None
for _m in ("2028-05",):
    row = sql(
        "SELECT cu.unit_id, l.id FROM management_contract_units cu "
        "JOIN leases l ON l.unit_id=cu.unit_id AND l.tenant_id=1 "
        f"WHERE cu.valid_from<='{_m}-31' "
        f"AND (cu.valid_to IS NULL OR cu.valid_to>='{_m}-01') "
        f"AND l.start_date<='{_m}-31' "
        "AND (l.actual_move_out_date IS NULL "
        f"OR l.actual_move_out_date>='{_m}-31') "
        "AND NOT EXISTS (SELECT 1 FROM utility_meters mm "
        "WHERE mm.unit_id=cu.unit_id) LIMIT 1")
    if row:
        break
unit_m, lease_m = [int(x) for x in row.split("\t")]
lease_m2 = clone_row("leases", lease_m, {
    "start_date": "'2028-05-15'", "lease_code": "'RW8-L2-202805'"},
    "lease_code='RW8-L2-202805'")
status, body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": "RW8-M11-METER", "unit_id": unit_m,
    "meter_type": "WATER", "installed_from": "2028-01-01"})
meter_m = body["id"]
status, body = manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": meter_m, "lease_id": lease_m,
    "reading_date": "2028-05-31", "service_month": "2028-05-01",
    "previous_value": "0", "current_value": "10"})
reading_m = body["id"]
manager.call("POST", f"{G103}/meter-readings/{reading_m}/confirm", {})
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_m, "meter_type": "WATER",
    "service_month": "2028-05-01"})
assert status == 201, (status, body)
basic_charge_v1 = int(sql(
    "SELECT id FROM rent_charges WHERE lease_id=" + str(lease_m2)
    + " AND source_type='UTILITY_METERING' "
      "AND service_month='2028-05-01' AND status<>'CANCELLED'"))
amt_v1 = int(sql(f"SELECT amount FROM rent_charges "
                 f"WHERE id={basic_charge_v1}"))
check("RW8-M11a the reading-less month-end lease carries a "
      "basic-only series charge (basic fee only)",
      amt_v1 == 1000, str(amt_v1))
v1_plan_id = int(sql(
    "SELECT id FROM utility_tariff_plans WHERE meter_type='WATER' "
    "AND status='ACTIVE' AND effective_to IS NULL "
    "ORDER BY id LIMIT 1"))
sql(f"UPDATE utility_tariff_plans SET effective_to='2028-05-01' "
    f"WHERE id={v1_plan_id}")
status, plan2 = exec1.call("POST", f"{G103}/utility-tariff-plans", {
    "meter_type": "WATER",
    "charge_type_id": int(sql(
        "SELECT charge_type_id FROM utility_tariff_plans "
        "WHERE meter_type='WATER' AND status='ACTIVE' "
        "ORDER BY id LIMIT 1")),
    "basic_fee_amount": 3000, "unit_price": "250.0000",
    "rounding_rule": "FLOOR", "effective_from": "2028-05-01"})
assert status == 201, (status, plan2)
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_m, "meter_type": "WATER",
    "service_month": "2028-05-01"})
basic_charge_v2 = int(sql(
    "SELECT id FROM rent_charges WHERE lease_id=" + str(lease_m2)
    + " AND source_type='UTILITY_METERING' "
      "AND service_month='2028-05-01' AND status<>'CANCELLED'"))
check("RW8-M11b a tariff version change mints a NEW basic-only "
      "series (old charge corrected away, new charge at the new "
      "basic fee) -- the fixed placeholder fingerprint is gone",
      status == 201 and basic_charge_v2 != basic_charge_v1
      and sql("SELECT status FROM rent_charges "
              f"WHERE id={basic_charge_v1}") == "CANCELLED"
      and int(sql("SELECT amount FROM rent_charges "
                  f"WHERE id={basic_charge_v2}")) == 3000,
      str(status) + str(body)[:240])


# Operator flow completion (moved here so M40b still meets the raw
# consumed-but-unclassified row): the bank row consumed by the M40a
# expense execution is classified with its fact identity -- an
# unclassified IMPORTED row would otherwise stay a reconciliation
# anomaly forever (classification is a separate step from
# consumption in the product flow, section 2.4 anomaly rule).
s, b = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_x}/classify",
    {"nature_kind": "OTHER",
     "nature_fact_ref": "expense_payment:rw8-x"})
assert s == 200, (s, b)

# =====================================================================
# M-20: bridge derivation follows the ACTUAL legs and bank
# evidence at month-end, never the account role alone.
# =====================================================================
evidence_file = int(sql("SELECT MIN(id) FROM stored_files"))


sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type,
         source_id, created_by, updated_by)
        VALUES (1, 'RW8-SEED-BRIDGE', 'rw8-seedbridge', {company_id},
                {BASE_CONTRACT}, 'COMPANY_FUNDS', 'RECEIPT', 'IN',
                500000, '2028-05-05', '2028-05-01', 'MANUAL_SEED', 1,
                4, 4)""")


def make_transfer8(amount, key):
    s, b = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": company_id, "to_account_id": comp2_id,
        "amount": amount, "reason": "RW8 M-20 bridge",
        "management_contract_id": BASE_CONTRACT,
        "fund_category": "COMPANY_FUNDS",
        "idempotency_key": key})
    assert s == 201, (s, b)
    return b["id"]


def ledger_balance(account, upto="2028-05-31"):
    return int(sql(
        "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
        "ELSE -amount END),0) FROM fund_ledger_entries "
        f"WHERE fund_account_id={account} "
        f"AND posting_date<='{upto}'"))


def bridge_confirm(account, month, item, statement_delta=0):
    # statement_balance is the BANK-side balance: for an in-transit
    # OUT leg the bank still holds the money, so the statement is
    # the ledger balance plus the in-transit amount (statement_delta
    # is signed from the bank's point of view).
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


# classic: OUT leg booked in the ledger, no bank evidence yet.
t1 = make_transfer8(5000, "rw8-xfer-t1")
# RW-13 fixture alignment: verify the source for the in-transit OUT leg.
m20_fact_source = make_fact_source(
    company_id, "OUT", 5000, "2028-05-10", evidence_file, "RW8-M20-BRIDGE-T1")
status, body = exec1.call("POST", f"{G103}/transfers/{t1}/legs", {
    "leg": "OUT", "funds_date": "2028-05-10",
    "evidence_file_id": evidence_file,
    # RW-10 (M-02, OPTION_C) fixture adaptation: the in-transit leg
    # is registered on qualified business evidence -- an authorized
    # confirmer (user 4, executive) confirms the structured leg fact
    # bound to the evidence file. The M-20 bridge expectations are
    # unchanged (closing condition 5).
    "fact_confirmation": {
        "confirmer_user_id": 4, "account_id": company_id,
        "direction": "OUT", "amount": 5000,
        "funds_date": "2028-05-10", "evidence_file_id": evidence_file,
        "fact_source_id": m20_fact_source,
        "fact_ref": "RW8-M20-BRIDGE-T1"}})
assert status == 201, (status, body)
item_t1 = {"direction": "LEDGER_ONLY", "amount": 5000,
           "fact_ref_type": "TRANSFER", "fact_ref_id": t1,
           "evidence_ref": f"stored_file:{evidence_file}",
           "expected_resolution": "翌月に銀行側へ到達予定"}
status, body = bridge_confirm(company_id, "2028-05-01", item_t1,
                              statement_delta=5000)
check("RW8-M20a the classic in-transit OUT leg (ledger booked, "
      "bank pending) bridges as LEDGER_ONLY",
      status == 200 and body.get("status") == "CONFIRMED",
      str(status) + str(body)[:240])
# OUT leg WITH bank evidence inside the month: both sides agree.
t2 = make_transfer8(7000, "rw8-xfer-t2")
txn_t2 = bank_txn8(company_id, "OUT", 7000, "2028-05-10")
status, body = finance.call("POST", f"{G103}/transfers/{t2}/legs", {
    "leg": "OUT", "funds_date": "2028-05-10",
    "bank_transaction_id": txn_t2})
assert status == 201, (status, body)
item_t2 = dict(item_t1, amount=7000, fact_ref_id=t2)
status, body = bridge_confirm(company_id, "2028-05-01", item_t2)
check("RW8-M20b an OUT leg whose bank evidence already landed in "
      "the month has NO timing difference and cannot be bridged",
      status == 422 and any("時期差異がありません" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])
# IN-first: the IN leg occurred, the OUT leg has not.
t3 = make_transfer8(9000, "rw8-xfer-t3")
txn_t3 = bank_txn8(comp2_id, "IN", 9000, "2028-05-12")
status, body = finance.call("POST", f"{G103}/transfers/{t3}/legs", {
    "leg": "IN", "funds_date": "2028-05-12",
    "bank_transaction_id": txn_t3})
assert status == 201, (status, body)
item_t3 = dict(item_t1, amount=9000, fact_ref_id=t3)
status, body = bridge_confirm(company_id, "2028-05-01", item_t3)
check("RW8-M20c on the source account of an IN-first transfer, "
      "the OUT leg has not occurred: no bridge may be derived "
      "from the account role",
      status == 422 and any("OUT 腿は未発生" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])

# =====================================================================
# M-10: the global gate verifies the READY-scoped contracts by
# computation -- a scoped contract whose facts diverge after its
# READY was earned blocks the global ACTIVATED.
# =====================================================================
# September contains unrelated RW7 and RW8 synthetic settlements with
# empty calculation snapshots. Run the READY recheck in its own month.
check_month = "2028-10-01"
match_cid = None
for cid in sql("SELECT DISTINCT management_contract_id "
               "FROM owner_settlements LIMIT 60").split("\n"):
    if not cid:
        continue
    s, b = finance.call(
        "GET", f"{G103}/settlements-dual-check"
               f"?management_contract_id={cid}"
               f"&period_month={check_month}")
    if s == 200 and b.get("match"):
        match_cid = int(cid)
        break
check("RW8-M10a a dual-check-matching contract is found for the "
      "READY scope test", match_cid is not None)
sql("""UPDATE system_configs SET value_json='"READY"'
       WHERE config_key='cutover_state:remittance'""")
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": check_month,
    "reason": "RW8 M-10 READY scope", "management_contract_id": match_cid,
    "period_month": check_month})
check("RW8-M10b the contract earns its READY marker by computation",
      status == 200 and body.get("contract_state") == "READY",
      str(status) + str(body)[:200])
template_v = int(sql("SELECT id FROM contract_terms_versions "
                     f"WHERE contract_id={match_cid} "
                     "ORDER BY id LIMIT 1"))
poison_v = clone_row("contract_terms_versions", template_v, {
    "terms_version": "99", "effective_from": f"'{check_month}'",
    "effective_to": "NULL", "version_status": "'EFFECTIVE'",
    "supersedes_version_id": "NULL", "source_amendment_id": "NULL"},
    f"contract_id={match_cid} AND terms_version=99")
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": check_month,
    "reason": "RW8 M-10 poisoned scope", "period_month": check_month})
check("RW8-M10c with the scoped contract's facts poisoned after "
      "READY, the global ACTIVATED is blocked by the gate",
      status == 422, str(status) + str(body)[:240])
sql(f"DELETE FROM contract_terms_versions WHERE id={poison_v}")
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": check_month,
    "reason": "RW8 M-10 verified scope", "period_month": check_month})
check("RW8-M10d with the scope verified again, the global "
      "ACTIVATED passes and records the verified contract set",
      status == 200
      and match_cid in (body.get("verified_contract_ids") or []),
      str(status) + str(body)[:240])

# =====================================================================
# M-16 / EX-07(2): an independent counterexample fixture -- a
# contract whose ONLY inflow is an unattributed payment never sees
# that money in its settlement (unidentified funds are excluded
# from settlement and remittance by construction, now proven).
# =====================================================================
contract_u = clone_contract("RW8U")
plan_u = make_plan("RW8U", 1, "0.050000")
set_terms(contract_u, plan_u, plan_snapshot(plan_u, "RW8U"))
pay_u, _txn_u = make_payment(account_id, profile_id, "RW8-UNIDENT",
                             "2028/10/16", 424242, TENANT_NAME)
# NOTE: no attribute() call -- the payment stays UNIDENTIFIED.
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_u, "period_month": "2028-10-01"})
check("RW8-M16b a contract whose only inflow is unattributed "
      "settles with collected = 0 and payable = 0 (unidentified "
      "funds never enter settlement or remittance)",
      status == 201 and int(body.get("collected_income") or 0) == 0
      and int(body.get("payable_amount") or 0) == 0,
      str(status) + str(body)[:240])

# =====================================================================
# M-16 / EX-10: a compensation booked after a month is CLOSED
# (supplementary chained to the closed month's settlement,
# accounted in the next open month) leaves the closed month's
# frozen snapshot byte-identical.
# =====================================================================
closed_row = sql("SELECT snapshot_sha256 FROM month_closes "
                 "WHERE period='2026-08' AND status='CLOSED' "
                 "ORDER BY snapshot_version DESC LIMIT 1")
# The close suite closed 2026-08 (an empty month) but no FINALIZED
# FINAL settlement belongs to it; fabricate the original settlement
# row for that closed month directly (the advance_fixture precedent
# in this suite) -- the supplementary booking path and the snapshot
# read-back under test are fully real.
contract_c = clone_contract("RW8M16C")
plan_c = make_plan("RW8M16C", 1, "0.050000")
set_terms(contract_c, plan_c, plan_snapshot(plan_c, "RW8M16C"))
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date,
         opening_available_balance, collected_income,
         management_fee, approved_expenses, adjustment_amount,
         payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot,
         status, settlement_kind, created_by, updated_by)
        VALUES (1, 'RW8-STL-M16C', {contract_c}, '2026-08-01',
                '2026-08-01', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}',
                'FINALIZED', 'FINAL', 4, 4)""")
orig_closed = sql("SELECT id FROM owner_settlements "
                  "WHERE settlement_code='RW8-STL-M16C'")
check("RW8-M16c0 the close suite's CLOSED month (2026-08) and a "
      "FINALIZED FINAL settlement of that month exist for the "
      "invariance test",
      bool(closed_row) and bool(orig_closed),
      f"sha={closed_row[:12]} orig={orig_closed}")
if closed_row and orig_closed:
    status, body = finance.call("POST", f"{G103}/settlements/supplementary", {
        "original_settlement_id": int(orig_closed),
        "accounting_month": "2027-01-01"})
    check("RW8-M16c post-close compensation is booked as a "
          "supplementary in the next open month, and the CLOSED "
          "month's snapshot hash is unchanged",
          status == 201
          and sql("SELECT snapshot_sha256 FROM month_closes "
                  "WHERE period='2026-08' AND status='CLOSED' "
                  "ORDER BY snapshot_version DESC LIMIT 1")
          == closed_row,
          str(status) + str(body)[:240])

print(f"FAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
