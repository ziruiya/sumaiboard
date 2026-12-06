"""G1-03 B4 live tests: month-close execution (section 10).

EX-23 prepare->cancel restores origin exactly (incl. CLOSED / REOPENED),
EX-24 close premise blockers, EX-25 SKIPPED auto-INVALIDATED in the same
transaction, EX-26 writes into a CLOSED month only via correction path.
Stack: g103test. Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

sql("DELETE FROM month_closes WHERE period IN "
    "('2026-08','2026-09','2026-11','2026-12','2027-01')")

# --- EX-23a: OPEN origin -----------------------------------------------------
status, body = finance.call("POST", f"{G103}/month-closes/2026-12/prepare", {})
check("EX-23a prepare records origin OPEN",
      status == 201 and body["origin_period_status"] == "OPEN", str(body)[:200])
status, body = finance.call("POST", f"{G103}/month-closes/2026-12/cancel-prepare",
                            {"reason": "テスト取消"})
check("EX-23b cancel restores OPEN exactly",
      status == 200 and body["status"] == "OPEN", str(body)[:200])
status, body = finance.call("GET", f"{G103}/month-closes/2026-12")
check("EX-23c month is OPEN again afterwards",
      body["status"] == "OPEN", str(body)[:200])

# --- EX-23b: CLOSED origin returns to CLOSED, never blanket OPEN -------------
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at)
       VALUES ('b4-close-202608', '2026-08', 1, 'CLOSED', '{"scope":"rental"}',
               'x', 3, UTC_TIMESTAMP(6))""")
# M-30 (RW-5) corrected expectations: the frozen state machine allows
# prepare ONLY from OPEN / REOPENED. The former EX-23d-f expectations
# (prepare from CLOSED succeeds and cancel restores CLOSED) encoded
# the defect itself; they are replaced, not deleted (M-16 ledger).
status, body = finance.call("POST", f"{G103}/month-closes/2026-08/prepare", {})
check("EX-23d M-30: prepare from CLOSED is refused (OPEN/REOPENED only)",
      status == 409, str(status) + str(body)[:200])
check("EX-23e M-30: the refused prepare created no new month-close row",
      sql("SELECT COUNT(*) FROM month_closes WHERE period='2026-08'")
      == "1", "")
status, body = finance.call("GET", f"{G103}/month-closes/2026-08")
check("EX-23f persisted state remains CLOSED",
      body["status"] == "CLOSED", str(body)[:200])

# --- EX-23c: REOPENED origin keeps its scope ---------------------------------
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at,
       origin_scope_ref, reopen_reason)
       VALUES ('b4-close-202609', '2026-09', 1, 'REOPENED', '{"scope":"rental"}',
               'x', 3, UTC_TIMESTAMP(6), 'scope:allocations',
               '再開理由テキスト')""")
status, body = finance.call("POST", f"{G103}/month-closes/2026-09/prepare", {})
check("EX-23g prepare from REOPENED saves origin + scope",
      status == 201 and body["origin_period_status"] == "REOPENED"
      and body["origin_scope_ref"] == "scope:allocations", str(body)[:240])
status, body = finance.call("POST", f"{G103}/month-closes/2026-09/cancel-prepare",
                            {"reason": "財務取消"})
check("EX-23h REOPENED-origin cancel requires executive approval",
      status == 422, str(body)[:200])
status, body = exec1.call("POST", f"{G103}/month-closes/2026-09/cancel-prepare",
                          {"reason": "承認付き取消"})
check("EX-23i executive cancel restores REOPENED with scope intact",
      status == 200 and body["status"] == "REOPENED", str(body)[:200])

# --- EX-26: CLOSED month writes go through correction only -------------------
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": BASE_CONTRACT,
                             "period_month": "2026-08-01"})
check("EX-26 direct write into a CLOSED month is refused (423)",
      status == 423, str(status) + str(body)[:160])

# --- EX-24: close premise blockers --------------------------------------------
sql("""INSERT INTO owner_settlements
       (tenant_id, settlement_code, management_contract_id, settlement_month,
        settlement_kind, cutoff_date, opening_available_balance,
        collected_income, management_fee, approved_expenses,
        adjustment_amount, payable_amount, closing_available_balance,
        outstanding_expense_balance, calculation_snapshot, status)
       VALUES (1, 'B4-CLOSE-DRAFT', {cid}, '2027-01-01', 'REGULAR',
               '2027-01-31', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}', 'DRAFT')"""
    .format(cid=BASE_CONTRACT))
account_id = make_account("B4-CLOSE")
profile_id = make_profile()
csv_text = "\n".join([HEADER, "2027/01/15,5000,,5000,ﾐｾｲ,家賃,TXN-B4-CLOSE-1"])
status, body = finance.call("POST", f"{G103}/bank-imports", {
    "fund_account_id": account_id, "profile_id": profile_id,
    "filename": "close.csv",
    "content_base64": base64.b64encode(csv_text.encode()).decode()})
file_id = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{file_id}/precheck", {})
s, b = finance.call("POST", f"{G103}/bank-imports/{file_id}/confirm", {})
assert s == 200, (s, b)
status, body = finance.call("POST", f"{G103}/month-closes/2027-01/prepare", {})
assert status == 201, (status, body)
status, body = exec1.call("POST", f"{G103}/month-closes/2027-01/close", {})
bl = blockers_of(body)
check("EX-24a close is blocked with a blockers list (no partial close)",
      status == 422 and len(bl) >= 2, str(bl)[:300])
