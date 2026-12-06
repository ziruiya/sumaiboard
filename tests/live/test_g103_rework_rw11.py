"""Live regression cases for G1-03 RW-11. Run on the g103test stack."""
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


month = "2032-01-01"
first_contract = clone_contract("RW11-SOURCE-A")
second_contract = clone_contract("RW11-SOURCE-B")
cutover = f"{G103}/cutover/remittance/state"


def activate_for_month():
    sql("UPDATE system_configs SET value_json='\"READY\"' "
        "WHERE config_key='cutover_state:remittance'")
    return exec1.call("POST", cutover, {"state": "ACTIVATED", "first_month": month})


status, body = activate_for_month()
check("RW11-M10 no monthly source facts permits empty bootstrap",
      status == 200 and body.get("verified_scope_bootstrap") is True, str(body))
clone_charge(first_contract, 100, month, "RW11-SOURCE-A")
status, body = activate_for_month()
check("RW11-M10 source contract without snapshot blocks and names that contract",
      status == 422 and f"契约 {first_contract}:" in str(body)
      and f"契约 {second_contract}:" not in str(body), str(body))
clone_charge(second_contract, 100, month, "RW11-SOURCE-B")
status, body = activate_for_month()
check("RW11-M10 all source contracts missing snapshots block bootstrap",
      status == 422 and all(f"契约 {cid}:" in str(body)
                            for cid in (first_contract, second_contract)), str(body))

source = make_account("RW11-COMP", account_type="COMPANY_FUNDS")
target = make_account("RW11-COMP2", account_type="COMPANY_FUNDS")
file_id = int(sql("SELECT MIN(id) FROM stored_files WHERE status='ACTIVE'"))
sql(f"""INSERT INTO fund_ledger_entries
    (tenant_id, entry_code, transaction_group_id, fund_account_id,
     management_contract_id, fund_category, entry_type, direction,
     amount, posting_date, accounting_month, source_type, source_id,
     created_by, updated_by)
    VALUES (1, 'RW11-SEED', 'RW11', {source}, {BASE_CONTRACT},
    'COMPANY_FUNDS', 'RECEIPT', 'IN', 10000, '2032-03-01', '2032-03-01',
    'MANUAL_SEED', 1, 4, 4)""")


def transfer(key):
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": source, "to_account_id": target, "amount": 100,
        "management_contract_id": BASE_CONTRACT, "fund_category": "COMPANY_FUNDS",
        "reason": key, "idempotency_key": key,
    })
    assert status == 201, (status, body)
    return body["id"]


def confirm(client, instruction, fact_ref, confirmer=4, *,
            evidence_file=file_id, **fact_attributes):
    return client.call("POST", f"{G103}/transfers/{instruction}/legs", {
        "leg": "OUT", "funds_date": "2032-03-14", "evidence_file_id": evidence_file,
        "fact_confirmation": {
            "account_id": source, "direction": "OUT", "amount": 100,
            "funds_date": "2032-03-14", "evidence_file_id": evidence_file,
            "confirmer_user_id": confirmer, "fact_ref": fact_ref,
            **fact_attributes,
        },
    })


first = transfer("RW11-FIRST")
status, body = confirm(finance, first, "RW11-FACT")
check("RW11-M02 forged confirmer ID is rejected", status == 422, str(body))
status, body = confirm(finance, first, "RW11-FACT", confirmer=3)
check("RW11-M02 registrant self-confirmation is rejected", status == 422, str(body))
status, body = confirm(exec1, first, "RW11-FACT",
                       expected_bank_ref="RW11-BANK-FACT")
event = sql("SELECT MAX(id) FROM audit_events "
            "WHERE action='g103.transfers.manual_fact_confirmed' "
            f"AND object_id={first} AND actor_id=4")
check("RW11-M02 authenticated second person confirms successfully",
      status == 201 and event not in ("NULL", ""), str(body))
for method in ("PATCH", "DELETE"):
    status, body = exec1.call(method, f"/api/audit-events/{event}", {})
    check(f"RW11-M02 confirmation audit {method} is rejected",
          status == 405 and body.get("detail") == "監査イベントは変更・削除できません",
          str(body))


def stored_evidence(key):
    sql(f"""INSERT INTO stored_files
        (tenant_id, storage_key, original_name, mime_type, size_bytes,
         sha256, uploaded_by, status, created_by, updated_by)
        VALUES (1, '{key}', '{key}.pdf', 'application/pdf', 1,
                REPEAT('a', 64), 4, 'ACTIVE', 4, 4)""")
    return int(sql(f"SELECT id FROM stored_files WHERE storage_key='{key}'"))


