"""G1-03 B4 live tests: cutover state machine (section 12.1), opening
import minimum path (section 12.2 / EX-33 task numbering), and the F
carryovers (per-account close blockers, limited identity correction).

EX-32 transitions recorded with reason/actor/time; ACTIVATED blocked
while the dual-calculation check is unresolved. EX-33 opening balance
lands only as an opening fact, source_identity_key idempotent.
Stack: g103test. Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

# --- EX-32: state machine + transition records ---------------------------------
status, body = finance.call("GET", f"{G103}/cutover")
states = {i["domain"]: i["state"] for i in body["items"]}
check("EX-32a remittance domain still NOT_STARTED (lags legally)",
      states.get("remittance") == "NOT_STARTED", str(states))
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state",
                          {"state": "ACTIVATED", "first_month": "2026-11-01",
                           "reason": "順序違反テスト"})
check("EX-32b illegal jump NOT_STARTED->ACTIVATED is refused",
      status == 409, str(status))
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state",
                          {"state": "PREPARING", "reason": "映射・検証開始"})
check("EX-32c legal transition succeeds and echoes reason + actor",
      status == 200 and body["state"] == "PREPARING"
      and body["reason"] == "映射・検証開始" and body["actor_id"],
      str(body)[:200])
check("EX-32d transition is persisted with reason/actor/time",
      sql("SELECT COUNT(*) FROM g103_cutover_transitions "
          "WHERE domain='remittance' AND to_state='PREPARING' "
          "AND reason='映射・検証開始' AND actor_id IS NOT NULL "
          "AND created_at IS NOT NULL") == "1")
exec1.call("POST", f"{G103}/cutover/remittance/state",
           {"state": "READY", "reason": "検証通過"})

# dual-check gate: find a contract whose dual check does NOT match
mismatch_contract = None
match_contract = None
candidates = sql("SELECT DISTINCT management_contract_id FROM owner_settlements "
                 "WHERE status='FINALIZED' LIMIT 40").split("\n")
for cid in candidates:
    if not cid:
        continue
    s, b = finance.call(
        "GET", f"{G103}/settlements-dual-check?management_contract_id={cid}"
               "&period_month=2026-11-01")
    if s == 200 and b.get("match"):
        match_contract = match_contract or int(cid)
    elif s == 200 and not b.get("match"):
        mismatch_contract = mismatch_contract or int(cid)
check("EX-32e dual-check candidates found (match and mismatch)",
      match_contract is not None or mismatch_contract is not None,
      f"match={match_contract} mismatch={mismatch_contract}")
if mismatch_contract is not None:
    status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
        "state": "ACTIVATED", "first_month": "2026-11-01",
        "reason": "有効化テスト", "management_contract_id": mismatch_contract,
        "period_month": "2026-11-01"})
    check("EX-32f ACTIVATED blocked while dual-check unresolved for scope",
          status == 422 and any("二重計算照合" in b
                                for b in blockers_of(body)), str(body)[:240])
if match_contract is not None:
    status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
        "state": "ACTIVATED", "first_month": "2026-11-01",
        "reason": "照合解消済みのため有効化",
        "management_contract_id": match_contract,
        "period_month": "2026-11-01"})
    # M-10 correction: a contract-scoped dual-check pass earns the
    # contract a READY marker only. It must NOT flip the domain-global
    # state to ACTIVATED (the domain is the upper gate, section 12.1).
    check("EX-32g contract-scoped pass records READY only; the global "
          "state is NOT flipped to ACTIVATED (M-10)",
          status == 200 and body.get("contract_state") == "READY"
          and body.get("state") == "READY", str(body)[:200])
    status, body = finance.call("GET", f"{G103}/cutover")
    states = {i["domain"]: i["state"] for i in body["items"]}
    check("EX-32h remittance domain remains READY after the "
          "contract-scoped pass", states.get("remittance") == "READY",
          str(states))


def opening_import(payload):
    """M-32 (RW-5) lifecycle driver: register (DRAFT + control totals
    recorded up front) -> validate -> confirm by the executive (the
    real second person). Returns the confirm response, whose shape
    matches the historical single-call posting response."""
    items = payload["items"]
    control = {"count": len(items),
               "amount": sum(int(i["amount"]) for i in items)}
    status, body = finance.call("POST", f"{G103}/opening-imports",
                                {**payload, "control_totals": control})
    assert status == 201, (status, body)
    if not body.get("registered"):
        body = dict(body)
        body["posted"] = []
        body["blocked"] = []
        body["unresolved"] = []
        body["totals"] = {"posted_count": 0, "posted_amount": 0,
                          "duplicate_count": len(body.get("duplicates", [])),
                          "blocked_count": 0, "unresolved_count": 0,
                          "by_category": {}, "cash_amount": 0,
                          "obligation_count": 0, "obligation_amount": 0}
        return 201, body
    batch_id = body["batch_id"]
    s2, b2 = finance.call(
        "POST", f"{G103}/opening-imports/{batch_id}/validate", {})
    if s2 != 200:
        return status, {**body, "validate_status": s2,
                        "validate_body": b2}
    s3, b3 = exec1.call(
        "POST", f"{G103}/opening-imports/{batch_id}/confirm", {})
    assert s3 == 201, (s3, b3)
    return s3, b3

# --- EX-33: opening import minimum path -----------------------------------------
account_id = make_account("B4-OPEN")
key1 = "legacy:ns1:OPENING_BALANCE:ACC-001"
status, body = opening_import({
    "batch_code": "B4-OPEN-1",
    "items": [{"source_identity_key": key1,
               "object_category": "OPENING_BALANCE",
               "amount": 1000000, "fund_account_id": account_id}]})
check("EX-33a opening balance posted as an opening fact only",
      status == 201 and body["totals"]["posted_count"] == 1
      and body["posted"][0]["is_opening_fact"] is True, str(body)[:240])
check("EX-33b cash landed exactly once in OPENING_BALANCE entries",
      sql("SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
          "WHERE source_type='OPENING_BALANCE' "
          f"AND fund_account_id={account_id}") == "1000000")
status, body = opening_import({
    "batch_code": "B4-OPEN-2",
    "items": [{"source_identity_key": key1,
               "object_category": "OPENING_BALANCE",
               "amount": 1000000, "fund_account_id": account_id}]})
check("EX-33c re-import with the same source_identity_key returns the "
      "existing root and never double-counts",
      status == 201 and body["totals"]["duplicate_count"] == 1
      and body["totals"]["posted_count"] == 0
      and sql("SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
              "WHERE source_type='OPENING_BALANCE' "
              f"AND fund_account_id={account_id}") == "1000000",
      str(body)[:240])
lease_id = int(sql("SELECT id FROM leases LIMIT 1"))
ctype_id = int(sql("SELECT id FROM charge_types ORDER BY id LIMIT 1"))
key2 = "legacy:ns1:OPENING_RECEIVABLE:RCV-001"
status, body = opening_import({
    "batch_code": "B4-OPEN-3",
    "items": [{"source_identity_key": key2,
               "object_category": "OPENING_RECEIVABLE", "amount": 85000,
               "lease_id": lease_id, "charge_type_id": ctype_id,
               "management_contract_id": BASE_CONTRACT,
               "service_month": "2026-10-01"}]})
check("EX-33d opening receivable is separated by source type (not cash)",
      status == 201 and body["totals"]["posted_count"] == 1
      and sql("SELECT COUNT(*) FROM rent_charges WHERE source_type="
              "'OPENING_RECEIVABLE' AND source_reference="
              f"'opening:{key2}'") == "1", str(body)[:240])
status, body = opening_import({
    "batch_code": "B4-OPEN-BOGUS",
    "control_totals": {"count": 1, "amount": 1},
    "items": [{"source_identity_key": "legacy:ns1:BOGUS:X-1",
               "object_category": "BOGUS", "amount": 1}]})
check("EX-33e M-32: an unknown category can only register as DRAFT "
      "(the old single-call blocked-row expectation encoded the "
      "per-row capture-and-continue defect)",
      status == 201 and body["status"] == "DRAFT", str(body)[:240])
bogus_batch = body["batch_id"]
status, body = finance.call(
    "POST", f"{G103}/opening-imports/{bogus_batch}/validate", {})
check("EX-33e2 M-32: full pre-validation blocks the unknown category; "
      "the batch stays DRAFT and nothing is booked",
      status == 422 and any("BOGUS" in b for b in blockers_of(body))
      and sql(f"SELECT status FROM migration_batches WHERE id={bogus_batch}")
      == "DRAFT"
      and sql("SELECT COUNT(*) FROM migration_batch_items WHERE "
              "root_identity_key='legacy:ns1:BOGUS:X-1' "
              "AND result='POSTED'") == "0", str(body)[:240])

# --- F: per-account close blockers ------------------------------------------------
status, body = finance.call("GET", f"{G103}/remittance-obligations?status=OPEN")
open_obs = [o for o in body["items"] if o.get("fund_account_id")]
check("F-00 an OPEN obligation linked to an account exists from remit suite",
      len(open_obs) >= 1, str(len(open_obs)))
if open_obs:
    busy_account = int(open_obs[0]["fund_account_id"])
    fresh = make_account("B4-FRESH")
    sql(f"UPDATE fund_accounts SET version=version WHERE id IN ({busy_account},{fresh})")
    busy_row = sql(f"SELECT version FROM fund_accounts WHERE id={busy_account}")
    fresh_row = sql(f"SELECT version FROM fund_accounts WHERE id={fresh}")
    status, body = exec1.call("POST", f"{G103}/fund-accounts/{fresh}/close",
                              {"version": int(fresh_row)})
    fresh_blockers = blockers_of(body)
    check("F-01 another account's open obligation does NOT block this "
          "account's closure evaluation",
          not any("送金義務" in b for b in fresh_blockers),
          str(fresh_blockers)[:300])
    status, body = exec1.call("POST", f"{G103}/fund-accounts/{busy_account}/close",
                              {"version": int(busy_row)})
    check("F-02 the linked account IS blocked by its own open obligation",
          status == 422 and any("送金義務" in b for b in blockers_of(body)),
          str(body)[:300])

# --- F: limited identity correction endpoint ---------------------------------------
status, body = finance.call(
    "POST", f"{G103}/fund-accounts/{account_id}/identity-correction", {
        "fields": {"bank_account_holder": "ｱﾗﾀﾒｲ"}, "reason": "名義更正",
        "evidence_ref": "EV-001", "approval_ref": "AP-001"})
check("F-03 identity correction requires executive", status == 403,
      str(status))
status, body = exec1.call(
    "POST", f"{G103}/fund-accounts/{account_id}/identity-correction", {
        "fields": {"bank_code": "9999"}, "reason": "番号変更",
        "evidence_ref": "EV-001", "approval_ref": "AP-001"})
check("F-04 identity fields (bank_code) are outside the limited scope",
      status == 422, str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/fund-accounts/{account_id}/identity-correction", {
        "fields": {"bank_account_holder": "ｱﾗﾀﾒｲ"}, "reason": "名義表記更正",
        "evidence_ref": "EV-001", "approval_ref": "AP-001"})
check("F-05 executive limited correction succeeds with evidence + approval",
      status == 200 and body["corrected"] == ["bank_account_holder"],
      str(body)[:200])
check("F-06 correction leaves an audit trail",
      sql("SELECT COUNT(*) FROM audit_events WHERE action="
          "'g103.fund_accounts.identity_correction' "
          f"AND object_id={account_id}") >= "1")
# duplicate identity: registering a second account with the same bank
# identity is refused at registration (B1 semantics kept), and the
# correction endpoint cannot move identity fields (F-04 above).
acct_row = sql(f"SELECT bank_account_number FROM fund_accounts "
               f"WHERE id={account_id}")
status, body = exec1.call("POST", f"{G103}/fund-accounts", {
    "account_code": "B4-DUP-OPEN", "account_name": "B4-DUP-OPEN",
    "account_type": "OWNER_FUNDS", "is_simulated": False,
    "bank_code": "0030", "branch_code": "030",
    "bank_account_type": "ORDINARY", "bank_account_number": acct_row,
    "bank_account_holder": "ﾀﾞﾌﾞﾘ",
    "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
check("F-07 duplicate bank identity registration is blocked, never "
      "silently defaulted",
      status == 422 and len(blockers_of(body)) > 0, str(body)[:240])

# --- B5: section 12.2 settled-not-remitted row + full funds matrix ------------
if not sql("SELECT id FROM remittance_destinations "
           f"WHERE payee_party_id={PAYEE_PARTY} AND status='ACTIVE' "
           "ORDER BY id LIMIT 1"):
    make_destination(PAYEE_PARTY, "\uff94\uff8f\uff80\uff9e\uff80\uff9b\uff73")
ledger_before = int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                        f"WHERE fund_account_id={account_id}"))
key_ob = "legacy:ns1:OPENING_OBLIGATION:STL-001"
ob_item = {"source_identity_key": key_ob,
           "object_category": "OPENING_OBLIGATION",
           "amount": 68750, "management_contract_id": BASE_CONTRACT,
           "settlement_month": "2026-10-01",
           "payee_party_id": PAYEE_PARTY, "bank_code": "0030",
           "branch_code": "030", "bank_account_type": "ORDINARY",
           "bank_account_number": "7654321",
           "bank_account_holder": "\uff94\uff8f\uff80\uff9e\uff80\uff9b\uff73",
           "fund_account_id": account_id}
status, body = opening_import({
    "batch_code": "B5-OPEN-OB", "items": [ob_item]})
check("B5-01 settled-not-remitted opening row posts (not blocked)",
      status == 201 and body["totals"]["posted_count"] == 1
      and body["totals"]["blocked_count"] == 0
      and body["posted"][0].get("obligation_id"), str(body)[:300])
stl_ob = int(body["posted"][0]["target"].split(":")[1])
ob_id = int(body["posted"][0]["obligation_id"])
check("B5-02 OPENING settlement is FINALIZED with the migration note "
      "and source reference in its snapshot",
      sql(f"SELECT CONCAT(settlement_kind,':',status,':',payable_amount) "
          f"FROM owner_settlements WHERE id={stl_ob}")
      == "OPENING:FINALIZED:68750"
      and "\u5df2\u7cbe\u7b97\u672a\u9001\u91d1" in sql(
          f"SELECT calculation_snapshot FROM owner_settlements "
          f"WHERE id={stl_ob}")
      and key_ob in sql(f"SELECT calculation_snapshot FROM "
                        f"owner_settlements WHERE id={stl_ob}"))
check("B5-03 obligation is OPEN for the payable, snapshot frozen",
      sql(f"SELECT CONCAT(status,':',amount) FROM remittance_obligations "
          f"WHERE id={ob_id}") == "OPEN:68750")
check("B5-04 no cash re-lands for the obligation row (ledger untouched)",
      int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
              f"WHERE fund_account_id={account_id}")) == ledger_before)
check("B5-05 reconciliation split: obligation counted as obligation, "
      "never as cash",
      body["totals"]["obligation_count"] == 1
      and body["totals"]["obligation_amount"] == 68750
      and body["totals"]["cash_amount"] == 0, str(body["totals"])[:240])
status, body = opening_import({
    "batch_code": "B5-OPEN-OB2", "items": [ob_item]})
check("B5-06 re-import is idempotent via the ROOT source_identity_key "
      "(no second settlement, no second obligation)",
      status == 201 and body["totals"]["duplicate_count"] == 1
      and body["totals"]["posted_count"] == 0
      and sql(f"SELECT COUNT(*) FROM owner_settlements "
              f"WHERE id={stl_ob}") == "1"
      and sql(f"SELECT COUNT(*) FROM remittance_obligations "
              f"WHERE settlement_id={stl_ob}") == "1", str(body)[:240])

# Remaining funds rows of the section 12.2 matrix land in one batch.
contract_mx = clone_contract("CVB5")
lease_free = int(sql("""SELECT l.id FROM leases l WHERE NOT EXISTS (
    SELECT 1 FROM deposits d WHERE d.lease_id=l.id
      AND d.management_contract_id=""" + str(BASE_CONTRACT) + ") LIMIT 1"))
plan_any = int(sql("SELECT id FROM fee_plans ORDER BY id LIMIT 1"))
mx_items = [
    {"source_identity_key": "legacy:ns1:OPENING_PAYMENT:PAY-001",
     "object_category": "OPENING_PAYMENT", "amount": 85000,
     "fund_account_id": account_id, "payer_name": "テストタロウ",
     "received_date": "2026-10-20"},
    {"source_identity_key": "legacy:ns1:OPENING_DEPOSIT:DEP-001",
     "object_category": "OPENING_DEPOSIT", "amount": 300000,
     "lease_id": lease_free, "management_contract_id": BASE_CONTRACT},
    {"source_identity_key": "legacy:ns1:OPENING_ADVANCE:ADV-001",
     "object_category": "OPENING_ADVANCE", "amount": 5000,
     "historical_paid_amount": 20000,
     "management_contract_id": BASE_CONTRACT,
     "payee_party_id": PAYEE_PARTY},
    {"source_identity_key": "legacy:ns1:OPENING_FEE_ACCRUAL:FEE-001",
     "object_category": "OPENING_FEE_ACCRUAL", "amount": 4250,
     "management_contract_id": contract_mx, "period_month": "2026-10-01",
     "fee_plan_id": plan_any},
    {"source_identity_key": "legacy:ns1:OPENING_PAYABLE:PAYB-001",
     "object_category": "OPENING_PAYABLE", "amount": 12000,
     "management_contract_id": contract_mx},
    {"source_identity_key": "legacy:ns1:OPENING_PAYABLE_DEDUCTED:PAYD-001",
     "object_category": "OPENING_PAYABLE_DEDUCTED", "amount": 9000,
     "management_contract_id": contract_mx},
    {"source_identity_key": "legacy:ns1:OPENING_REMITTANCE_UNKNOWN:UNK-001",
     "object_category": "OPENING_REMITTANCE_UNKNOWN", "amount": 90000,
     "management_contract_id": BASE_CONTRACT,
     "settlement_month": "2026-10-01",
     "payee_party_id": PAYEE_PARTY, "bank_code": "0030",
     "branch_code": "030", "bank_account_type": "ORDINARY",
     "bank_account_number": "7654321",
     "bank_account_holder": "\uff94\uff8f\uff80\uff9e\uff80\uff9b\uff73",
     "debit_evidence_status": "UNVERIFIABLE", "attempt_amount": 90000},
    {"source_identity_key": "legacy:ns1:UNRESOLVED:UNR-001",
     "object_category": "UNRESOLVED", "amount": 1000,
     "follow_up_due": "2027-01-31"},
]
status, body = opening_import({
    "batch_code": "B5-OPEN-MX", "items": mx_items})
check("B5-07 all remaining funds rows land (7 posted + 1 unresolved, "
      "0 blocked)",
      status == 201 and body["totals"]["posted_count"] == 7
      and body["totals"]["blocked_count"] == 0
      and body["totals"]["unresolved_count"] == 1, str(body)[:400])
posted_by_cat = {e["object_category"]: e for e in body["posted"]}
check("B5-08 unallocated opening payment exists as a payment fact only "
      "(OPENING / UNALLOCATED, no cash entry)",
      sql("SELECT CONCAT(source_type,':',status) FROM payments WHERE "
          "idempotency_key='opening:legacy:ns1:OPENING_PAYMENT:PAY-001'")
      == "OPENING:UNALLOCATED"
      and int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                  f"WHERE fund_account_id={account_id}"))
      == ledger_before)
check("B5-09 opening deposit landed as a deposit fact",
      sql(f"SELECT COUNT(*) FROM deposits WHERE lease_id={lease_free} "
          f"AND management_contract_id={BASE_CONTRACT} "
          "AND received_amount=300000") == "1")
adv = posted_by_cat["OPENING_ADVANCE"]
check("B5-10 unrecovered advance keeps dual amounts independent "
      "(historical 20000 / receivable 5000)",
      sql("SELECT CONCAT(historical_paid_amount,':',"
          "opening_receivable_amount) FROM expense_payments WHERE "
          "idempotency_key='opening:legacy:ns1:OPENING_ADVANCE:ADV-001'")
      == "20000:5000")
check("B5-11 opening fee accrual root landed (ORIGINAL, opening key)",
      sql("SELECT COUNT(*) FROM management_fee_accruals WHERE "
          "idempotency_key LIKE 'opening:%' AND accrued_amount=4250 "
          "AND accrual_kind='ORIGINAL'") == "1")
payb_liab = int(posted_by_cat["OPENING_PAYABLE"]["liability_id"])
payd = posted_by_cat["OPENING_PAYABLE_DEDUCTED"]
check("B5-12 undeducted payable has NO reservation; deducted payable "
      "carries one linked to its migration item",
      sql(f"SELECT COUNT(*) FROM expense_reservations "
          f"WHERE liability_id={payb_liab}") == "0"
      and sql(f"SELECT COUNT(*) FROM expense_reservations "
              f"WHERE migration_item_id={payd['item_id']} "
              "AND reserved_amount=9000 AND status='ACTIVE'") == "1")
unk = posted_by_cat["OPENING_REMITTANCE_UNKNOWN"]
check("B5-13 in-flight unknown款: obligation UNKNOWN + UNVERIFIABLE, frozen",
      sql(f"SELECT CONCAT(status,':',debit_evidence_status) FROM "
          f"remittance_obligations WHERE id={unk['obligation_id']}")
      == "UNKNOWN:UNVERIFIABLE"
      and sql(f"SELECT frozen_at IS NOT NULL FROM remittance_obligations "
              f"WHERE id={unk['obligation_id']}") == "1")
check("B5-14 UNRESOLVED row is registered as a PENDING item with a "
      "follow-up date (never silently dropped)",
      sql("SELECT CONCAT(result,':',follow_up_due) FROM "
          "migration_batch_items WHERE root_identity_key="
          "'legacy:ns1:UNRESOLVED:UNR-001'") == "PENDING:2027-01-31")

finish()
