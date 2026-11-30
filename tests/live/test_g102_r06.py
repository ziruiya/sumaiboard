"""R06 three-month management-fee example + partial-unique concurrency.

Runs inside g102test-app (has pymysql + backend modules). R06 anchor:
accruals 4,250 x 3 months; EFFECTIVE deductions 0 / 3,000 / 9,750;
cumulative balance 4,250 -> 5,500 -> 0.
"""
import json
import subprocess
import sys
import threading
import urllib.request
import urllib.error
import http.cookiejar

sys.path.insert(0, "/app")
from backend.main import connect  # noqa: E402

FAIL = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if not cond else ""))
    if not cond:
        FAIL.append(name)


with connect() as db:
    contract = db.execute(
        "SELECT * FROM management_contracts WHERE id=2").fetchone()
    fee_plan_id = contract["fee_plan_id"]

    # Clean any prior fixture for contract 2 fee family.
    db.execute("DELETE FROM management_fee_deductions WHERE tenant_id=1 AND root_accrual_id IN (SELECT id FROM management_fee_accruals WHERE management_contract_id=2)")
    db.execute("DELETE FROM management_fee_accruals WHERE tenant_id=1 AND management_contract_id=2")
    db.execute("DELETE FROM settlement_lines WHERE tenant_id=1 AND settlement_id IN (SELECT id FROM owner_settlements WHERE LEFT(settlement_code, 4) = 'R06-')")
    db.execute("DELETE FROM owner_settlements WHERE tenant_id=1 AND LEFT(settlement_code, 4) = 'R06-'")
    db.commit()

    months = ["2026-08-01", "2026-09-01", "2026-10-01"]
    deductions = {"2026-08-01": 0, "2026-09-01": 3000, "2026-10-01": 9750}
    accrual_ids = {}
    for month in months:
        cur = db.execute(
            """INSERT INTO management_fee_accruals
               (tenant_id, management_contract_id, period_month, posted_month,
                fee_item, accrual_kind, basis_type, basis_amount, basis_detail,
                contract_terms_version, fee_plan_id, fee_plan_version,
                rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
                included_charge_types_snapshot, rounding_snapshot,
                minimum_fee_snapshot, accrued_amount, tax_amount,
                idempotency_key, status, created_by, updated_by)
               VALUES (1, 2, ?, ?, 'MANAGEMENT_FEE', 'ORIGINAL', 'COLLECTED', 85000,
                       '{}', 1, ?, 1, 0.05, 0.1, 0, '[]', 'FLOOR', 0, 4250, 0,
                       ?, 'ACCRUED', 4, 4)""",
            (month, month, fee_plan_id, f"r06-acc-{month}"))
        accrual_ids[month] = cur.lastrowid
    db.commit()

    # Settlements + fee lines per month (deduction FK targets).
    for month in months:
        amount = deductions[month]
        if amount == 0:
            continue
        cur = db.execute(
            """INSERT INTO owner_settlements
               (tenant_id, settlement_code, management_contract_id,
                settlement_month, cutoff_date, collected_income, management_fee,
                approved_expenses, adjustment_amount, payable_amount,
                opening_available_balance, closing_available_balance,
                outstanding_expense_balance,
                calculation_snapshot, status, settlement_kind, created_by, updated_by)
               VALUES (1, ?, 2, ?, ?, 85000, 4250, 0, 0, 0, 0, 0, 0, '{}',
                       'FINALIZED', 'REGULAR', 4, 4)""",
            (f"R06-{month}", month, month))
        settlement_id = cur.lastrowid
        cur = db.execute(
            """INSERT INTO settlement_lines
               (tenant_id, settlement_id, line_type, source_type, source_id,
                description, amount, tax_amount, created_by, updated_by)
               VALUES (1, ?, 'MANAGEMENT_FEE', 'fee_plan', ?, 'R06', -4250, 0, 4, 4)""",
            (settlement_id, fee_plan_id))
        line_id = cur.lastrowid
        db.execute(
            """INSERT INTO management_fee_deductions
               (tenant_id, root_accrual_id, settlement_id, settlement_line_id,
                amount, idempotency_key, effective_status, created_by, updated_by)
               VALUES (1, ?, ?, ?, ?, ?, 'EFFECTIVE', 4, 4)""",
            (accrual_ids[month], settlement_id, line_id, amount,
             f"r06-ded-{month}"))
    db.commit()

    # Per-month recalc via the same SQL the endpoint uses, then cumulative.
    cumulative = 0
    expected = {"2026-08-01": 4250, "2026-09-01": 5500, "2026-10-01": 0}
    for month in months:
        a = db.execute(
            """SELECT COALESCE(SUM(accrued_amount),0) AS a FROM
               management_fee_accruals WHERE tenant_id=1 AND
               management_contract_id=2 AND period_month=? AND status<>'CANCELLED'""",
            (month,)).fetchone()["a"]
        r = db.execute(
            """SELECT COALESCE(SUM(d.amount),0) AS r FROM management_fee_deductions d
               JOIN management_fee_accruals ac ON ac.tenant_id=d.tenant_id
               AND ac.id=d.root_accrual_id WHERE d.tenant_id=1 AND
               ac.management_contract_id=2 AND ac.period_month=? AND
               d.effective_status='EFFECTIVE'""", (month,)).fetchone()["r"]
        cumulative += int(a) - int(r)
        check(f"R06 cumulative {month}", cumulative == expected[month],
              f"got {cumulative}")

    # Idempotency: re-inserting the same accrual idempotency_key must fail.
    try:
        db.execute(
            """INSERT INTO management_fee_accruals
               (tenant_id, management_contract_id, period_month, posted_month,
                fee_item, accrual_kind, basis_type, basis_amount, basis_detail,
                contract_terms_version, fee_plan_id, fee_plan_version,
                rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
                included_charge_types_snapshot, rounding_snapshot,
                minimum_fee_snapshot, accrued_amount, tax_amount,
                idempotency_key, status, created_by, updated_by)
               VALUES (1, 2, '2026-08-01', '2026-08-01', 'MANAGEMENT_FEE',
                       'ORIGINAL', 'COLLECTED', 85000, '{}', 1, ?, 1, 0.05, 0.1,
                       0, '[]', 'FLOOR', 0, 4250, 0, 'r06-acc-2026-08-01',
                       'ACCRUED', 4, 4)""", (fee_plan_id,))
        db.commit()
        check("R06 duplicate accrual root blocked", False, "insert succeeded")
    except Exception as error:
        db.execute("ROLLBACK")
        check("R06 duplicate accrual root blocked", "1062" in str(error), str(error)[:100])

    # effective_key: a second EFFECTIVE positive deduction for the same
    # (settlement_line, root) must fail.
    row = db.execute(
        """SELECT settlement_id, settlement_line_id, root_accrual_id
           FROM management_fee_deductions WHERE tenant_id=1
           AND idempotency_key='r06-ded-2026-09-01'""").fetchone()
    try:
        db.execute(
            """INSERT INTO management_fee_deductions
               (tenant_id, root_accrual_id, settlement_id, settlement_line_id,
                amount, idempotency_key, effective_status, created_by, updated_by)
               VALUES (1, ?, ?, ?, 100, 'r06-ded-dup', 'EFFECTIVE', 4, 4)""",
            (row["root_accrual_id"], row["settlement_id"], row["settlement_line_id"]))
        db.commit()
        check("DM effective_key uniqueness", False, "insert succeeded")
    except Exception as error:
        db.execute("ROLLBACK")
        check("DM effective_key uniqueness", "1062" in str(error), str(error)[:100])