unrelated = stored_evidence("rw11-unrelated")
other_leg = stored_evidence("rw11-other-leg")
for file, suffix in ((unrelated, "unrelated"), (other_leg, "other-leg")):
    sql(f"""INSERT INTO bank_statement_files
        (tenant_id, fund_account_id, file_id, file_hash, period_from,
         period_to, row_count, total_in_amount, total_out_amount, status,
         idempotency_key, created_by, updated_by)
        VALUES (1, {source}, {file}, SHA2('rw11-{suffix}', 256), '2032-03-01',
                '2032-03-31', 0, 0, 0, 'CONFIRMED', 'rw11-{suffix}', 4, 4)""")
sql(f"UPDATE fund_transfer_instructions SET in_evidence_file_id={other_leg} "
    f"WHERE id={first}")
status, rec = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": source, "period_month": "2032-03-01",
    "statement_balance": 10000, "statement_evidence_file_id": file_id,
})
assert status == 201, (status, rec)
path = f"{G103}/reconciliations/{rec['id']}"
for file, label, expected in (
        (other_leg, "opposite leg file rejected", 422),
        (unrelated, "unrelated statement file rejected", 422),
        (file_id, "bound in-transit leg file accepted", 200)):
    item = {"direction": "LEDGER_ONLY", "amount": 100,
            "fact_ref_type": "TRANSFER", "fact_ref_id": first,
            "evidence_ref": f"stored_file:{file}", "expected_resolution": "次月到達"}
    status, body = exec1.call("POST", f"{path}/approve", {"bridge_items": [item]})
    check(f"RW11-M20 {label}", status == expected, str(body))
status, body = finance.call("POST", f"{path}/confirm", {"bridge_items": [item]})
check("RW11-M20 qualified in-transit bridge confirms", status == 200, str(body))


replay = transfer("RW11-REPLAY")
status, body = confirm(exec1, replay, "RW11-ALTERED-FACT",
                       evidence_file=unrelated, source_instruction_id=first)
check("RW11-M02 original instruction leg rejects replay with changed label, file and wrapper",
      status == 422 and any("同一の資金事実" in b for b in blockers_of(body)), str(body))
status, body = confirm(exec1, replay, "RW11-ALTERED-FACT",
                       evidence_file=unrelated, expected_bank_ref="RW11-BANK-FACT")
check("RW11-M02 bank reference rejects replay through another instruction",
      status == 422 and any("同一の資金事実" in b for b in blockers_of(body)), str(body))

distinct = transfer("RW11-DISTINCT")
# RW-13 fixture alignment: verify the source for the distinct fact.
distinct_source = make_fact_source(
    source, "OUT", 100, "2032-03-14", file_id, "RW11-FACT")
status, body = confirm(exec1, distinct, "RW11-FACT",
                       fact_source_id=distinct_source)
check("RW11-M02 distinct instruction leg with identical account, direction, amount and date is accepted",
      status == 201 and sql(
          f"SELECT COUNT(DISTINCT out_entry_id) FROM fund_transfer_instructions "
          f"WHERE id IN ({first}, {distinct})") == "2", str(body))


account = make_account("RW11-REMIT")
profile = make_profile()
sql("UPDATE system_configs SET value_json='\"ACTIVATED\"' "
    "WHERE config_key='cutover_state:remittance'")


def review_payment_import(statement_id):
    path = f"{G103}/bank-imports/{statement_id}"
    status, statement = finance.call("GET", path)
    assert status == 200, (status, statement)
    for line in statement["lines"]:
        if line["classification"] == "NEEDS_CONFIRM":
            status, body = finance.call(
                "POST", f"{G103}/bank-imports/parses/{line['parse_id']}/judge",
                {"decision": "CONFIRM_NEEDS",
                 "note": f"RW11 verified distinct receipt {line['bank_transaction_ref']}"})
            assert status == 200, (status, body)


def new_attempt(tag):
    _, settlement, _ = build_finalized_settlement(
        tag, 100, "2032-04-01", "2032/04/16", account, profile,
        review_import=review_payment_import)
    obligation = obligation_of(settlement)
    assert obligation["dimensions"]["obligation_amount"] == 100, obligation
    status, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account, "transfer_date": "2032-04-20",
        "obligation_ids": [obligation["id"]],
    })
    assert status == 201, (status, batch)
    path = f"{G103}/remittance-batches/{batch['id']}"
    for client, action, payload in (
            (exec1, "approve", {}), (finance, "generate-file", {}),
            (finance, "submit", {"bank_reference": tag})):
        status, body = client.call("POST", f"{path}/{action}", payload)
        assert status == 200, (status, body)
    return settlement, batch["lines"][0]["id"]


