"""Live regression cases for G1-03 RW-12 (the capped closing round).

RW-12 closes exactly the two residuals left open by the RW-11
review (cumulative CLOSED 19 -> target 21):

* M-02-R2 -- the manual-fact anti-duplicate identity degraded to
  the wrapper instruction itself when BOTH source parameters were
  omitted (``source_id = conf.get("source_instruction_id", row_id)``
  and the bank reference was optional), so the same external fact
  could be booked again under a fresh instruction. RW-12: direct
  booking requires an EXPLICITLY DECLARED source identity -- the
  origin instruction (source_instruction_id) or the account-scoped
  bank reference (expected_bank_ref); with neither declared the
  fact is routed to manual review and never booked. OPTION_C is
  unchanged; no dedupe by amount/date/file id is introduced.
* M-10-R1 -- the cutover source-fact set was gated on the optional
  request field period_month (``verify_sources``), so a fee or
  expense activation omitting it silently treated contracts
  holding real source facts as outside the applicable set and
  reported a false empty-set bootstrap. RW-12: the source set is
  always computed independently; fee/expense first-month
  pre-activation now records the unverified contracts as a
  PERSISTED pending-verification set (never a bootstrap), the
  remittance stage merges that set into its own verification set,
  and the first finalization of a pending contract discharges
  the record in the same transaction, under the finalization
  path's existing EX-20 re-verification (recompute against the
  approved snapshot on the CURRENT source facts), with the
  discharge itself audited. Disclosure (3) closes with this
  item.

Run on the g103test stack.
"""
import os
import sys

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


# =====================================================================
# M-02-R2: omission of BOTH source parameters must not book.
# =====================================================================
company_id = make_account("RW12-COMP", account_type="COMPANY_FUNDS")
target_id = make_account("RW12-COMP2", account_type="COMPANY_FUNDS")
file_id = int(sql("SELECT MIN(id) FROM stored_files WHERE status='ACTIVE'"))


def transfer(key):
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": company_id, "to_account_id": target_id,
        "amount": 100, "management_contract_id": BASE_CONTRACT,
        "fund_category": "COMPANY_FUNDS",
        "reason": key, "idempotency_key": key})
    assert status == 201, (status, body)
    return body["id"]


def confirm(client, instruction, fact_ref, **extra):
    fact = {"confirmer_user_id": 4, "account_id": company_id,
            "direction": "OUT", "amount": 100,
            "funds_date": "2032-03-14", "evidence_file_id": file_id,
            "fact_ref": fact_ref}
    fact.update(extra)
    return client.call("POST", f"{G103}/transfers/{instruction}/legs", {
        "leg": "OUT", "funds_date": "2032-03-14",
        "evidence_file_id": file_id, "fact_confirmation": fact})


sql(f"""INSERT INTO fund_ledger_entries
    (tenant_id, entry_code, transaction_group_id, fund_account_id,
     management_contract_id, fund_category, entry_type, direction,
     amount, posting_date, accounting_month, source_type, source_id,
     created_by, updated_by)
    VALUES (1, 'RW12-SEED', 'RW12', {company_id}, {BASE_CONTRACT},
    'COMPANY_FUNDS', 'RECEIPT', 'IN', 10000, '2032-03-01',
    '2032-03-01', 'MANUAL_SEED', 1, 4, 4)""")


def booked(instruction):
    return sql("SELECT out_entry_id FROM fund_transfer_instructions "
               f"WHERE id={instruction}") != "NULL"


# A first fact anchored on its bank reference books normally.
inst_a = transfer("RW12-A")
status, body = confirm(exec1, inst_a, "RW12-FACT",
                       expected_bank_ref="RW12-BANK-FACT")
check("RW12-M02 fact with bank-reference anchor books",
      status == 201 and booked(inst_a), str(body))

