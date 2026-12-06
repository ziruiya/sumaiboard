"""Live regressions for verified manual fact sources and remittance cutover."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

FACT_SOURCES = f"{G103}/transfers/fact-sources"
FUNDS_DATE = "2032-03-14"
company_id = make_account("RW13-COMP", account_type="COMPANY_FUNDS")
target_id = make_account("RW13-COMP2", account_type="COMPANY_FUNDS")
file_id = int(sql("SELECT MIN(id) FROM stored_files WHERE status='ACTIVE'"))

sql(f"""INSERT INTO fund_ledger_entries
    (tenant_id, entry_code, transaction_group_id, fund_account_id,
     management_contract_id, fund_category, entry_type, direction,
     amount, posting_date, accounting_month, source_type, source_id,
     created_by, updated_by)
    VALUES (1, 'RW13-SEED', 'RW13', {company_id}, {BASE_CONTRACT},
    'COMPANY_FUNDS', 'RECEIPT', 'IN', 10000, '2032-03-01',
    '2032-03-01', 'MANUAL_SEED', 1, 4, 4)""")


def transfer(suffix):
    key = f"RW13-{suffix}"
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": company_id, "to_account_id": target_id,
        "amount": 100, "management_contract_id": BASE_CONTRACT,
        "fund_category": "COMPANY_FUNDS",
        "reason": key, "idempotency_key": key})
    assert status == 201, (status, body)
    return body["id"]


def register_source(ref, *, account=company_id, amount=100):
    return finance.call("POST", FACT_SOURCES, {
        "account_id": account, "direction": "OUT", "amount": amount,
        "funds_date": FUNDS_DATE, "fact_ref": ref, "evidence_file_id": file_id})


def verify_source(source_id, client=exec1):
    return client.call("POST", f"{FACT_SOURCES}/{source_id}/verify", {})


def make_fact_source(ref, **attributes):
    status, body = register_source(ref, **attributes)
    assert status == 201 and body["status"] == "PENDING", (status, body)
    source_id = body["id"]
    status, body = verify_source(source_id)
    assert status == 200 and body["status"] == "VERIFIED", (status, body)
    return source_id


def confirm(instruction, ref, **identity):
    return exec1.call("POST", f"{G103}/transfers/{instruction}/legs", {
        "leg": "OUT", "funds_date": FUNDS_DATE, "evidence_file_id": file_id,
        "fact_confirmation": {
            "confirmer_user_id": 4, "account_id": company_id,
            "direction": "OUT", "amount": 100, "funds_date": FUNDS_DATE,
            "evidence_file_id": file_id, "fact_ref": ref, **identity}})


def booked(instruction):
    return sql("SELECT out_entry_id FROM fund_transfer_instructions "
               f"WHERE id={instruction}") != "NULL"


def source_status(source_id):
    return sql(f"SELECT status FROM manual_fact_sources WHERE id={source_id}")


# Seed the original booking for the RW-12 counterexample.
first = transfer("A")
replay_ref = "RW13-ORIGINAL"
status, body = confirm(first, replay_ref, expected_bank_ref="RW13-BANK-FACT")
assert status == 201 and booked(first), (status, body)
wrapper = transfer("B")
status, body = confirm(wrapper, replay_ref, source_instruction_id=wrapper)
check("RW13-M02 self-declaring wrapper cannot book the same fact",
      status == 422 and not booked(wrapper)
      and any("出所身份" in text for text in blockers_of(body)), str(body))

ref = "RW13-VERIFIED"
status, body = register_source(ref)
assert status == 201 and body["status"] == "PENDING", (status, body)
source_id = body["id"]
instruction = transfer("PENDING")
status, body = confirm(instruction, ref, fact_source_id=source_id)
check("RW13-M02 a pending source cannot book",
      status == 422 and not booked(instruction), str(body))
status, body = verify_source(source_id, client=finance)
check("RW13-M02 the registrar cannot verify their own source",
      status in (422, 409) and source_status(source_id) == "PENDING", str(body))
status, body = verify_source(source_id)
check("RW13-M02 another user can verify the source",
      status == 200 and body.get("status") == "VERIFIED"
      and body.get("verified_by") == 4, str(body))

status, body = confirm(instruction, ref, fact_source_id=source_id)
check("RW13-M02 the verified source books and is consumed by the OUT leg",
      status == 201 and booked(instruction)
      and sql("SELECT status, consumed_instruction_id, consumed_leg "
              f"FROM manual_fact_sources WHERE id={source_id}")
      == f"CONSUMED\t{instruction}\tOUT", str(body))
duplicate = transfer("DUPLICATE")
status, body = confirm(duplicate, ref, fact_source_id=source_id)
check("RW13-M02 a consumed source cannot book a second instruction",
      status == 422 and not booked(duplicate)
      and any("同一の資金事実" in text for text in blockers_of(body)), str(body))

for suffix in ("DISTINCT-1", "DISTINCT-2"):
    ref = f"RW13-{suffix}"
    distinct_source = make_fact_source(ref)
    instruction = transfer(suffix)
    status, body = confirm(instruction, ref, fact_source_id=distinct_source)
    check(f"RW13-M02 {suffix} books with identical leg attributes",
          status == 201 and booked(instruction)
          and source_status(distinct_source) == "CONSUMED", str(body))

for suffix, attributes in (("AMOUNT", {"amount": 101}),
                           ("ACCOUNT", {"account": target_id})):
    ref = f"RW13-MISMATCH-{suffix}"
    mismatched_source = make_fact_source(ref, **attributes)
    instruction = transfer(f"MISMATCH-{suffix}")
    status, body = confirm(instruction, ref, fact_source_id=mismatched_source)
    check(f"RW13-M02 source {suffix.lower()} mismatch is refused",
          status == 422 and not booked(instruction)
          and source_status(mismatched_source) == "VERIFIED", str(body))

instruction = transfer("MISSING")
status, body = confirm(instruction, "RW13-MISSING", fact_source_id=-1)
check("RW13-M02 a nonexistent source is refused",
      status == 422 and not booked(instruction), str(body))

# Attribute mismatch on the evidence file is likewise refused.
other_file = int(sql("SELECT MAX(id) FROM stored_files WHERE status='ACTIVE'"))
assert other_file != file_id
file_source = make_fact_source("RW13-MISMATCH-FILE")
instruction = transfer("MISMATCH-FILE")
status, body = exec1.call("POST", f"{G103}/transfers/{instruction}/legs", {
    "leg": "OUT", "funds_date": FUNDS_DATE, "evidence_file_id": other_file,
    "fact_confirmation": {
        "confirmer_user_id": 4, "account_id": company_id,
        "direction": "OUT", "amount": 100, "funds_date": FUNDS_DATE,
        "evidence_file_id": other_file, "fact_ref": "RW13-MISMATCH-FILE",
        "fact_source_id": file_source}})
check("RW13-M02 source evidence-file mismatch is refused",
      status == 422 and not booked(instruction)
      and source_status(file_source) == "VERIFIED", str(body))

# The manual review queue can list fact sources by status.
status, body = finance.call("GET", f"{FACT_SOURCES}?status=VERIFIED")
check("RW13-M02 fact sources are listed for manual review by status",
      status == 200 and any(row.get("id") == file_source for row in body)
      and all(row.get("status") == "VERIFIED" for row in body), str(body)[:240])


MONTH = "2030-06-01"


def set_domain_state(domain, state):
    sql(f"""INSERT IGNORE INTO system_configs (config_key, value_json, updated_at)
        VALUES ('cutover_state:{domain}', '"{state}"', UTC_TIMESTAMP())""")
    sql(f"UPDATE system_configs SET value_json='\"{state}\"' "
        f"WHERE config_key='cutover_state:{domain}'")


def activate(domain):
    set_domain_state(domain, "READY")
    return exec1.call("POST", f"{G103}/cutover/{domain}/state", {
        "state": "ACTIVATED", "first_month": MONTH})


def pending_config(domain):
    raw = sql("SELECT value_json FROM system_configs "
              f"WHERE config_key='cutover_pending:{domain}'")
    return json.loads(raw) if raw else {}


# M-10 fixture design (coordinator correction to the Codex draft):
# the pending contract is sourced by a management-fee accrual in a
# month no earlier suite touched (2030-06), so every other
# verification condition can be made genuinely green -- the formal
# computation and the legacy direct computation both price the fee
# at 5% of the 10000 collected rent (payable 9500), whereas an
# expense-item source can never satisfy the section 7.4 dual check
# (the legacy direct computation does not deduct expense items).
cid = clone_contract("RW13-FEE-PEND")
fee_plan_id = make_plan(f"RW13F{cid}", 1, "0.050000")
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
    VALUES (1, {cid}, '{MONTH}', '{MONTH}',
    'MANAGEMENT_FEE', 'ORIGINAL', NULL, 'CONTRACT_RENT', 10000,
    '{{}}', 1, {fee_plan_id}, 1, 0.050000, 0.100000, 0,
    '["RENT"]', 'FLOOR', 0, 500, 50,
    'RW13-FEE-{cid}', NULL, 'ACCRUED', NULL, NULL, 4, 4)""")

