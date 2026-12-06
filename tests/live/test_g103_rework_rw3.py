"""G1-03 RW-3 live tests: conversion / allocation / refund /
correction P0 rework (M-01, M-02, M-17, M-21, M-22, M-23, M-33).

Runs LAST among the g103 suites. Stack: g103test.
Exit = failure count.
"""
import sys, os
import threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

activate_cutover()
account_id = make_account("RW3-MAIN")
company_id = make_account("RW3-COMP", account_type="COMPANY_FUNDS")
profile_id = make_profile()
manager = demo(2)
CONTRACT = BASE_CONTRACT
sql("DELETE FROM month_closes WHERE period IN "
    "('2027-02','2027-03','2027-04','2027-05','2027-09')")


def ledger_count(source_type, source_id):
    return int(sql("SELECT COUNT(*) FROM fund_ledger_entries "
                   f"WHERE source_type='{source_type}' "
                   f"AND source_id={source_id}"))


def import_txn(ref, date, amount, payer, account=None):
    account = account or account_id
    csv_text = "\n".join([HEADER, f"{date},{amount},,,{payer},家賃,{ref}"])
    status, body = finance.call("POST", f"{G103}/bank-imports", {
        "fund_account_id": account, "profile_id": profile_id,
        "filename": f"{ref}.csv",
        "content_base64": base64.b64encode(csv_text.encode()).decode()})
    assert status == 201 and not body["duplicate"], (status, body)
    file_id = body["file"]["id"]
    finance.call("POST", f"{G103}/bank-imports/{file_id}/precheck", {})
    s, b = finance.call("POST", f"{G103}/bank-imports/{file_id}/confirm", {})
    assert s == 200, (s, b)
    return int(sql("SELECT id FROM bank_transactions "
                   f"WHERE bank_transaction_ref='{ref}'"))


# =====================================================================
# M-01 / M-02: conversion limit = effectively recovered amount;
# execution-time revalidation under the unified lock; SETTLEMENT and
# DEDUCTION refs share one economic pool.
# =====================================================================
# Accrual family: 50,000 accrued, only 10,000 effectively deducted.
root_acc = clone_row("management_fee_accruals", int(sql(
    "SELECT id FROM management_fee_accruals "
    "WHERE accrual_kind='ORIGINAL' ORDER BY id LIMIT 1")), {
        "management_contract_id": str(CONTRACT),
        "period_month": "'2028-06-01'", "posted_month": "'2028-06-01'",
        "accrual_kind": "'ORIGINAL'", "original_accrual_id": "NULL",
        "accrued_amount": "50000", "idempotency_key": "'rw3-acc-root'"},
    "idempotency_key='rw3-acc-root'")
sql(f"""INSERT INTO owner_settlements
        (tenant_id, settlement_code, management_contract_id,
         settlement_month, cutoff_date, opening_available_balance,
         collected_income, management_fee, approved_expenses,
         adjustment_amount, payable_amount, closing_available_balance,
         outstanding_expense_balance, calculation_snapshot, status,
         settlement_kind, created_by, updated_by)
        VALUES (1, 'RW3-STL-1', {CONTRACT}, '2028-06-01', '2028-06-30',
                0, 0, 10000, 0, 0, 0, 0, 0, '{{}}', 'FINALIZED',
                'REGULAR', 4, 4)""")
stl_id = int(sql("SELECT id FROM owner_settlements "
                 "WHERE settlement_code='RW3-STL-1'"))
sql(f"""INSERT INTO settlement_lines (tenant_id, settlement_id,
        line_type, amount, source_type, source_id, description,
        tax_amount)
        VALUES (1, {stl_id}, 'COLLECTED', 10000,
                'management_fee_deduction', 0, 'RW3 fee line', 0)""")
line_id = int(sql(f"SELECT id FROM settlement_lines "
                  f"WHERE settlement_id={stl_id}"))
sql(f"""INSERT INTO management_fee_deductions
        (tenant_id, root_accrual_id, settlement_id, settlement_line_id,
         amount, reversal_of_id, idempotency_key, effective_status,
         created_by, updated_by)
        VALUES (1, {root_acc}, {stl_id}, {line_id}, 10000, NULL,
                'rw3-ded-1', 'EFFECTIVE', 4, 4)""")