# THE RW-11 VERDICT COUNTEREXAMPLE: a wrapper for the SAME external
# fact (same account, direction, amount, funds date and fact_ref)
# that OMITS both source parameters. RW-11 degraded its identity
# to the wrapper itself and booked a duplicate; RW-12 must refuse
# and route it to manual review, booking nothing.
inst_b = transfer("RW12-B")
status, body = confirm(exec1, inst_b, "RW12-FACT")
check("RW12-M02 omission of both source parameters is refused",
      status == 422 and not booked(inst_b), str(body))
check("RW12-M02 omission refusal routes to manual review of the "
      "source identity",
      any("出所身份" in text for text in blockers_of(body)), str(body))

# A first-ever fact with no declaration is likewise not booked:
# the rule is about the missing identity, not about duplicates.
inst_c = transfer("RW12-C")
status, body = confirm(exec1, inst_c, "RW12-FACT-C")
check("RW12-M02 undeclared first fact is refused, not booked",
      status == 422 and not booked(inst_c), str(body))

# RW-13 fixture alignment: a self-declaration must go to manual review.
inst_d = transfer("RW12-D")
status, body = confirm(exec1, inst_d, "RW12-FACT-D",
                       source_instruction_id=inst_d)
check("RW12-M02 explicit self-declaration is refused",
      status == 422 and not booked(inst_d)
      and any("出所身份" in text for text in blockers_of(body)), str(body))

# A bank-reference anchor alone (no source_instruction_id) books.
inst_e = transfer("RW12-E")
status, body = confirm(exec1, inst_e, "RW12-FACT-E",
                       expected_bank_ref="RW12-BANK-FACT-2")
check("RW12-M02 bank-reference anchor alone books",
      status == 201 and booked(inst_e), str(body))

# RW-13 fixture alignment: verify an independent source for the distinct fact.
inst_f = transfer("RW12-F")
distinct_source = make_fact_source(
    company_id, "OUT", 100, "2032-03-14", file_id, "RW12-FACT")
status, body = confirm(exec1, inst_f, "RW12-FACT",
                       fact_source_id=distinct_source)
check("RW12-M02 distinct fact with declaration still books",
      status == 201 and booked(inst_f), str(body))

# The pre-existing dedupe branches are untouched: a wrapper that
# declares the ORIGINAL instruction is a duplicate of its fact...
inst_g = transfer("RW12-G")
status, body = confirm(exec1, inst_g, "RW12-FACT-G",
                       source_instruction_id=inst_a)
check("RW12-M02 wrapper declaring the origin instruction is a "
      "duplicate", status == 422 and not booked(inst_g)
      and any("同一の資金事実" in text for text in blockers_of(body)),
      str(body))
# ...and so is a wrapper re-using the original's bank reference.
inst_h = transfer("RW12-H")
status, body = confirm(exec1, inst_h, "RW12-FACT-H",
                       expected_bank_ref="RW12-BANK-FACT")
check("RW12-M02 wrapper re-using the bank reference is a duplicate",
      status == 422 and not booked(inst_h)
      and any("同一の資金事実" in text for text in blockers_of(body)),
      str(body))


# =====================================================================
# M-10-R1: the source-fact set is independent of request fields;
# pre-activation records a persisted pending-verification set.
# =====================================================================
MONTH = "2030-01-01"


def set_domain_state(domain, state):
    sql(f"UPDATE system_configs SET value_json='\"{state}\"' "
        f"WHERE config_key='cutover_state:{domain}'")


def activate(domain, **extra):
    payload = {"state": "ACTIVATED", "first_month": MONTH}
    payload.update(extra)
    return exec1.call("POST", f"{G103}/cutover/{domain}/state", payload)


def pending_config(domain):
    raw = sql("SELECT value_json FROM system_configs "
              f"WHERE config_key='cutover_pending:{domain}'")
    if not raw:
        return {}
    import json as _json
    return _json.loads(raw) if isinstance(raw, str) else {}


