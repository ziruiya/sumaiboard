"""Live regressions for RW-14: M-02-R2 residuals A/B/C.

A: duplicate fact-source registration guard (six-field identity =
account/direction/amount/funds_date/fact_ref/evidence_file; five
fields with a different file routes to manual review) plus the
verify-time twin guard.
B: fact_source_id and expected_bank_ref are validated independently
when both are present (no short-circuit by the fact-source branch).
C: the source fact_ref must bind to the confirmation fact_ref.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

FACT_SOURCES = f"{G103}/transfers/fact-sources"
FUNDS_DATE = "2032-05-14"
company_id = make_account("RW14-COMP", account_type="COMPANY_FUNDS")
target_id = make_account("RW14-COMP2", account_type="COMPANY_FUNDS")
file_id = int(sql("SELECT MIN(id) FROM stored_files WHERE status='ACTIVE'"))
other_file = int(sql("SELECT MAX(id) FROM stored_files WHERE status='ACTIVE'"))
assert other_file != file_id

sql(f"""INSERT INTO fund_ledger_entries
    (tenant_id, entry_code, transaction_group_id, fund_account_id,
     management_contract_id, fund_category, entry_type, direction,
     amount, posting_date, accounting_month, source_type, source_id,
     created_by, updated_by)
    VALUES (1, 'RW14-SEED', 'RW14', {company_id}, {BASE_CONTRACT},
    'COMPANY_FUNDS', 'RECEIPT', 'IN', 10000, '2032-05-01',
    '2032-05-01', 'MANUAL_SEED', 1, 4, 4)""")


def transfer(suffix):
    key = f"RW14-{suffix}"
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": company_id, "to_account_id": target_id,
        "amount": 100, "management_contract_id": BASE_CONTRACT,
        "fund_category": "COMPANY_FUNDS",
        "reason": key, "idempotency_key": key})
    assert status == 201, (status, body)
    return body["id"]


def register_source(ref, *, file=file_id, account=company_id, amount=100):
    return finance.call("POST", FACT_SOURCES, {
        "account_id": account, "direction": "OUT", "amount": amount,
        "funds_date": FUNDS_DATE, "fact_ref": ref, "evidence_file_id": file})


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


# --- A1: exact duplicate registration is refused -------------------
source_a1 = make_fact_source("RW14-A1")
instruction = transfer("A1")
status, body = confirm(instruction, "RW14-A1", fact_source_id=source_a1)
assert status == 201 and booked(instruction), (status, body)
assert source_status(source_a1) == "CONSUMED"
status, body = register_source("RW14-A1")
check("RW14-A1 an identical re-registration after consumption is refused",
      status == 422
      and any("同一の資金事実の来源は既に登記されています" in text
              for text in blockers_of(body))
      and str(source_a1) in str(body), str(body))

# --- A2: five fields same, different evidence file -> manual review -
status, body = register_source("RW14-A2")
assert status == 201 and body["status"] == "PENDING", (status, body)
status, body = register_source("RW14-A2", file=other_file)
check("RW14-A2 five-field match with a different file routes to manual review",
      status == 422
      and any("人工核查" in text for text in blockers_of(body))
      and any("fact_ref を変えて" in text for text in blockers_of(body)),
      str(body))

# --- A3: same tuple and file, different fact_ref -> distinct fact ---
status, body = register_source("RW14-A3")
check("RW14-A3 a different fact_ref registers as a distinct fact",
      status == 201 and body["status"] == "PENDING", str(body))
source_a3 = body["id"]
status, body = verify_source(source_a3)
check("RW14-A3 the distinct-fact source verifies",
      status == 200 and body.get("status") == "VERIFIED"
      and source_status(source_a3) == "VERIFIED", str(body))

# --- B: bank consumption check runs even with a fact source --------
sql(f"""INSERT INTO bank_transactions
    (tenant_id, fund_account_id, bank_transaction_ref, transaction_date,
     direction, amount, counterparty_name, dedup_status, status,
     created_by, updated_by)
    VALUES (1, {company_id}, 'RW14-BANK-CONSUMED', '{FUNDS_DATE}',
    'OUT', 100, 'RW14', 'CLEAN', 'IMPORTED', 4, 4)""")
bank_txn = int(sql("SELECT id FROM bank_transactions "
                   "WHERE bank_transaction_ref='RW14-BANK-CONSUMED'"))
bank_instruction = transfer("B-BANK")
status, body = finance.call("POST",
                            f"{G103}/transfers/{bank_instruction}/legs", {
                                "leg": "OUT", "funds_date": FUNDS_DATE,
                                "bank_transaction_id": bank_txn})
assert status == 201 and booked(bank_instruction), (status, body)
assert sql(f"SELECT nature_kind FROM bank_transactions WHERE id={bank_txn}") \
    == "INTERNAL_TRANSFER"
source_b = make_fact_source("RW14-B-FACT")
combined = transfer("B-COMBINED")
status, body = confirm(combined, "RW14-B-FACT", fact_source_id=source_b,
                       expected_bank_ref="RW14-BANK-CONSUMED")
check("RW14-B the bank consumption check fires alongside a valid fact source",
      status == 422 and not booked(combined)
      and any("消費されて" in text for text in blockers_of(body))
      and source_status(source_b) == "VERIFIED", str(body))

# --- C: fact_ref binding -------------------------------------------
source_c = make_fact_source("RW14-REF-A")
instruction = transfer("C")
status, body = confirm(instruction, "RW14-REF-B", fact_source_id=source_c)
check("RW14-C a confirmation fact_ref differing from the source is refused",
      status == 422 and not booked(instruction)
      and source_status(source_c) == "VERIFIED", str(body))

finish()