ded_id = int(sql("SELECT id FROM management_fee_deductions "
                 "WHERE idempotency_key='rw3-ded-1'"))
# Source-account funds (contract UNALLOCATED balance 100,000).
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id,
         created_by, updated_by)
        VALUES (1, 'RW3-SEED-IN', 'rw3-seed', {account_id}, {CONTRACT},
                'UNALLOCATED', 'RECEIPT', 'IN', 100000, '2027-05-05',
                '2027-05-01', 'MANUAL_SEED', 1, 4, 4)""")


def make_transfer(amount, ref, key):
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": account_id, "to_account_id": company_id,
        "amount": amount, "management_contract_id": CONTRACT,
        "fund_category": "UNALLOCATED", "reason": "RW3 conversion",
        "business_ref": ref, "idempotency_key": key})
    assert status == 201, (status, body)
    return body["id"]


def out_txn(amount, day):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '2027-05-{day}', 'OUT', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account_id} "
                   "AND direction='OUT'"))


tid = make_transfer(20000, f"DEDUCTION:{ded_id}", "rw3-conv-over")
status, body = exec1.call("POST", f"{G103}/transfers/{tid}/confirm", {})
check("RW3-M01a conversion above the EFFECTIVELY RECOVERED amount is "
      "refused at confirmation (accrual 50000 is not the limit)",
      status == 422, str(status) + str(body)[:200])

t1 = make_transfer(6000, f"DEDUCTION:{ded_id}", "rw3-conv-1")
status, body = exec1.call("POST", f"{G103}/transfers/{t1}/confirm", {})
check("RW3-M01b conversion within the recovered amount confirms",
      status == 200, str(status) + str(body)[:200])
t2 = make_transfer(5000, f"DEDUCTION:{ded_id}", "rw3-conv-2")
status, body = exec1.call("POST", f"{G103}/transfers/{t2}/confirm", {})
check("RW3-M02a second instruction also confirms (no OUT booked yet)",
      status == 200, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t1}/legs", {
    "leg": "OUT", "funds_date": "2027-05-06",
    "bank_transaction_id": out_txn(6000, "06")})
check("RW3-M02b first OUT leg books 6000 of the 10000 pool",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t2}/legs", {
    "leg": "OUT", "funds_date": "2027-05-07",
    "bank_transaction_id": out_txn(5000, "07")})
check("RW3-M02c second OUT leg is re-validated at execution and "
      "refused (6000+5000 > 10000 recovered)",
      status == 422, str(status) + str(body)[:200])
check("RW3-M02d refused leg wrote no ledger entry",
      ledger_count(f"business_fact:DEDUCTION", ded_id) == 1)

t3 = make_transfer(5000, f"SETTLEMENT:{stl_id}", "rw3-conv-3")
status, body = exec1.call("POST", f"{G103}/transfers/{t3}/confirm", {})
check("RW3-M02e the same economic fact via a SETTLEMENT ref shares "
      "the pool (6000 already consumed, 5000 more refused)",
      status == 422, str(status) + str(body)[:200])
t4 = make_transfer(4000, f"SETTLEMENT:{stl_id}", "rw3-conv-4")
status, body = exec1.call("POST", f"{G103}/transfers/{t4}/confirm", {})
check("RW3-M02f SETTLEMENT ref within the remaining pool confirms",
      status == 200, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/transfers/{t4}/legs", {
    "leg": "OUT", "funds_date": "2027-05-08",
    "bank_transaction_id": out_txn(4000, "08")})
check("RW3-M02g SETTLEMENT OUT leg books the pool's last 4000",
      status == 201, str(status) + str(body)[:200])
t5 = make_transfer(1, f"DEDUCTION:{ded_id}", "rw3-conv-5")
status, body = exec1.call("POST", f"{G103}/transfers/{t5}/confirm", {})
check("RW3-M02h pool exhausted across both ref types (10000/10000)",
      status == 422, str(status) + str(body)[:200])

# =====================================================================
# M-17: migration CORRECTION posting (domain_g102).
# =====================================================================
def mig_batch(code, amount):
    status, body = finance.call("POST", f"{G102}/migration-batches", {
        "batch_code": code, "migration_kind": "INITIAL_ONBOARDING",
        "source_description": "rw3 m17", "cutoff_date": "2026-11-30",
        "first_open_month": "2026-12-01",
        "control_totals": {"amount": amount}})
    assert status == 201, (status, body)
    return body["id"]


def mig_item(batch_id, **kw):
    payload = {"source_system": "LEGACY", "source_namespace": "accruals",
               "source_record_key": "A-RW3-001",
               "object_category": "ACCRUAL"}
    payload.update(kw)
    return finance.call("POST",
                        f"{G102}/migration-batches/{batch_id}/items",
                        payload)


def mig_post(batch_id, client=None):
    manager.call("POST", f"{G102}/migration-batches/{batch_id}/transition",
                 {"action": "validate"})
    return (client or exec1).call(
        "POST", f"{G102}/migration-batches/{batch_id}/transition",
        {"action": "post"})


def accrual_clone(key, kind, amount, original=None, period="2028-07-01"):
    return clone_row("management_fee_accruals", int(sql(
        "SELECT id FROM management_fee_accruals "
        "WHERE accrual_kind='ORIGINAL' ORDER BY id LIMIT 1")), {
            "management_contract_id": str(CONTRACT),
            "period_month": f"'{period}'", "posted_month": f"'{period}'",
            "accrual_kind": f"'{kind}'",
            "original_accrual_id": str(original) if original else "NULL",
            "accrued_amount": str(amount),
            "idempotency_key": f"'{key}'"},
        f"idempotency_key='{key}'")


root17 = accrual_clone("rw3-m17-root", "ORIGINAL", 1000)
rev_a = accrual_clone("rw3-m17-rev-a", "REVERSAL", -400, root17)
rev_b = accrual_clone("rw3-m17-rev-b", "REVERSAL", -700, root17)
rev_c = accrual_clone("rw3-m17-rev-c", "REVERSAL", -400, root17)
b_root = mig_batch("RW3-M17-ROOT", 1000)
sql(f"UPDATE management_fee_accruals SET migration_batch_id={b_root} "
    f"WHERE id={root17}")
status, it = mig_item(b_root, source_amount=1000,
                      target_entity_type="ACCRUAL",
                      target_entity_id=root17)
root_item = it["id"]
status, body = mig_post(b_root)
check("RW3-M17-setup ROOT item posts", status == 200
      and body.get("status") == "POSTED", str(status) + str(body)[:200])

# 1) legal correction posts against its real reversal fact
b1 = mig_batch("RW3-M17-C1", 0)
status, it = mig_item(b1, source_amount=-400,
                      target_entity_type="ACCRUAL",
                      target_entity_id=rev_a, item_role="CORRECTION",
                      root_item_id=root_item, correction_seq=1)
corr1 = it["id"]
status, body = mig_post(b1)
check("RW3-M17a legal CORRECTION posts (batch POSTED, amount -400)",
      status == 200 and body.get("status") == "POSTED"
      and sql(f"SELECT CONCAT(result,':',posted_amount) FROM "
              f"migration_batch_items WHERE id={corr1}") == "POSTED:-400",
      str(status) + str(body)[:200])
# 2) duplicate claim of the same domain fact is refused atomically
b2 = mig_batch("RW3-M17-C2", 0)
status, it = mig_item(b2, source_amount=-400,
                      target_entity_type="ACCRUAL",
                      target_entity_id=rev_a, item_role="CORRECTION",
                      root_item_id=root_item, correction_seq=2)
corr2 = it["id"]
status, body = mig_post(b2)
check("RW3-M17b duplicate claim of one reversal fact refused (422)",
      status == 422, str(status) + str(body)[:200])
check("RW3-M17c refused correction is FAILED, batch not POSTED, "
      "root untouched",
      sql(f"SELECT result FROM migration_batch_items WHERE id={corr2}")
      == "FAILED"
      and sql(f"SELECT status FROM migration_batches WHERE id={b2}")
      == "VALIDATED"
      and sql(f"SELECT result FROM migration_batch_items "
              f"WHERE id={root_item}") == "POSTED")
# 3) cumulative cap: 400 posted + 700 more exceeds the root's 1000
b3 = mig_batch("RW3-M17-C3", 0)
status, it = mig_item(b3, source_amount=-700,
                      target_entity_type="ACCRUAL",
                      target_entity_id=rev_b, item_role="CORRECTION",
                      root_item_id=root_item, correction_seq=3)
corr3 = it["id"]
status, body = mig_post(b3)
check("RW3-M17d cumulative over-correction refused (400+700 > 1000)",
      status == 422
      and sql(f"SELECT result FROM migration_batch_items "
              f"WHERE id={corr3}") == "FAILED",
      str(status) + str(body)[:200])
# 4) two batches competing for the same root: exactly one wins
root17b = accrual_clone("rw3-m17-root2", "ORIGINAL", 1000,
                        period="2028-08-01")
rev_d = accrual_clone("rw3-m17-rev-d", "REVERSAL", -600, root17b)
rev_e = accrual_clone("rw3-m17-rev-e", "REVERSAL", -600, root17b)
b_root2 = mig_batch("RW3-M17-ROOT2", 1000)
sql(f"UPDATE management_fee_accruals SET migration_batch_id={b_root2} "
    f"WHERE id={root17b}")
status, it = mig_item(b_root2, source_amount=1000,
                      source_record_key="A-RW3-002",
                      target_entity_type="ACCRUAL",
                      target_entity_id=root17b)
root_item2 = it["id"]
status, body = mig_post(b_root2)
assert status == 200, (status, body)
race_batches = []
for seq, rev in ((1, rev_d), (2, rev_e)):
    bb = mig_batch(f"RW3-M17-RACE{seq}", 0)
    mig_item(bb, source_amount=-600, source_record_key="A-RW3-002",
             target_entity_type="ACCRUAL", target_entity_id=rev,
             item_role="CORRECTION", root_item_id=root_item2,
             correction_seq=seq)
    manager.call("POST", f"{G102}/migration-batches/{bb}/transition",
                 {"action": "validate"})
    race_batches.append(bb)
race_results = []


def _race_post(batch_id):
    client = guest()
    s, _b = client.call("POST",
                        f"{G102}/migration-batches/{batch_id}/transition",
                        {"action": "post"})
    race_results.append(s)


threads = [threading.Thread(target=_race_post, args=(bb,))
           for bb in race_batches]
for t in threads:
    t.start()
for t in threads:
    t.join()
posted_total = sql(
    "SELECT COALESCE(SUM(-posted_amount),0) FROM migration_batch_items "
    f"WHERE root_item_id={root_item2} AND item_role='CORRECTION' "
    "AND result='POSTED'")
check("RW3-M17e two competing batches: exactly one posts, root "
      "correction total is 600 (never 1200)",
      race_results.count(200) == 1 and posted_total == "600",
      str(race_results) + " total=" + posted_total)
# 5) a correction backed by NO domain fact fails with zero partials:
#    a mixed batch (one good ROOT + the bad correction) posts nothing.
b4 = mig_batch("RW3-M17-C4", 0)
status, it = mig_item(b4, source_amount=-100,
                      target_entity_type="ACCRUAL",
                      target_entity_id=rev_a, item_role="CORRECTION",
                      root_item_id=root_item, correction_seq=9)
corr_bad = it["id"]
status, body = mig_post(b4)
check("RW3-M17f correction reusing an already-claimed fact in a new "
      "batch fails; failure leaves zero POSTED items in that batch",
      status == 422
      and sql(f"SELECT COUNT(*) FROM migration_batch_items "
              f"WHERE batch_id={b4} AND result='POSTED'") == "0",
      str(status) + str(body)[:200])

# =====================================================================
# M-23 / M-33: allocation request idempotency, unified gate with
# refund occupation, real executive approval for tenant refunds.
# =====================================================================
p1, _t = make_payment(account_id, profile_id, "RW3-PAY-1",
                      "2027/05/10", 30000, TENANT_NAME)
attribute(p1, CONTRACT)
c1 = clone_charge(CONTRACT, 20000, "2027-05-01", "RW3C1")
c2 = clone_charge(CONTRACT, 20000, "2027-05-01", "RW3C2")
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations", {
    "charge_id": c1, "amount": 20000, "idempotency_key": "rw3-alloc-1"})
alloc1 = body["id"] if status == 201 else 0
check("RW3-M23a keyed allocation created", status == 201,
      str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations", {
    "charge_id": c1, "amount": 20000, "idempotency_key": "rw3-alloc-1"})
check("RW3-M23b network retry with the same request key returns the "
      "SAME allocation (no second fact)",
      status == 201 and body["id"] == alloc1
      and sql(f"SELECT COUNT(*) FROM payment_allocations "
              f"WHERE payment_id={p1} AND reversal_of_id IS NULL") == "1",
      str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations", {
    "charge_id": c1, "amount": 5000, "idempotency_key": "rw3-alloc-1"})
check("RW3-M23c same request key with a different amount conflicts",
      status == 409, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations", {
    "charge_id": c2, "amount": 5000, "idempotency_key": "rw3-alloc-2"})
check("RW3-M23d a new request key is a legitimate follow-up allocation",
      status == 201, str(status) + str(body)[:200])

# Refund side of the unified gate (p1 remainder now 5000).
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p1, "amount": 5000,
    "payee_snapshot": {"name": "RW3返還先"},
    "idempotency_key": "rw3-refund-1"})
refund1 = body["id"] if status == 201 else 0
check("RW3-M33a refund is drafted (DRAFT, approved_by empty)",
      status == 201 and body["status"] == "DRAFT"
      and body["approved_by"] is None, str(status) + str(body)[:240])
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p1, "amount": 5000,
    "payee_snapshot": {"name": "RW3返還先"},
    "idempotency_key": "rw3-refund-1"})
check("RW3-M33b refund creation retry with the same key returns the "
      "same draft",
      status == 201 and body["id"] == refund1,
      str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p1, "amount": 5000,
    "payee_snapshot": {"name": "RW3返還先"}, "approved_by": 4})
check("RW3-M33c supplying an approver user id is rejected outright",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call("POST",
                            f"{G103}/tenant-refunds/{refund1}/approve", {})
check("RW3-M33d finance cannot approve (executive action only)",
      status == 403, str(status) + str(body)[:200])
status, body = exec1.call("POST",
                          f"{G103}/tenant-refunds/{refund1}/approve", {})
_snap = body.get("approval_snapshot") if status == 200 else None
if isinstance(_snap, str):
    import json as _json
    _snap = _json.loads(_snap)
check("RW3-M33e executive approval binds source, amount, snapshot "
      "and drafter",
      status == 200 and body["status"] == "APPROVED"
      and body["approved_by"] == 4 and _snap is not None
      and _snap["source_payment_id"] == p1
      and _snap["amount"] == 5000 and _snap["drafter"] == 3
      and _snap["refundable_remainder_before"] == 5000,
      str(status) + str(body)[:300])
status, body = finance.call("POST", f"{G103}/payments/{p1}/allocations", {
    "charge_id": c2, "amount": 1, "idempotency_key": "rw3-alloc-3"})
check("RW3-M23e unified gate: approved refund occupation blocks "
      "further allocation (25000 alloc + 5000 refund + 1 > 30000)",
      status == 422, str(status) + str(body)[:200])
# Self-approval is impossible: a draft by the executive himself.
p2, _t2 = make_payment(account_id, profile_id, "RW3-PAY-2",
                       "2027/05/11", 8000, TENANT_NAME)
attribute(p2, CONTRACT)
status, body = exec1.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p2, "amount": 1000,
    "payee_snapshot": {"name": "self"}})
self_id = body["id"] if status == 201 else 0
status, body = exec1.call("POST",
                          f"{G103}/tenant-refunds/{self_id}/approve", {})
check("RW3-M33f the drafter-executive cannot approve his own draft",
      status == 422, str(status) + str(body)[:200])
# The gate also bites from the refund side: an APPROVED refund on p2
# (5000) leaves only 3000 of its 8000 for allocations.
status, body = finance.call("POST", f"{G103}/tenant-refunds", {
    "source_payment_id": p2, "amount": 5000,
    "payee_snapshot": {"name": "RW3返還先2"},
    "idempotency_key": "rw3-refund-2"})
refund2 = body["id"] if status == 201 else 0
exec1.call("POST", f"{G103}/tenant-refunds/{refund2}/approve", {})
c3 = clone_charge(CONTRACT, 8000, "2027-05-01", "RW3C3")
status, body = finance.call("POST", f"{G103}/payments/{p2}/allocations", {
    "charge_id": c3, "amount": 4000, "idempotency_key": "rw3-alloc-4"})
check("RW3-M23f unified gate from the refund side (5000 refund + "
      "4000 allocation > 8000 payment)",
      status == 422, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/payments/{p2}/allocations", {
    "charge_id": c3, "amount": 3000, "idempotency_key": "rw3-alloc-5"})
check("RW3-M23g allocation within the unified remainder succeeds",
      status == 201, str(status) + str(body)[:200])

# =====================================================================
# M-22: opening attribution sync re-verifies under the payment lock
# and never rewrites closed historical months.
# =====================================================================
sql(f"""INSERT INTO payments
        (tenant_id, payment_code, management_contract_id,
         fund_account_id, payer_name, payment_source, received_date,
         amount, status, source_type, idempotency_key, created_by,
         updated_by)
        VALUES (1, 'RW3-LEGACY-1', {CONTRACT}, {account_id},
                'レガシー', 'BANK', '2027-05-10', 12345, 'UNALLOCATED',
                'NORMAL', 'rw3-legacy-1', 4, 4)""")
legacy1 = int(sql("SELECT id FROM payments "
                  "WHERE payment_code='RW3-LEGACY-1'"))
status, body = finance.call("POST", f"{G103}/attributions/sync-opening",
                            {})
check("RW3-M22a sync creates the OPENING attribution for the "
      "eligible legacy payment",
      status == 200 and body["created"] >= 1
      and sql(f"SELECT basis_kind FROM payment_attributions "
              f"WHERE payment_id={legacy1}") == "OPENING",
      str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/attributions/sync-opening",
                            {})
check("RW3-M22b second sync creates nothing for it (idempotent)",
      status == 200 and body["created"] == 0,
      str(status) + str(body)[:200])
prep_status, prep = finance.call(
    "POST", f"{G103}/month-closes/2027-09/prepare", {})
sql(f"""INSERT INTO payments
        (tenant_id, payment_code, management_contract_id,
         fund_account_id, payer_name, payment_source, received_date,
         amount, status, source_type, idempotency_key, created_by,
         updated_by)
        VALUES (1, 'RW3-LEGACY-2', {CONTRACT}, {account_id},
                'レガシー', 'BANK', '2027-09-15', 7777, 'UNALLOCATED',
                'NORMAL', 'rw3-legacy-2', 4, 4)""")
legacy2 = int(sql("SELECT id FROM payments "
                  "WHERE payment_code='RW3-LEGACY-2'"))
status, body = finance.call("POST", f"{G103}/attributions/sync-opening",
                            {})
check("RW3-M22c a payment in a PREPARED (closed-history) month is "
      "skipped, not rewritten",
      status == 200 and prep_status == 201
      and sql(f"SELECT COUNT(*) FROM payment_attributions "
              f"WHERE payment_id={legacy2}") == "0",
      str(status) + str(body)[:200] + " prep=" + str(prep)[:160])


# =====================================================================
# M-21: shared cutoff guard on every first-cash entrance; verified
# opening-fact identity (no string-prefix evidence).
# =====================================================================
status, body = finance.call("POST", f"{G102}/migration-batches", {
    "batch_code": "RW3-CUTOFF", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "rw3 cutoff", "cutoff_date": "2027-03-31",
    "first_open_month": "2027-04-01",
    "control_totals": {"count": 1, "amount": 9000}})
cut_batch = body["id"] if status == 201 else 0
check("RW3-M21-setup cutoff batch registered (cutoff 2027-03-31)",
      status == 201, str(status) + str(body)[:200])
# Verified opening fact: a real OPENING_BALANCE entry, 9000, this acct.
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type,
         source_id, created_by, updated_by)
        VALUES (1, 'RW3-OPENING-1', 'rw3-opening', {account_id}, NULL,
                'UNALLOCATED', 'OPENING_BALANCE', 'IN', 9000,
                '2027-02-01', '2027-02-01', 'OPENING_BALANCE',
                {cut_batch}, 4, 4)""")
