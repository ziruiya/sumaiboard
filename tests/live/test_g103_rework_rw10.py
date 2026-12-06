"""G1-03 RW-10 live tests: M-02 ONLY, OPTION_C (GPT R2-RW9 ruling,
MARKER SUMAIBOARD-G1-03-CODE-R2-RW9-20261203).

Manual-file evidence path: an authorized person's STRUCTURED fact
confirmation, bound to the registered leg content and the evidence
file, recorded in the audit trail. Mere file existence + ACTIVE
status proves no cash fact. Anti-duplicate is keyed on the fund-fact
identity (account / direction / amount / funds_date / fact_ref),
never on file_id: one aggregate file may prove several facts, and
one fact may not be booked twice through different files or
instructions. An in-transit leg booked on business evidence is
MATCHED (not re-booked) when its bank fact arrives.

Runs LAST among the g103 suites. Stack: g103test. Exit = failures.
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
company_id = make_account("RW10-COMP", account_type="COMPANY_FUNDS")
comp2_id = make_account("RW10-COMP2", account_type="COMPANY_FUNDS")
sql("DELETE FROM month_closes WHERE period IN "
    "('2030-03','2030-04','2030-05')")
sql("""UPDATE system_configs SET value_json='"ACTIVATED"'
       WHERE config_key='cutover_state:remittance'""")

sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type,
         source_id, created_by, updated_by)
        VALUES (1, 'RW10-SEED-COMP', 'rw10-seedcomp', {company_id},
                {BASE_CONTRACT}, 'COMPANY_FUNDS', 'RECEIPT', 'IN',
                1000000, '2030-01-05', '2030-01-01', 'MANUAL_SEED', 1,
                4, 4)""")


def make_transfer10(amount, key):
    s, b = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": company_id, "to_account_id": comp2_id,
        "amount": amount, "reason": "RW10 M-02 OPTION_C",
        "management_contract_id": BASE_CONTRACT,
        "fund_category": "COMPANY_FUNDS",
        "idempotency_key": key})
    assert s == 201, (s, b)
    return b["id"]