def seed_expense(contract_id, month, amount=5000):
    sql(f"""INSERT INTO expense_items
        (tenant_id, source_type, management_contract_id, description,
         amount, tax_amount, incurred_month, incurred_date,
         confirmed_at, status, created_by, updated_by)
        VALUES (1, 'RW12_TEST', {contract_id},
        'RW12 expense source fact', {amount}, 0, '{month}',
        '{month}', UTC_TIMESTAMP(), 'CONFIRMED', 4, 4)""")
    item_id = int(sql("SELECT MAX(id) FROM expense_items"))
    sql(f"""INSERT INTO expense_liabilities
        (tenant_id, expense_item_id, cost_bearer_type, amount,
         tax_amount, created_by, updated_by)
        VALUES (1, {item_id}, 'OWNER', {amount}, 0, 4, 4)""")
    return item_id


def seed_fee_accrual(contract_id, month):
    plan_id = make_plan(f"RW12F{contract_id}", 1, "0.050000")
    sql(f"""INSERT INTO management_fee_accruals
        (tenant_id, management_contract_id, period_month, posted_month,
         fee_item, accrual_kind, original_accrual_id, basis_type,
         basis_amount, basis_detail, contract_terms_version,
         fee_plan_id, fee_plan_version, rate_snapshot,
         tax_rate_snapshot, tax_inclusive_snapshot,
         included_charge_types_snapshot, rounding_snapshot,
         minimum_fee_snapshot, accrued_amount, tax_amount,
         idempotency_key, approved_by, status, notes,
         migration_batch_id, created_by, updated_by)
        VALUES (1, {contract_id}, '{month}', '{month}',
        'MANAGEMENT_FEE', 'ORIGINAL', NULL, 'CONTRACT_RENT', 10000,
        '{{}}', 1, {plan_id}, 1, 0.050000, 0.100000, 0,
        '["RENT"]', 'FLOOR', 0, 500, 50,
        'RW12-FEE-{contract_id}', NULL, 'ACCRUED', NULL, NULL, 4, 4)""")
    return plan_id


# --- B1: fee activation WITHOUT period_month. The contract holds a
# non-rent source fact (an ORIGINAL management-fee accrual) and no
# settlement snapshot. RW-11 treated it as outside the applicable
# set; RW-12 records it as pending verification and the activation
# is NOT a true empty-set bootstrap.
fee_contract = clone_contract("RW12-FEE-PEND")
seed_fee_accrual(fee_contract, MONTH)
set_domain_state("management_fee", "READY")
status, body = activate("management_fee")
check("RW12-M10 fee pre-activation without period_month succeeds",
      status == 200, str(body))
check("RW12-M10 fee-accrual source contract is recorded pending",
      fee_contract in (body.get("pending_verification_contract_ids")
                       or []), str(body))
check("RW12-M10 pre-activation with pending set is not a bootstrap",
      body.get("verified_scope_bootstrap") is False, str(body))
check("RW12-M10 pending set is persisted per domain and month",
      fee_contract in (pending_config("management_fee").get(MONTH)
                       or []), str(pending_config("management_fee")))

# --- B2: the SAME activation WITH period_month must behave
# identically -- the source set no longer depends on the field.
fee_contract2 = clone_contract("RW12-FEE-PEND2")
seed_fee_accrual(fee_contract2, MONTH)
set_domain_state("management_fee", "READY")
status, body = activate("management_fee", period_month=MONTH)
check("RW12-M10 fee activation with period_month records the same "
      "pending outcome",
      status == 200
      and fee_contract2 in (body.get(
          "pending_verification_contract_ids") or [])
      and body.get("verified_scope_bootstrap") is False, str(body))

# --- B3: a truly empty month still bootstraps, with no pending set.
set_domain_state("expenses", "READY")
status, body = activate("expenses", first_month="2031-05-01")
check("RW12-M10 truly empty month remains a lawful bootstrap",
      status == 200 and body.get("verified_scope_bootstrap") is True
      and (body.get("pending_verification_contract_ids") or []) == [],
      str(body))