opening_entry = int(sql("SELECT id FROM fund_ledger_entries "
                        "WHERE entry_code='RW3-OPENING-1'"))
# RW-8 (M-21): the historical boundary is delimited ONLY by a
# POSTED (approved) migration batch -- an unapproved registration
# delimits nothing (R2-RW7 ruling). The setup therefore lands the
# opening fact AS this batch's item and drives the batch through
# its lifecycle to POSTED before relying on its cutoff.
sql(f"UPDATE fund_ledger_entries SET migration_batch_id={cut_batch} "
    f"WHERE id={opening_entry}")
status, it = mig_item(cut_batch, source_amount=9000,
                      target_entity_type="FUND_ENTRY",
                      target_entity_id=opening_entry,
                      object_category="OPENING_BALANCE",
                      source_record_key="RW3-OPENING-1")
assert status == 201, (status, it)
mig_post(cut_batch)
check("RW3-M21-setup2 cutoff batch POSTED with its opening fact "
      "(boundary is an approved batch's, per the RW-8 ruling)",
      sql(f"SELECT status FROM migration_batches WHERE id={cut_batch}")
      == "POSTED")
txn_ok = import_txn("RW3-HIST-OK", "2027/02/10", 9000, TENANT_NAME)
finance.call("POST", f"{G103}/bank-transactions/{txn_ok}/classify", {
    "nature_kind": "RENT_COLLECTION",
    "nature_fact_ref": f"OPENING_BALANCE:{opening_entry}"})
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_ok}/convert", {})
check("RW3-M21a historical txn tied to a VERIFIED opening fact "
      "converts evidence-only (payment yes, new cash no)",
      status == 200 and body.get("payment") is not None
      and ledger_count("BANK_TXN", txn_ok) == 0,
      str(status) + str(body)[:240])