# --- concurrency: default-collect generated unique -------------------------
def race_default(results, idx, account_id):
    try:
        with connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            db.execute(
                "UPDATE fund_accounts SET is_default_collect=1 WHERE tenant_id=1 AND id=?",
                (account_id,))
            db.commit()
        results[idx] = "ok"
    except Exception as error:
        results[idx] = f"err:{str(error)[:60]}"


with connect() as db:
    ids = [r["id"] for r in db.execute(
        "SELECT id FROM fund_accounts WHERE tenant_id=1 AND account_type='OWNER_FUNDS' "
        "AND status='ACTIVE' AND is_default_collect=0 ORDER BY id LIMIT 2").fetchall()]
    db.execute("UPDATE fund_accounts SET is_default_collect=0 WHERE tenant_id=1")
    db.commit()
check("race fixtures", len(ids) == 2, str(ids))
if len(ids) == 2:
    results = [None, None]
    threads = [threading.Thread(target=race_default, args=(results, i, ids[i]))
               for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = sum(1 for r in results if r == "ok")
    check("concurrent default-collect: exactly one winner", winners == 1,
          str(results))
    with connect() as db:
        db.execute("UPDATE fund_accounts SET is_default_collect=0 WHERE tenant_id=1")
        db.commit()

print("FAILURES:", FAIL)
sys.exit(1 if FAIL else 0)