# --- B4: an expense-sourced contract (non-rent source fact) is
# recorded pending by the expenses pre-activation, and the
# remittance stage must NOT silently skip it: with no settlement
# snapshot the remittance activation fails and names the contract.
exp_contract = clone_contract("RW12-EXP-PEND")
seed_expense(exp_contract, MONTH)
set_domain_state("expenses", "READY")
status, body = activate("expenses")
check("RW12-M10 expense pre-activation records the expense-sourced "
      "contract pending",
      status == 200
      and exp_contract in (body.get(
          "pending_verification_contract_ids") or [])
      and body.get("verified_scope_bootstrap") is False, str(body))
set_domain_state("remittance", "READY")
status, body = activate("remittance")
check("RW12-M10 remittance activation cannot skip the pending "
      "contract and names it",
      status == 422 and f"契约 {exp_contract}:" in str(body), str(body))

# --- B5: the pending set is discharged at the settlement stage.
# Build the pending contract's settlement for the month and
# finalize it. Finalization re-verifies the settlement against
# the CURRENT source facts (EX-20: recompute vs approved
# snapshot -- line shape, payable, inputs, hash), so a pending
# contract can only finalize on a computation that actually
# consumed its source facts; the persisted record is then
# cleared in the same transaction and the discharge audited.
# The payable assertion below proves the seeded expense (a
# non-rent source fact) entered the formal computation: rent
# 10000 collected, fee 0 under the fixture plan, expense 5000
# deducted -> payable 5000, with an EXPENSE settlement line.
_existing_dest = sql("SELECT id FROM remittance_destinations "
                     f"WHERE payee_party_id={PAYEE_PARTY} "
                     "AND status='ACTIVE' ORDER BY id LIMIT 1")
if not _existing_dest:
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
set_domain_state("management_fee", "ACTIVATED")
set_domain_state("expenses", "ACTIVATED")
plan_id = make_plan("RW12SETTLE", 1, "0.050000")
set_terms(exp_contract, plan_id, plan_snapshot(plan_id, "RW12SETTLE"))
charge_id = clone_charge(exp_contract, 10000, MONTH, "RW12-EXP-PEND")
pay_account = make_account("RW12-PAY")
pay_profile = make_profile()
pay_id, _ = make_payment(pay_account, pay_profile, "TXN-RW12-EXP",
                         "2030/01/16", 10000, TENANT_NAME)
attribute(pay_id, exp_contract)
allocate(pay_id, charge_id, 10000)
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": exp_contract,
                             "period_month": MONTH})
assert status == 201, (status, body)
settlement_id = body["id"]
finance.call("POST", f"{G103}/settlements/{settlement_id}/submit", {})
s, b = exec1.call("POST", f"{G103}/settlements/{settlement_id}/approve",
                  {})
assert s == 200, (s, b)
status, body = finance.call(
    "POST", f"{G103}/settlements/{settlement_id}/finalize", {})
check("RW12-M10 pending contract finalizes on its source facts",
      status == 200, str(body))
check("RW12-M10 the pending expense entered the formal computation",
      int(sql("SELECT payable_amount FROM owner_settlements "
              f"WHERE id={settlement_id}")) == 5000
      and int(sql("SELECT COUNT(*) FROM settlement_lines "
                  f"WHERE settlement_id={settlement_id} "
                  "AND line_type='EXPENSE' AND amount=5000")) == 1)
check("RW12-M10 finalization discharges the persisted pending "
      "record",
      exp_contract not in (pending_config("expenses").get(MONTH)
                           or []), str(pending_config("expenses")))
check("RW12-M10 pending discharge is audited",
      int(sql("SELECT COUNT(*) FROM audit_events "
              "WHERE action='g103.cutover.pending_verified' "
              f"AND reason LIKE '%contract {exp_contract} %'")) >= 1)

finish()