def stored_file10(key):
    sql(f"""INSERT INTO stored_files
            (tenant_id, storage_key, original_name, mime_type,
             size_bytes, sha256, uploaded_by, status, created_by,
             updated_by)
            VALUES (1, '{key}', 'rw10-evidence.pdf', 'application/pdf',
                    100, REPEAT('a', 64), 4, 'ACTIVE', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM stored_files "
                   f"WHERE storage_key='{key}'"))


def bank_txn10(account, direction, amount, date, ref=None):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, bank_transaction_ref,
             transaction_date, direction, amount, counterparty_name,
             dedup_status, status, created_by, updated_by)
            VALUES (1, {account}, {("'" + ref + "'") if ref else "NULL"},
                    '{date}', '{direction}', {amount}, 'RW10',
                    'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account} "
                   f"AND direction='{direction}' AND amount={amount}"))


def conf10(account, direction, amount, date, file_id, fact_ref,
           confirmer=4, **extra):
    conf = {"confirmer_user_id": confirmer, "account_id": account,
            "direction": direction, "amount": amount,
            "funds_date": date, "evidence_file_id": file_id,
            "fact_ref": fact_ref}
    conf.update(extra)
    return conf


def leg10(tid, which, date, **kw):
    payload = {"leg": which, "funds_date": date}
    payload.update(kw)
    confirmation = payload.get("fact_confirmation")
    client = finance if (not confirmation or
                         confirmation.get("confirmer_user_id") == 3) else exec1
    return client.call("POST", f"{G103}/transfers/{tid}/legs", payload)


def out_entry(tid):
    return sql("SELECT out_entry_id FROM fund_transfer_instructions "
               f"WHERE id={tid}")


# =====================================================================
# (1) No structured confirmation: file existence + ACTIVE is NOT
# evidence of any cash fact (closing condition 2, negative).
# =====================================================================
agg_file = stored_file10("rw10-agg-file")
t_a = make_transfer10(12000, "rw10-xfer-a")
status, body = leg10(t_a, "OUT", "2030-03-10",
                     evidence_file_id=agg_file)
check("RW10-M02a a file-only leg registration without structured "
      "fact confirmation is refused and books nothing",
      status == 422 and out_entry(t_a) in ("NULL", ""),
      str(status) + str(body)[:240])

# (2) The confirmer must be an authorized person other than the
# registrant (closing condition 2, authorization).
status, body = leg10(t_a, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 12000, "2030-03-10",
                         agg_file, "RW10-FACT-A", confirmer=3))
check("RW10-M02b confirmation by the registrant himself "
      "(finance user 3 confirming his own registration) is refused",
      status == 422, str(status) + str(body)[:240])
status, body = leg10(t_a, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 12000, "2030-03-10",
                         agg_file, "RW10-FACT-A", confirmer=999999))
check("RW10-M02b2 confirmation by a nonexistent / unauthorized "
      "confirmer is refused",
      status == 422, str(status) + str(body)[:240])

# (3) Confirmation content must match the leg fact (closing
# condition 2, binding): wrong amount, then wrong account.
status, body = leg10(t_a, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 9999, "2030-03-10",
                         agg_file, "RW10-FACT-A"))
check("RW10-M02c a confirmation whose amount differs from the leg "
      "fact is refused",
      status == 422, str(status) + str(body)[:240])
status, body = leg10(t_a, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         comp2_id, "OUT", 12000, "2030-03-10",
                         agg_file, "RW10-FACT-A"))
check("RW10-M02c2 a confirmation whose account differs from the "
      "leg account is refused",
      status == 422, str(status) + str(body)[:240])

# (4) A valid structured confirmation registers the leg and lands
# in the audit trail bound to the evidence file (condition 2).
# RW-13 fixture alignment: verify the source for fact A.
fact_source_a = make_fact_source(
    company_id, "OUT", 12000, "2030-03-10", agg_file, "RW10-FACT-A")
status, body = leg10(t_a, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 12000, "2030-03-10",
                         agg_file, "RW10-FACT-A",
                         fact_source_id=fact_source_a))
audit_reason = sql(
    "SELECT reason FROM audit_events WHERE "
    "action='g103.transfers.manual_fact_confirmed' AND "
    f"object_id={t_a} ORDER BY id DESC LIMIT 1")
import json as _json
try:
    # the mysql CLI batch output escapes backslashes (\\ for \),
    # so unescape before parsing the audit detail / note JSON
    _detail = _json.loads(audit_reason.replace("\\\\", "\\"))
    _note = _json.loads(_detail.get("note") or "{}")
except Exception:
    _note = {}
check("RW10-M02d a valid structured confirmation by an authorized "
      "executive registers the leg, and the audit record carries "
      "who / which fact / which file",
      status == 201 and _note.get("fact_ref") == "RW10-FACT-A"
      and _note.get("confirmer_user_id") == 4
      and _note.get("evidence_file_id") == agg_file
      and _note.get("amount") == 12000
      and _note.get("account_id") == company_id
      and bool(_note.get("confirmed_at")),
      str(status) + str(body)[:200] + audit_reason[:200])

# (5) The paired IN leg via a real bank transaction still completes
# the transfer (RW-8 first-leg occupation / pairing preserved,
# closing condition 1).
txn_a_in = bank_txn10(comp2_id, "IN", 12000, "2030-03-12")
status, body = leg10(t_a, "IN", "2030-03-12",
                     bank_transaction_id=txn_a_in)
check("RW10-M02e the paired bank-evidenced IN leg completes the "
      "transfer whose OUT leg was manually confirmed",
      status == 201 and body.get("status") == "COMPLETED",
      str(status) + str(body)[:240])

# (6) Same fund fact, DIFFERENT file and DIFFERENT instruction:
# refused -- anti-duplicate is by fund-fact identity, not file_id
# (closing condition 3).
other_file = stored_file10("rw10-other-file")
t_b = make_transfer10(12000, "rw10-xfer-b")
status, body = leg10(t_b, "OUT", "2030-03-10",
                     evidence_file_id=other_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 12000, "2030-03-10",
                         other_file, "RW10-FACT-A",
                         source_instruction_id=t_a))
check("RW10-M02f the same fund fact re-registered through a "
      "different file and a different instruction is refused",
      status == 422 and out_entry(t_b) in ("NULL", ""),
      str(status) + str(body)[:240])

# (7) Same fund fact, SAME file, different instruction: refused.
status, body = leg10(t_b, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 12000, "2030-03-10",
                         agg_file, "RW10-FACT-A",
                         source_instruction_id=t_a))
check("RW10-M02g the same fund fact re-registered through the "
      "same file under a different instruction is refused",
      status == 422, str(status) + str(body)[:240])

# (8) The SAME aggregate file proves a DIFFERENT fact: allowed
# (aggregate statement path of the ruling table).
t_c = make_transfer10(8000, "rw10-xfer-c")
# RW-13 fixture alignment: verify the source for fact C.
fact_source_c = make_fact_source(
    company_id, "OUT", 8000, "2030-03-10", agg_file, "RW10-FACT-C")
status, body = leg10(t_c, "OUT", "2030-03-10",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 8000, "2030-03-10",
                         agg_file, "RW10-FACT-C",
                         fact_source_id=fact_source_c))
check("RW10-M02h one aggregate evidence file may prove several "
      "distinct fund facts (file_id is not the fact identity)",
      status == 201, str(status) + str(body)[:240])

# (9) A DELETED file is refused as evidence for a new fact, even
# with an otherwise valid confirmation (ruling table, last row).
dead_file = stored_file10("rw10-dead-file")
sql(f"UPDATE stored_files SET status='DELETED' WHERE id={dead_file}")
t_d = make_transfer10(5000, "rw10-xfer-d")
status, body = leg10(t_d, "OUT", "2030-03-10",
                     evidence_file_id=dead_file,
                     fact_confirmation=conf10(
                         company_id, "OUT", 5000, "2030-03-10",
                         dead_file, "RW10-FACT-D"))
check("RW10-M02i a DELETED evidence file is refused for a new "
      "fact registration",
      status == 422, str(status) + str(body)[:240])

# (10) In-transit leg on business evidence, then the bank fact
# arrives: it must MATCH the existing booking, never re-book the
# same cash through another instruction (closing condition 3 +
# ruling table, in-transit row).
t_e = make_transfer10(6000, "rw10-xfer-e")
txn_e_out = bank_txn10(company_id, "OUT", 6000, "2030-04-10",
                       ref="RW10-BANK-OUT-E")
status, body = leg10(t_e, "OUT", "2030-04-10",
                     bank_transaction_id=txn_e_out)
assert status == 201, (status, body)
status, body = leg10(t_e, "IN", "2030-04-12",
                     evidence_file_id=agg_file,
                     fact_confirmation=conf10(
                         comp2_id, "IN", 6000, "2030-04-12",
                         agg_file, "RW10-FACT-E-IN",
                         expected_bank_ref="RW10-PENDING-IN-E"))
check("RW10-M02j an in-transit IN leg may be registered on "
      "qualified business evidence before any bank-side evidence "
      "exists",
      status == 201 and body.get("status") == "COMPLETED",
      str(status) + str(body)[:240])
# the bank fact now arrives...
txn_e_in = bank_txn10(comp2_id, "IN", 6000, "2030-04-12",
                      ref="RW10-PENDING-IN-E")
# ...and a second instruction tries to book it as its own IN leg.
t_f = make_transfer10(6000, "rw10-xfer-f")
status, body = leg10(t_f, "IN", "2030-04-12",
                     bank_transaction_id=txn_e_in)
in_entries_e = sql(
    "SELECT COUNT(*) FROM fund_ledger_entries WHERE "
    "transaction_group_id=(SELECT transaction_group_id FROM "
    f"fund_transfer_instructions WHERE id={t_e}) AND direction='IN'")
check("RW10-M02k when the bank fact arrives, it matches the "
      "in-transit booking: booking it again under another "
      "instruction is refused and the cash exists exactly once",
      status == 422 and in_entries_e == "1",
      str(status) + str(body)[:240] + " in_entries=" + in_entries_e)

finish()