check("EX-24b blockers name the unfinalized settlement",
      any("未確定" in b for b in bl), str(bl)[:300])
check("EX-24c blockers name unprocessed bank lines",
      any("未処理の銀行行" in b for b in bl), str(bl)[:300])
check("EX-24d blockers name reconciliation / watermark gaps",
      any("照合" in b for b in bl), str(bl)[:300])
status, body = finance.call("GET", f"{G103}/month-closes/2027-01")
check("EX-24e month stays PREPARED after blocked close",
      body["status"] == "PREPARED", str(body)[:160])
status, body = finance.call("POST", f"{G103}/month-closes/2027-01/cancel-prepare",
                            {"reason": "blocker 解消のため"})
check("EX-24f prepare can be cancelled back to OPEN for rework",
      status == 200 and body["status"] == "OPEN", str(body)[:160])

# --- EX-25: SKIPPED auto-invalidation in the same transaction ------------------
contract_id = clone_contract("CL25")
charge_id = clone_charge(contract_id, 30000, "2026-11-01", "CL25")
sql(f"""INSERT INTO contract_month_dispositions
        (tenant_id, management_contract_id, period_month, revision, result,
         reason, evidence_snapshot, registered_by, confirmed_by, status)
        VALUES (1, {contract_id}, '2026-11-01', 1, 'SKIPPED', '対象なし',
                '{{"charges":0,"payments":0,"allocations":0,"expenses":0}}',
                3, 4, 'CONFIRMED')""")
check("EX-25a SKIPPED disposition registered as CONFIRMED",
      sql("SELECT status FROM contract_month_dispositions "
          f"WHERE management_contract_id={contract_id}") == "CONFIRMED")
account2 = make_account("B4-CL25")
pay_id, _ = make_payment(account2, profile_id, "TXN-B4-CL25",
                         "2026/11/17", 30000, TENANT_NAME)
attribute(pay_id, contract_id)
allocate(pay_id, charge_id, 30000)
check("EX-25b allocation fact invalidates SKIPPED in the same transaction",
      sql("SELECT status FROM contract_month_dispositions "
          f"WHERE management_contract_id={contract_id}") == "INVALIDATED")

# --- B5: SKIPPED hooks on the two remaining routes (section 10.3) -------------
# Route 1: conversion cancellation (section 3.6).
contract_cc = clone_contract("CL26")
pay_cc, txn_cc = make_payment(account2, profile_id, "TXN-B5-CC",
                              "2026/11/18", 20000, TENANT_NAME)
finance.call("POST", f"{G103}/payments/{pay_cc}/attributions", {
    "management_contract_id": contract_cc, "basis_kind": "MANUAL",
    "basis_detail": {"note": "B5 convert-cancel SKIPPED テスト"}})
sql(f"""INSERT INTO contract_month_dispositions
        (tenant_id, management_contract_id, period_month, revision, result,
         reason, evidence_snapshot, registered_by, confirmed_by, status)
        VALUES (1, {contract_cc}, '2026-11-01', 1, 'SKIPPED', '対象なし',
                '{{"charges":0,"payments":0,"allocations":0,"expenses":0}}',
                3, 4, 'CONFIRMED')""")
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_cc}/cancel-conversion",
    {"reason": "B5 入金化取消テスト"})
check("EX-25c convert-cancel succeeds", status == 200, str(body)[:200])
check("EX-25d SKIPPED is INVALIDATED in the same transaction as the "
      "conversion cancellation (no manual transition afterwards)",
      sql("SELECT status FROM contract_month_dispositions "
          f"WHERE management_contract_id={contract_cc}") == "INVALIDATED")

# Route 2: allocation reversal (section 4.5 correction route).
contract_rv = clone_contract("CL27")
charge_rv = clone_charge(contract_rv, 25000, "2026-11-01", "CL27")
pay_rv, _txn_rv = make_payment(account2, profile_id, "TXN-B5-RV",
                               "2026/11/19", 25000, TENANT_NAME)
attribute(pay_rv, contract_rv)
alloc_rv = allocate(pay_rv, charge_rv, 25000)
sql(f"""INSERT INTO contract_month_dispositions
        (tenant_id, management_contract_id, period_month, revision, result,
         reason, evidence_snapshot, registered_by, confirmed_by, status)
        VALUES (1, {contract_rv}, '2026-11-01', 1, 'SKIPPED', '対象なし',
                '{{"charges":0,"payments":0,"allocations":0,"expenses":0}}',
                3, 4, 'CONFIRMED')""")
status, body = finance.call("POST", f"{G103}/allocations/{alloc_rv}/reverse",
                            {"reason": "B5 消込更正テスト"})
check("EX-25e allocation reversal succeeds", status == 200, str(body)[:200])
check("EX-25f SKIPPED is INVALIDATED in the same transaction as the "
      "allocation reversal",
      sql("SELECT status FROM contract_month_dispositions "
          f"WHERE management_contract_id={contract_rv}") == "INVALIDATED")

finish()
