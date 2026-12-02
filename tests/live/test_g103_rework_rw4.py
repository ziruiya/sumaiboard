"""G1-03 RW-4 live tests: expense / settlement / reconciliation
confirmation P0 rework (M-07, M-19, M-20, M-24, M-25, M-26, M-37,
M-40).

Runs LAST among the g103 suites. Stack: g103test.
Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

activate_cutover()
owner_acct = make_account("RW4-OWN")
company_acct = make_account("RW4-COMP", account_type="COMPANY_FUNDS")
profile_id = make_profile()
PAYEE = PAYEE_PARTY
sql("DELETE FROM month_closes WHERE period IN "
    "('2027-06','2027-07','2027-08','2027-11')")


def ensure_destination():
    n = sql("SELECT COUNT(*) FROM remittance_destinations "
            f"WHERE payee_party_id={PAYEE} AND status='ACTIVE'")
    if n == "0":
        make_destination(PAYEE, "ﾃｽﾄﾀﾛｳ")


ensure_destination()


def seed_ledger(account_id, contract_id, category, amount, tag):
    sql(f"""INSERT INTO fund_ledger_entries
           (tenant_id, entry_code, transaction_group_id, fund_account_id,
            management_contract_id, fund_category, entry_type, direction,
            amount, posting_date, accounting_month, source_type, source_id)
           VALUES (1, 'RW4LED-{tag}', 'RW4LED-{tag}', {account_id},
           {contract_id}, '{category}', 'OPENING', 'IN', {amount},
           '2026-11-05', '2026-11-01', 'OPENING_BALANCE', 0)""")


def bank_txn(account_id, direction, amount, date="2026-11-25"):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '{date}', '{direction}', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account_id} "
                   f"AND direction='{direction}'"))


def bank_out_ref(account_id, amount, date="2026-11-25"):
    return f"banktxn:{bank_txn(account_id, 'OUT', amount, date)}"


def make_expense(contract_id, tag, amount, confirm=True):
    status, body = finance.call("POST", f"{G103}/expenses", {
        "management_contract_id": contract_id, "source_type": "MANUAL",
        "source_reference": f"RW4-{tag}", "description": f"RW4費用 {tag}",
        "amount": amount, "tax_amount": 0})
    assert status == 201, (status, body)
    item_id = body["id"]
    status, body = finance.call(
        "POST", f"{G103}/expenses/{item_id}/liabilities",
        {"liabilities": [{"cost_bearer_type": "OWNER",
                          "amount": amount, "tax_amount": 0}]})
    assert status == 201, (status, body)
    liability_id = body["liability_ids"][0]
    if confirm:
        status, body = finance.call(
            "POST", f"{G103}/expenses/{item_id}/confirm", {})
        assert status == 200, (status, body)
    return item_id, liability_id


def quantities(liability_id):
    status, body = finance.call("GET", f"{G103}/expenses")
    for item in body["items"]:
        for liab in item["liabilities"]:
            if liab["id"] == liability_id:
                return liab["quantities"]
    raise AssertionError(f"liability {liability_id} not found")


def make_instruction(_tag, code, payer_source, account_id, lines, key):
    return finance.call("POST", f"{G103}/payment-instructions", {
        "instruction_code": code, "payee_party_id": PAYEE,
        "payer_fund_source": payer_source, "fund_account_id": account_id,
        "scheduled_date": "2026-11-25", "idempotency_key": key,
        "lines": lines})


def approve_instruction(ins_id):
    finance.call("POST", f"{G103}/payment-instructions/{ins_id}/submit", {})
    status, body = exec1.call(
        "POST", f"{G103}/payment-instructions/{ins_id}/approve", {})
    assert status == 200, (status, body)
    return body


def execute_line(ins_id, line_id, amount, account_id,
                 date="2026-11-25", ref=None):
    return finance.call(
        "POST",
        f"{G103}/payment-instructions/{ins_id}/lines/{line_id}/execute",
        {"amount": amount, "paid_date": date,
         "bank_evidence_ref": ref or bank_out_ref(account_id, amount, date)})


def settle_with_expense(contract_id, month, liability_id, classification,
                        amount):
    status, body = finance.call("POST", f"{G103}/settlements/generate", {
        "management_contract_id": contract_id, "period_month": month,
        "expense_choices": {str(liability_id): {
            "classification": classification, "amount": amount}}})
    assert status == 201, (status, body)
    stl = body["id"]
    finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
    s, b = finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})
    assert s == 200, (s, b)
    return stl


def fresh_contract(tag):
    contract = clone_contract(f"RW4{tag}")
    plan = make_plan(f"RW4{tag}", 1, "0.050000")
    set_terms(contract, plan, plan_snapshot(plan, f"RW4{tag}"))
    return contract


def pay_and_execute(contract, tag, liab, amount, account=None):
    account = account or company_acct
    s, b = make_instruction(
        tag, f"RW4-{tag}-INS", "COMPANY_FUNDS", account,
        [{"liability_id": liab, "amount": amount,
          "fund_source_kind": "FRESH_FUNDS"}], f"rw4-{tag.lower()}-ins")
    assert s == 201, (s, b)
    ins = b["id"]
    body = approve_instruction(ins)
    line = body["lines"][0]
    s, b = execute_line(ins, line["id"], amount, account)
    assert s == 201, (s, b)
    return b["payment_id"]


# =====================================================================
# M-24: formal confirmation qualification is unified; DRAFT expenses
# satisfy no consumer; confirmed liability splits cannot be rebuilt.
# =====================================================================
contract_a = fresh_contract("A")
seed_ledger(company_acct, contract_a, "COMPANY_FUNDS", 300000, "A")
item_a, liab_a = make_expense(contract_a, "A", 20000, confirm=False)
status, body = finance.call("GET", f"{G103}/expenses/{item_a}")
check("RW4-M24a created expense is DRAFT semantics (CONFIRMED + "
      "confirmed_at NULL)",
      status == 200 and body["status"] == "CONFIRMED"
      and body["confirmed_at"] is None, str(body)[:200])
s, b = make_instruction("A", "RW4-A-DRAFT", "COMPANY_FUNDS", company_acct,
                        [{"liability_id": liab_a, "amount": 5000,
                          "fund_source_kind": "FRESH_FUNDS"}], "rw4-a-draft")
check("RW4-M24b DRAFT expense cannot fund a payment instruction",
      s == 422, str(s) + str(b)[:200])
status, body = finance.call("POST", f"{G103}/expenses/{item_a}/confirm", {})
check("RW4-M24c formal confirmation succeeds with matching splits",
      status == 200 and body["confirmed_at"] is not None,
      str(status) + str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/expenses/{item_a}/liabilities",
    {"liabilities": [{"cost_bearer_type": "OWNER", "amount": 20000,
                      "tax_amount": 0}]})
check("RW4-M24d formally confirmed liability split cannot be deleted "
      "and rebuilt directly",
      status == 422 and any("M-24" in x for x in blockers_of(body)),
      str(status) + str(body)[:240])

# =====================================================================
# M-07: Q / Wt / T source ownership binding + cumulative consumption
# of one source by several lines of the same instruction.
# =====================================================================
pay_and_execute(contract_a, "A1", liab_a, 8000)
settle_with_expense(contract_a, "2026-11-01", liab_a,
                    "EXPENSE_RESERVATION", 5000)
reservation_a = int(sql(
    "SELECT id FROM expense_reservations "
    f"WHERE liability_id={liab_a} ORDER BY id DESC LIMIT 1"))
item_b, liab_b = make_expense(contract_a, "B", 10000)
s, b = make_instruction(
    "A", "RW4-A-QX", "OWNER_DEPOSIT", owner_acct,
    [{"liability_id": liab_b, "amount": 3000,
      "fund_source_kind": "RESERVATION_Q", "reservation_id": reservation_a}],
    "rw4-a-qx")
check("RW4-M07a another liability's reservation Q cannot be consumed",
      s == 422, str(s) + str(b)[:200])
s, b = make_instruction(
    "A", "RW4-A-QCUM", "OWNER_DEPOSIT", owner_acct,
    [{"liability_id": liab_a, "amount": 3000,
      "fund_source_kind": "RESERVATION_Q", "reservation_id": reservation_a},
     {"liability_id": liab_a, "amount": 3000,
      "fund_source_kind": "RESERVATION_Q", "reservation_id": reservation_a}],
    "rw4-a-qcum")
check("RW4-M07b two lines of one instruction consume one Q source "
      "cumulatively (3000+3000 > 5000 refused)",
      s == 422, str(s) + str(b)[:200])
s, b = make_instruction(
    "A", "RW4-A-QOK", "OWNER_DEPOSIT", owner_acct,
    [{"liability_id": liab_a, "amount": 5000,
      "fund_source_kind": "RESERVATION_Q", "reservation_id": reservation_a}],
    "rw4-a-qok")
check("RW4-M07c the owning liability may consume its own Q in full",
      s == 201, str(s) + str(b)[:200])
# Wt source: a tenant-payment pending fact belonging to liab_a.
sql(f"""INSERT INTO liability_fulfillments
        (tenant_id, liability_id, fulfillment_type, amount,
         matched_amount, pending_amount, payment_id, source_kind,
         source_id, reversal_of_id, accounting_month, idempotency_key,
         created_by, updated_by)
        VALUES (1, {liab_a}, 'TENANT_PAYMENT_ALLOCATED', 3000, 0, 3000,
                NULL, 'ALLOCATION', 1, NULL, '2026-11-01',
                'rw4-wt-a', 4, 4)""")
wt_a = int(sql("SELECT id FROM liability_fulfillments "
               "WHERE idempotency_key='rw4-wt-a'"))
s, b = make_instruction(
    "A", "RW4-A-WTX", "OWNER_DEPOSIT", owner_acct,
    [{"liability_id": liab_b, "amount": 1000,
      "fund_source_kind": "WT_PENDING", "source_allocation_id": wt_a}],
    "rw4-a-wtx")
check("RW4-M07d another liability's Wt pending fact cannot be consumed",
      s == 422, str(s) + str(b)[:200])
s, b = make_instruction(
    "A", "RW4-A-WTOK", "OWNER_DEPOSIT", owner_acct,
    [{"liability_id": liab_a, "amount": 1000,
      "fund_source_kind": "WT_PENDING", "source_allocation_id": wt_a}],
    "rw4-a-wtok")
check("RW4-M07e the owning liability may consume its own Wt fact",
      s == 201, str(s) + str(b)[:200])

# =====================================================================
# M-40: normal execution binds a real bank fact; duplicate evidence
# is idempotent on the same line and rejected on any other fact.
# =====================================================================
contract_c = fresh_contract("C")
seed_ledger(company_acct, contract_c, "COMPANY_FUNDS", 300000, "C")
item_c, liab_c = make_expense(contract_c, "C", 12000)
s, b = make_instruction(
    "C", "RW4-C-INS", "COMPANY_FUNDS", company_acct,
    [{"liability_id": liab_c, "amount": 12000,
      "fund_source_kind": "FRESH_FUNDS"}], "rw4-c-ins")
ins_c = b["id"]
body = approve_instruction(ins_c)
line_c = body["lines"][0]["id"]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins_c}/lines/{line_c}/execute",
    {"amount": 12000, "paid_date": "2026-11-25"})
check("RW4-M40a execution without bank_evidence_ref is refused",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins_c}/lines/{line_c}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": "BANK:FAKE"})
check("RW4-M40b execution with a free-text evidence ref is refused",
      status == 422, str(status) + str(body)[:200])
wrong_ref = bank_out_ref(company_acct, 5000)
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins_c}/lines/{line_c}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": wrong_ref})
check("RW4-M40c execution with a mismatched-amount bank fact is refused",
      status == 422, str(status) + str(body)[:200])
good_ref = bank_out_ref(company_acct, 12000)
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins_c}/lines/{line_c}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": good_ref})
check("RW4-M40d execution with the real matching bank fact succeeds",
      status == 201 and body.get("payment_id"), str(status) + str(body)[:200])
pay_c = body["payment_id"]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins_c}/lines/{line_c}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": good_ref})
check("RW4-M40e repeating the same bank fact returns the SAME payment "
      "(idempotent, no second cash fact)",
      status == 201 and body.get("idempotent") is True
      and body.get("payment_id") == pay_c
      and sql("SELECT COUNT(*) FROM expense_payments "
              f"WHERE liability_id={liab_c}") == "1",
      str(status) + str(body)[:240])
item_d, liab_d = make_expense(contract_c, "D", 12000)
s, b = make_instruction(
    "C", "RW4-D-INS", "COMPANY_FUNDS", company_acct,
    [{"liability_id": liab_d, "amount": 12000,
      "fund_source_kind": "FRESH_FUNDS"}], "rw4-d-ins")
ins_d = b["id"]
body = approve_instruction(ins_d)
line_d = body["lines"][0]["id"]
status, body = finance.call(
    "POST", f"{G103}/payment-instructions/{ins_d}/lines/{line_d}/execute",
    {"amount": 12000, "paid_date": "2026-11-25",
     "bank_evidence_ref": good_ref})
check("RW4-M40f the same bank fact cannot fund a second liability's "
      "execution", status == 422, str(status) + str(body)[:200])
# Direct payment evidence identity is single-use.
status, body = finance.call("POST", f"{G103}/expenses/direct-payments", {
    "liability_id": liab_d, "amount": 1000, "paid_date": "2026-11-20",
    "payee_party_id": PAYEE, "evidence_ref": "RW4-DIRECT-1",
    "idempotency_key": "rw4-direct-1"})
check("RW4-M40g direct payment registers with its evidence identity",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/expenses/direct-payments", {
    "liability_id": liab_d, "amount": 1000, "paid_date": "2026-11-20",
    "payee_party_id": PAYEE, "evidence_ref": "RW4-DIRECT-1",
    "idempotency_key": "rw4-direct-2"})
check("RW4-M40h the same direct-payment evidence cannot fund twice",
      status == 409, str(status) + str(body)[:200])
# Expense refunds bind a real bank IN fact, single-use.
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_c, "refund_kind": "PAYMENT_WITHDRAWAL",
    "amount": 2000, "idempotency_key": "rw4-refund-nobank"})
check("RW4-M40i a cash refund without bank evidence is refused",
      status == 422, str(status) + str(body)[:200])
refund_txn = bank_txn(company_acct, "IN", 2000)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_c, "refund_kind": "PAYMENT_WITHDRAWAL",
    "amount": 2000, "idempotency_key": "rw4-refund-1",
    "bank_txn_id": refund_txn})
check("RW4-M40j a refund with the real bank IN fact succeeds",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_c, "refund_kind": "PAYMENT_WITHDRAWAL",
    "amount": 2000, "idempotency_key": "rw4-refund-2",
    "bank_txn_id": refund_txn})
check("RW4-M40k the same bank IN fact cannot fund a second refund",
      status == 409, str(status) + str(body)[:200])

# =====================================================================
# M-25: split anomaly -> NOT_CONSUMABLE; ADVANCE_RECOVERY driven by
# the FINALIZED fact set only; abnormal split legal vs excess.
# =====================================================================
item_f, liab_f = make_expense(contract_c, "F", 10000)
sql(f"""INSERT INTO liability_fulfillments
        (tenant_id, liability_id, fulfillment_type, amount,
         matched_amount, pending_amount, payment_id, source_kind,
         source_id, reversal_of_id, accounting_month, idempotency_key,
         created_by, updated_by)
        VALUES (1, {liab_f}, 'TENANT_PAYMENT_ALLOCATED', 3000,
                NULL, NULL, NULL, 'ALLOCATION', 1, NULL, '2026-11-01',
                'rw4-split-f', 4, 4)""")
q = quantities(liab_f)
check("RW4-M25a a missing split surfaces Split_anomaly + "
      "NOT_CONSUMABLE and zeroes the consumable N_new",
      q["Split_anomaly"] is True and q["NOT_CONSUMABLE"] is True
      and q["N_new"] == 0, str(q))
s, b = make_instruction(
    "C", "RW4-F-INS", "COMPANY_FUNDS", company_acct,
    [{"liability_id": liab_f, "amount": 1000,
      "fund_source_kind": "FRESH_FUNDS"}], "rw4-f-ins")
check("RW4-M25b a NOT_CONSUMABLE liability cannot be instructed",
      s == 422, str(s) + str(b)[:200])
status, body = finance.call(
    "POST", f"{G103}/expenses/liabilities/{liab_f}/adjust-ltarget", {})
check("RW4-M26a a NOT_CONSUMABLE liability cannot drive an L_target "
      "adjustment", status == 422, str(status) + str(body)[:200])

item_g, liab_g = make_expense(contract_c, "G", 10000)
draft_stl = clone_row("owner_settlements", int(sql(
    "SELECT id FROM owner_settlements WHERE status='FINALIZED' "
    "ORDER BY id LIMIT 1")), {
        "settlement_code": "'RW4-G-DRAFT'", "status": "'DRAFT'",
        "management_contract_id": str(contract_c),
        "calculation_snapshot": "'{}'"},
    "settlement_code='RW4-G-DRAFT'")
sql(f"""INSERT INTO settlement_lines
        (tenant_id, settlement_id, line_type, amount, source_type,
         source_id, description, tax_amount)
        VALUES (1, {draft_stl}, 'EXPENSE', 4000,
                'liability_fulfillment_candidate', {liab_g}, 'RW4 G', 0)""")
draft_line = int(sql("SELECT MAX(id) FROM settlement_lines "
                     f"WHERE settlement_id={draft_stl}"))
sql(f"""INSERT INTO liability_fulfillments
        (tenant_id, liability_id, fulfillment_type, amount,
         matched_amount, pending_amount, payment_id, source_kind,
         source_id, reversal_of_id, accounting_month, idempotency_key,
         created_by, updated_by)
        VALUES (1, {liab_g}, 'ADVANCE_RECOVERY', 4000, NULL, NULL,
                NULL, 'SETTLEMENT_LINE', {draft_line}, NULL,
                '2026-11-01', 'rw4-advrec-g', 4, 4)""")
q = quantities(liab_g)
check("RW4-M25c ADVANCE_RECOVERY from a non-FINALIZED settlement is "
      "excluded from the recovered amount",
      q["R_recovered_advance"] == 0, str(q))
sql(f"UPDATE owner_settlements SET status='FINALIZED' WHERE id={draft_stl}")
q = quantities(liab_g)
check("RW4-M25d the same fact counts once its settlement is FINALIZED",
      q["R_recovered_advance"] == 4000, str(q))

item_h, liab_h = make_expense(contract_c, "H", 10000)
status, body = finance.call("POST", f"{G103}/payment-executions/abnormal", {
    "liability_id": liab_h, "fund_account_id": company_acct,
    "amount": 15000, "paid_date": "2026-11-26", "payee_party_id": PAYEE,
    "evidence_ref": bank_out_ref(company_acct, 15000, "2026-11-26")})
check("RW4-M25e abnormal actual is split into legal 10000 / excess "
      "5000 and stays out of F",
      status == 201 and body.get("legal_amount") == 10000
      and body.get("excess_amount") == 5000
      and quantities(liab_h)["F_fulfilled"] == 0,
      str(status) + str(body)[:240])
abnormal_ref = sql("SELECT bank_evidence_ref FROM expense_payments "
                   f"WHERE liability_id={liab_h} "
                   "AND payment_group_id='ABNORMAL'")
status, body = finance.call("POST", f"{G103}/payment-executions/abnormal", {
    "liability_id": liab_h, "fund_account_id": company_acct,
    "amount": 15000, "paid_date": "2026-11-26", "payee_party_id": PAYEE,
    "evidence_ref": abnormal_ref})
check("RW4-M25f the same bank fact cannot be registered as an "
      "abnormal actual twice",
      status == 409, str(status) + str(body)[:200])

# =====================================================================
# M-26 lifecycle: obligation occurrence -> growth -> settlement-free
# reduction -> repeated adjustment idempotency.
# =====================================================================
contract_i = fresh_contract("I")
seed_ledger(company_acct, contract_i, "COMPANY_FUNDS", 300000, "I")
item_i, liab_i = make_expense(contract_i, "I", 12000)
pay_i = pay_and_execute(contract_i, "I1", liab_i, 12000)
settle_with_expense(contract_i, "2026-11-01", liab_i,
                    "ADVANCE_RECOVERY", 12000)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_i, "refund_kind": "COST_REDUCTION", "amount": 3000,
    "idempotency_key": "rw4-i-refund1",
    "bank_txn_id": bank_txn(company_acct, "IN", 3000)})
q = quantities(liab_i)
check("RW4-M26b lifecycle 1: cost reduction generates the 3000 "
      "advance obligation (R=12000 > P=9000)",
      status == 201 and q["L_advance_open"] == 3000,
      str(status) + str(q))
status, body = finance.call(
    "POST", f"{G103}/expenses/liabilities/{liab_i}/adjust-ltarget", {})
q = quantities(liab_i)
check("RW4-M26c repeated L_target adjustment is idempotent (still "
      "one obligation, no reductions)",
      status == 200 and q["L_advance_open"] == 3000
      and sql("SELECT COUNT(*) FROM advance_refund_obligations "
              f"WHERE liability_id={liab_i}") == "1"
      and sql("SELECT COUNT(*) FROM advance_obligation_reductions r "
              "JOIN advance_refund_obligations o "
              "ON o.id=r.obligation_id "
              f"WHERE o.liability_id={liab_i}") == "0",
      str(status) + str(q))
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_i, "refund_kind": "COST_REDUCTION", "amount": 3000,
    "idempotency_key": "rw4-i-refund2",
    "bank_txn_id": bank_txn(company_acct, "IN", 3000)})
q = quantities(liab_i)
check("RW4-M26d lifecycle 2: a further correction grows the open "
      "obligation to 6000 via a second obligation fact",
      status == 201 and q["L_advance_open"] == 6000
      and sql("SELECT COUNT(*) FROM advance_refund_obligations "
              f"WHERE liability_id={liab_i}") == "2",
      str(status) + str(q))
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_i, "refund_kind": "PAYMENT_WITHDRAWAL",
    "amount": 6000, "idempotency_key": "rw4-i-refund3",
    "bank_txn_id": bank_txn(company_acct, "IN", 6000)})
q = quantities(liab_i)
check("RW4-M26e lifecycle 3: withdrawal refund fixes T=6000 and the "
      "target stays 6000 (no spurious reduction)",
      status == 201 and q["T_balance"] == 6000
      and q["L_advance_open"] == 6000, str(status) + str(q))
pay_i2 = pay_and_execute(contract_i, "I2", liab_i, 6000)
status, body = finance.call(
    "POST", f"{G103}/expenses/liabilities/{liab_i}/adjust-ltarget", {})
q = quantities(liab_i)
red_total = sql(
    "SELECT COALESCE(SUM(r.amount),0) FROM advance_obligation_reductions r "
    "JOIN advance_refund_obligations o ON o.id=r.obligation_id "
    f"WHERE o.liability_id={liab_i}")
check("RW4-M26f lifecycle 4: new principal drives a formal reduction "
      "of 6000 recorded as independent reduction facts (obligations "
      "themselves are not mutated)",
      status == 200 and q["L_advance_open"] == 0
      and red_total == "6000", str(status) + str(q))
status, body = finance.call(
    "POST", f"{G103}/expenses/liabilities/{liab_i}/adjust-ltarget", {})
red_total2 = sql(
    "SELECT COALESCE(SUM(r.amount),0) FROM advance_obligation_reductions r "
    "JOIN advance_refund_obligations o ON o.id=r.obligation_id "
    f"WHERE o.liability_id={liab_i}")
check("RW4-M26g repeating the adjustment writes no second reduction",
      status == 200 and red_total2 == "6000",
      str(status) + str(red_total2))

# =====================================================================
# M-37: settlement source ownership, cumulative same-source use,
# classification enum, obligation offset fact branch, approval
# binding over the full frozen input set.
# =====================================================================
contract_e = fresh_contract("E")
seed_ledger(company_acct, contract_e, "COMPANY_FUNDS", 300000, "E")
item_e, liab_e = make_expense(contract_e, "E", 12000)
pay_e = pay_and_execute(contract_e, "E1", liab_e, 12000)
settle_with_expense(contract_e, "2026-11-01", liab_e,
                    "ADVANCE_RECOVERY", 12000)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_e, "refund_kind": "COST_REDUCTION", "amount": 3000,
    "idempotency_key": "rw4-e-refund1",
    "bank_txn_id": bank_txn(company_acct, "IN", 3000)})
obl_e = int(sql("SELECT id FROM advance_refund_obligations "
                f"WHERE liability_id={liab_e} ORDER BY id LIMIT 1"))
contract_j = fresh_contract("J")
seed_ledger(company_acct, contract_j, "COMPANY_FUNDS", 100000, "J")
item_j, liab_j = make_expense(contract_j, "J", 8000)
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_j, "period_month": "2026-11-01",
    "adjustments": [{"source_kind": "ADVANCE_REFUND_OBLIGATION",
                     "source_id": obl_e, "amount": 1000}]})
check("RW4-M37a an adjustment source belonging to another contract "
      "is refused at draft time",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_e, "period_month": "2026-12-01",
    "adjustments": [{"source_kind": "ADVANCE_REFUND_OBLIGATION",
                     "source_id": obl_e, "amount": 2000},
                    {"source_kind": "ADVANCE_REFUND_OBLIGATION",
                     "source_id": obl_e, "amount": 2000}]})
check("RW4-M37b the same source referenced twice is checked "
      "cumulatively (2000+2000 > 3000 open refused)",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_j, "period_month": "2026-11-01",
    "expense_choices": {str(liab_j): {"classification": "BOGUS_KIND",
                                      "amount": 1000}}})
check("RW4-M37c an expense classification outside the legal enum is "
      "refused", status == 422, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_e, "period_month": "2026-12-01",
    "adjustments": [{"source_kind": "ADVANCE_REFUND_OBLIGATION",
                     "source_id": obl_e, "amount": 3000}]})
check("RW4-M37d a single in-limit obligation adjustment drafts",
      status == 201, str(status) + str(body)[:200])
stl_e2 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl_e2}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl_e2}/approve", {})
status, body = finance.call("POST", f"{G103}/settlements/{stl_e2}/finalize",
                            {})
offset_line = sql(
    "SELECT l.id FROM settlement_lines l "
    f"WHERE l.settlement_id={stl_e2} AND l.line_type='ADJUSTMENT'")
check("RW4-M37e finalize writes the obligation offset fact branch "
      "and the obligation is settled by the FINALIZED line",
      status == 200
      and sql("SELECT COUNT(*) FROM liability_fulfillments "
              "WHERE fulfillment_type='OBLIGATION_SETTLEMENT_OFFSET' "
              f"AND source_id={offset_line}") == "1"
      and quantities(liab_e)["L_advance_open"] == 0,
      str(status) + str(body)[:240])
# Approval binds the full frozen input set: changing an input fact
# after approval invalidates it at finalize.
contract_k = fresh_contract("K")
charge_k = clone_charge(contract_k, 9000, "2027-11-01", "RW4K")
pay_k, _ = make_payment(owner_acct, profile_id, "TXN-RW4-K1",
                        "2027/11/16", 9000, TENANT_NAME)
attribute(pay_k, contract_k)
alloc_k = allocate(pay_k, charge_k, 9000)
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_k, "period_month": "2027-11-01"})
stl_k = body["id"]
finance.call("POST", f"{G103}/settlements/{stl_k}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl_k}/approve", {})
charge_k2 = clone_charge(contract_k, 4000, "2027-11-01", "RW4K2")
pay_k2, _ = make_payment(owner_acct, profile_id, "TXN-RW4-K2",
                         "2027/11/17", 4000, TENANT_NAME)
attribute(pay_k2, contract_k)
allocate(pay_k2, charge_k2, 4000)
status, body = finance.call("POST", f"{G103}/settlements/{stl_k}/finalize",
                            {})
check("RW4-M37f a post-approval change of the frozen input set "
      "invalidates the approval at finalize (back to DRAFT)",
      status == 422
      and sql(f"SELECT status FROM owner_settlements WHERE id={stl_k}")
      == "DRAFT", str(status) + str(body)[:240])

# Advance obligation cash repayment binds a real bank fact (M-40).
contract_m = fresh_contract("M")
seed_ledger(company_acct, contract_m, "COMPANY_FUNDS", 300000, "M")
item_m, liab_m = make_expense(contract_m, "M", 12000)
pay_m = pay_and_execute(contract_m, "M1", liab_m, 12000)
settle_with_expense(contract_m, "2026-11-01", liab_m,
                    "ADVANCE_RECOVERY", 12000)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_m, "refund_kind": "COST_REDUCTION", "amount": 3000,
    "idempotency_key": "rw4-m-refund1",
    "bank_txn_id": bank_txn(company_acct, "IN", 3000)})
obl_m = int(sql("SELECT id FROM advance_refund_obligations "
                f"WHERE liability_id={liab_m} ORDER BY id LIMIT 1"))
status, body = exec1.call(
    "POST", f"{G103}/advance-obligations/{obl_m}/repay",
    {"amount": 3000, "fund_account_id": owner_acct, "initiated_by": 3})
check("RW4-M40l advance repayment without bank evidence is refused",
      status == 422, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/advance-obligations/{obl_m}/repay",
    {"amount": 3000, "fund_account_id": owner_acct, "initiated_by": 3,
     "bank_evidence_ref": bank_out_ref(owner_acct, 3000)})
check("RW4-M40m advance repayment with the real bank fact settles "
      "the obligation",
      status == 201 and quantities(liab_m)["L_advance_open"] == 0,
      str(status) + str(body)[:240])

# =====================================================================
# M-19 / M-20: reconciliation approval fact, bridge qualification,
# independent blockers, approval invalidation.
# =====================================================================
recon_acct = make_account("RW4-RECON")
pay_r, _ = make_payment(recon_acct, profile_id, "TXN-RW4-REC1",
                        "2027/06/15", 7000, TENANT_NAME)
sql("""INSERT INTO stored_files (tenant_id, storage_key, original_name,
       mime_type, size_bytes, sha256, uploaded_by, status,
       created_by, updated_by)
       VALUES (1, 'rw4-evidence-1', 'stmt.pdf', 'application/pdf',
               100, REPEAT('c', 64), 4, 'ACTIVE', 4, 4)""")
evidence_file = int(sql("SELECT MAX(id) FROM stored_files"))
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": recon_acct, "period_month": "2027-06-01",
    "statement_balance": 6000, "statement_evidence_file_id": evidence_file})
recon1 = body["id"]
entry_r = int(sql("SELECT id FROM fund_ledger_entries "
                  f"WHERE fund_account_id={recon_acct} "
                  "ORDER BY id LIMIT 1"))
bridge1 = [{"direction": "LEDGER_ONLY", "amount": 1000,
            "fact_ref_type": "LEDGER_ENTRY", "fact_ref_id": entry_r,
            "evidence_ref": f"stored_file:{evidence_file}",
            "expected_resolution": "翌月に銀行明細へ到達予定"}]
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{recon1}/confirm",
    {"bridge_items": bridge1})
check("RW4-M19a bridge confirmation without an executive approval "
      "fact is blocked",
      status == 422 and any("executive" in x for x in blockers_of(body)),
      str(status) + str(body)[:240])
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{recon1}/confirm",
    {"bridge_items": bridge1, "executive_confirmed_by": 4})
check("RW4-M19b requester-supplied executive_confirmed_by is "
      "rejected (no deputized approval)",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{recon1}/approve",
    {"bridge_items": bridge1})
check("RW4-M19c the finance confirmer cannot create the executive "
      "approval fact", status == 403, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/reconciliations/{recon1}/approve",
    {"bridge_items": [dict(bridge1[0], amount=8000)]})
check("RW4-M20a a bridge amount above the real fact amount is "
      "refused at approval",
      status == 422, str(status) + str(body)[:200])
other_entry = int(sql("SELECT id FROM fund_ledger_entries "
                      f"WHERE fund_account_id={owner_acct} "
                      "ORDER BY id LIMIT 1"))
status, body = exec1.call(
    "POST", f"{G103}/reconciliations/{recon1}/approve",
    {"bridge_items": [dict(bridge1[0], fact_ref_id=other_entry)]})
check("RW4-M20b a bridge fact belonging to another account is refused",
      status == 422, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/reconciliations/{recon1}/approve",
    {"bridge_items": bridge1})
check("RW4-M19d a real executive approve call records the bound "
      "approval fact",
      status == 200 and body.get("approved_by") == 4,
      str(status) + str(body)[:240])
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{recon1}/confirm",
    {"bridge_items": [dict(bridge1[0], amount=500)]})
check("RW4-M19e confirming with bridge items different from the "
      "approved set is blocked (approval binding)",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{recon1}/confirm",
    {"bridge_items": bridge1})
check("RW4-M19f confirmation succeeds on the bound approval fact",
      status == 200 and body["status"] == "CONFIRMED"
      and body["difference_amount"] == 0, str(status) + str(body)[:240])
# Second month: the same fact is already consumed by the valid
# reconciliation above (M-20 single consumption), and a post-approval
# ledger change voids a fresh approval (M-19 invalidation).
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id)
        VALUES (1, 'RW4LED-REC2', 'RW4LED-REC2', {recon_acct},
                {BASE_CONTRACT}, 'UNALLOCATED', 'RECEIPT', 'IN', 500,
                '2027-07-05', '2027-07-01', 'MANUAL_SEED', 0)""")