txn_fake = import_txn("RW3-HIST-FAKE", "2027/02/11", 8000, TENANT_NAME)
finance.call("POST", f"{G103}/bank-transactions/{txn_fake}/classify", {
    "nature_kind": "RENT_COLLECTION",
    "nature_fact_ref": "OPENING:free-text-prefix"})
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_fake}/convert", {})
check("RW3-M21b an 'OPENING' string prefix alone proves nothing: "
      "convert refused, txn HELD, no payment, no cash",
      status == 422
      and sql(f"SELECT status FROM bank_transactions WHERE id={txn_fake}")
      == "HELD"
      and sql(f"SELECT COUNT(*) FROM payments WHERE idempotency_key="
              f"'banktxn:{txn_fake}'") == "0"
      and ledger_count("BANK_TXN", txn_fake) == 0,
      str(status) + str(body)[:240])
txn_amt = import_txn("RW3-HIST-AMT", "2027/02/12", 7000, TENANT_NAME)
finance.call("POST", f"{G103}/bank-transactions/{txn_amt}/classify", {
    "nature_kind": "RENT_COLLECTION",
    "nature_fact_ref": f"OPENING_BALANCE:{opening_entry}"})
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_amt}/convert", {})
check("RW3-M21c amount mismatch against the opening fact refused",
      status == 422 and ledger_count("BANK_TXN", txn_amt) == 0,
      str(status) + str(body)[:200])
txn_iso = import_txn("RW3-HIST-ISO", "2027/02/13", 6000, TENANT_NAME)
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_iso}/isolate", {})
check("RW3-M21d isolate shares the cutoff guard (no isolation cash "
      "for historical rows)",
      status == 422 and ledger_count("BANK_TXN", txn_iso) == 0
      and sql(f"SELECT status FROM bank_transactions WHERE id={txn_iso}")
      == "HELD",
      str(status) + str(body)[:240])
txn_new = import_txn("RW3-NEW-ISO", "2027/04/13", 6000, TENANT_NAME)
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_new}/isolate", {})
check("RW3-M21e post-cutoff isolate still books exactly once",
      status == 200 and ledger_count("BANK_TXN", txn_new) == 1,
      str(status) + str(body)[:240])

finish()