status, body = activate("management_fee")
check("RW13-M10 fee-domain pre-activation records the source contract pending",
      status == 200 and cid in (body.get("pending_verification_contract_ids") or [])
      and cid in pending_config("management_fee").get(MONTH, [])
      and body.get("verified_scope_bootstrap") is False, str(body))

if not sql("SELECT id FROM remittance_destinations "
           f"WHERE payee_party_id={PAYEE_PARTY} AND status='ACTIVE' LIMIT 1"):
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
set_domain_state("management_fee", "ACTIVATED")
set_domain_state("expenses", "ACTIVATED")
plan_id = make_plan("RW13SETTLE", 1, "0.050000")
set_terms(cid, plan_id, plan_snapshot(plan_id, "RW13SETTLE"))
charge_id = clone_charge(cid, 10000, MONTH, "RW13-FEE-PEND")
pay_account = make_account("RW13-PAY")
pay_profile = make_profile()
pay_id, _ = make_payment(pay_account, pay_profile, "TXN-RW13-FEE",
                         "2030/06/16", 10000, TENANT_NAME)
attribute(pay_id, cid)
allocate(pay_id, charge_id, 10000)
status, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": cid, "period_month": MONTH})
assert status == 201, (status, body)
settlement_id = body["id"]
settlement_path = f"{G103}/settlements/{settlement_id}"
status, body = finance.call("POST", f"{settlement_path}/submit", {})
assert status == 200, (status, body)
status, body = exec1.call("POST", f"{settlement_path}/approve", {})
assert status == 200, (status, body)
check("RW13-M10 the approved settlement prices the fee in both computations",
      sql(f"SELECT payable_amount FROM owner_settlements "
          f"WHERE id={settlement_id}") == "9500")

status, body = activate("remittance")
check("RW13-M10 remittance activation refuses the approved pending contract",
      status == 422 and f"契约 {cid}:" in str(body)
      and ("pending" in str(body) or "未解除" in str(body)), str(body))

status, body = finance.call("POST", f"{settlement_path}/finalize", {})
check("RW13-M10 finalization discharges the pending fee contract",
      status == 200 and cid not in pending_config("management_fee").get(MONTH, []),
      str(body))

status, body = activate("remittance")
check("RW13-M10 remittance activation succeeds after finalization",
      status == 200 and cid in (body.get("verified_contract_ids") or []), str(body))

finish()