entry_r2 = int(sql("SELECT MAX(id) FROM fund_ledger_entries "
                   f"WHERE fund_account_id={recon_acct}"))
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": recon_acct, "period_month": "2027-07-01",
    "statement_balance": 7000, "statement_evidence_file_id": evidence_file})
recon2 = body["id"]
bridge2 = [{"direction": "LEDGER_ONLY", "amount": 500,
            "fact_ref_type": "LEDGER_ENTRY", "fact_ref_id": entry_r2,
            "evidence_ref": f"stored_file:{evidence_file}",
            "expected_resolution": "翌月に銀行明細へ到達予定"}]
status, body = exec1.call(
    "POST", f"{G103}/reconciliations/{recon2}/approve",
    {"bridge_items": bridge1})
check("RW4-M20c a fact already consumed by a valid reconciliation "
      "cannot be bridged again",
      status == 422, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/reconciliations/{recon2}/approve",
    {"bridge_items": bridge2})
check("RW4-M19g second approval fact is recorded for the new month",
      status == 200, str(status) + str(body)[:200])
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id)
        VALUES (1, 'RW4LED-REC3', 'RW4LED-REC3', {recon_acct},
                {BASE_CONTRACT}, 'UNALLOCATED', 'RECEIPT', 'IN', 100,
                '2027-07-06', '2027-07-01', 'MANUAL_SEED', 0)""")
status, body = finance.call(
    "POST", f"{G103}/reconciliations/{recon2}/confirm",
    {"bridge_items": bridge2})
check("RW4-M19h a substantive ledger change after approval voids "
      "the approval (confirmation blocked)",
      status == 422, str(status) + str(body)[:200])

finish()