def result_line(attempt, tag, arrival, debit, result="SUCCEEDED"):
    return {
        "attempt_id": attempt, "result": result, "actual_amount": arrival,
        "debit_amount": debit, "debit_confirmed": True,
        "bank_value_date": "2032-04-25", "bank_reference": tag,
    }


def check_components(label, settlement, arrival, debit):
    dims = obligation_of(settlement)["dimensions"]
    check(label, dims["fulfilled"] == arrival
          and dims["difference_open_cash_shortfall"] == debit - arrival
          and dims["difference_open_undisbursed"] == 100 - debit
          and dims["difference_open"] == 100 - arrival
          and dims["anomalies"] == [], str(dims))


for tag, arrival, debit in (("RW11A", 60, 80), ("RW11B", 80, 80),
                            ("RW11C", 0, 80), ("RW11D", 60, 100)):
    settlement, attempt = new_attempt(tag)
    import_result([result_line(attempt, tag, arrival, debit)])
    check_components(f"RW11-M05/M06 {tag} arrival and differences conserve",
                     settlement, arrival, debit)

settlement, attempt = new_attempt("RW11E")
sql(f"UPDATE remittance_attempts SET result='SUCCEEDED' WHERE id={attempt}")
dims = obligation_of(settlement)["dimensions"]
check("RW11-M06 historical success without evidence surfaces anomaly",
      dims["fulfilled"] == 0 and {
          "code": "SUCCEEDED_WITHOUT_ARRIVAL_FACT", "attempt_id": attempt,
      } in dims["anomalies"], str(dims))

settlement, attempt = new_attempt("RW11F")
pending = result_line(attempt, "RW11F", 80, 80, result="UNKNOWN")
pending.pop("bank_reference")
import_result([pending])
import_result([result_line(attempt, "RW11F", 60, 80)], client=exec1)
check_components("RW11-M05 qualification of pending evidence conserves",
                 settlement, 60, 80)
check("RW11-M05 qualification preserves original UNKNOWN evidence",
      sql(f"SELECT COUNT(*) FROM bank_evidence_lines WHERE attempt_id={attempt} "
          "AND result IN ('UNKNOWN','SUCCEEDED')") == "2")


# Capture every column so both direct mutations can be reverted exactly.
# RW-13 fixture alignment: verify one source for all probe attempts.
probe = transfer("RW11-CHAIN-PROBE")
probe_source = make_fact_source(
    source, "OUT", 100, "2032-03-14", file_id, "RW11-CHAIN-PROBE")
columns = [line.split("\t")[0] for line in sql("SHOW COLUMNS FROM audit_events").splitlines()]
column_list = ", ".join(f"`{column}`" for column in columns)
encoded_row = sql(f"SELECT HEX(JSON_ARRAY({column_list})) FROM audit_events WHERE id={event}")
values = json.loads(bytes.fromhex(encoded_row).decode("utf-8"))


def sql_literal(value):
    if value is None:
        return "NULL"
    return f"CONVERT(UNHEX('{str(value).encode('utf-8').hex()}') USING utf8mb4)"


def check_confirmation_chain_failure(mutation):
    status, body = confirm(exec1, probe, "RW11-CHAIN-PROBE",
                       fact_source_id=probe_source)
    check(f"RW11-M02 confirmation read fails after direct SQL {mutation}",
          status == 500 and sql("SELECT out_entry_id FROM fund_transfer_instructions "
                                f"WHERE id={probe}") == "NULL", str(body))


sql(f"UPDATE audit_events SET reason='{{}}' WHERE id={event}")
try:
    check_confirmation_chain_failure("UPDATE")
finally:
    original_reason = sql_literal(values[columns.index("reason")])
    sql(f"UPDATE audit_events SET reason={original_reason} WHERE id={event}")

sql(f"DELETE FROM audit_events WHERE id={event}")
try:
    check_confirmation_chain_failure("DELETE")
finally:
    original_values = ", ".join(map(sql_literal, values))
    sql(f"INSERT INTO audit_events ({column_list}) VALUES ({original_values})")

status, body = confirm(exec1, probe, "RW11-CHAIN-PROBE",
                       fact_source_id=probe_source)
check("RW11-M02 confirmation read succeeds after restoring the audit record",
      status == 201, str(body))

finish()
