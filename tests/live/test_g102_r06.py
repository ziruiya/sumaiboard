"""R06 three-month management-fee example, rebuilt for rework R1-H.

M-36: the recovery is built from LEGAL per-root facts — three roots of
4,250; month-2 settlement deducts 3,000 from root 1; month-3 settlement
deducts root 1's remaining 1,250 + root 2's 4,250 + root 3's 4,250 = 9,750.
No root is ever over-deducted. Assertions call the real recalc API and
compare per-root balances plus the cumulative sequence 4,250 -> 5,500 -> 0.
M-37: each unique mechanism is isolated by its own counter-example, and
the default-account race uses a barrier start, asserts the loser's error
is the unique-key violation, and verifies the final database state.
M-39: the suite refuses to run outside the isolated g102 test stack.

Runs inside g102test-app (has pymysql + backend modules).
"""
import http.cookiejar
import json
import os
import sys
import threading
import urllib.request
import urllib.error

sys.path.insert(0, "/app")

DEPLOYMENT_ID = os.environ.get("DEPLOYMENT_ID", "")
assert DEPLOYMENT_ID.startswith("sumaiboard-g102"), \
    f"refusing to run outside the isolated test stack: DEPLOYMENT_ID={DEPLOYMENT_ID!r}"
assert os.environ.get("DB_NAME") == "sb_g102", os.environ.get("DB_NAME")

from backend.main import connect  # noqa: E402

BASE = "http://127.0.0.1:18299"
FAIL = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if not cond else ""))
    if not cond:
        FAIL.append(name)


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", BASE)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(req) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return error.code, {"raw": raw}


finance = Client()
status, _ = finance.call("POST", "/api/auth/demo-login", {"account_id": 3})
assert status == 200

with connect() as db:
    contract = db.execute(
        "SELECT * FROM management_contracts WHERE id=2").fetchone()
    fee_plan_id = contract["fee_plan_id"]

    # Fixture-scoped cleanup (only this suite's own R06 rows).
    db.execute("DELETE FROM management_fee_deductions WHERE tenant_id=1 AND root_accrual_id IN (SELECT id FROM management_fee_accruals WHERE management_contract_id=2 AND LEFT(idempotency_key,4)='r06-')")
    db.execute("DELETE FROM management_fee_accruals WHERE tenant_id=1 AND management_contract_id=2 AND LEFT(idempotency_key,4)='r06-'")
    db.execute("DELETE FROM settlement_lines WHERE tenant_id=1 AND settlement_id IN (SELECT id FROM owner_settlements WHERE LEFT(settlement_code, 4) = 'R06-')")
    db.execute("DELETE FROM owner_settlements WHERE tenant_id=1 AND LEFT(settlement_code, 4) = 'R06-'")
    db.commit()

    months = ["2026-08-01", "2026-09-01", "2026-10-01"]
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
               VALUES (1, 2, ?, ?, 'MANAGEMENT_FEE', 'ORIGINAL', 'CASH_COLLECTED',
                       85000, '{}', 1, ?, 1, 0.05, 0.1, 0, '[]', 'FLOOR', 0,
                       4250, 0, ?, 'ACCRUED', 4, 4)""",
            (month, month, fee_plan_id, f"r06-acc-{month}"))
        accrual_ids[month] = cur.lastrowid
    db.commit()

    # Settlements for months 2 and 3 with per-root legal deductions.
    plan = [
        ("2026-09-01", [("2026-08-01", 3000)]),
        ("2026-10-01", [("2026-08-01", 1250), ("2026-09-01", 4250),
                        ("2026-10-01", 4250)]),
    ]
    for month, deductions in plan:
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
        for root_month, amount in deductions:
            cur = db.execute(
                """INSERT INTO settlement_lines
                   (tenant_id, settlement_id, line_type, source_type, source_id,
                    description, amount, tax_amount, created_by, updated_by)
                   VALUES (1, ?, 'MANAGEMENT_FEE', 'fee_plan', ?, 'R06', ?, 0, 4, 4)""",
                (settlement_id, fee_plan_id, -amount))
            line_id = cur.lastrowid
            db.execute(
                """INSERT INTO management_fee_deductions
                   (tenant_id, root_accrual_id, settlement_id, settlement_line_id,
                    amount, idempotency_key, effective_status, created_by, updated_by)
                   VALUES (1, ?, ?, ?, ?, ?, 'EFFECTIVE', 4, 4)""",
                (accrual_ids[root_month], settlement_id, line_id, amount,
                 f"r06-ded-{month}-{root_month}"))
    db.commit()

# Real endpoint assertions: per-root balances and the cumulative sequence.
expected_b = {"2026-08-01": 4250, "2026-09-01": 4250, "2026-10-01": 0}
expected_cumulative = {"2026-08-01": 4250, "2026-09-01": 5500, "2026-10-01": 0}
for month in months:
    status, body = finance.call(
        "GET", f"/api/rental/g102/recalc/management-fee"
               f"?management_contract_id=2&month={month}")
    check(f"R06 endpoint {month} responds", status == 200, str(body)[:160])
    if status != 200:
        continue
    roots = {root["root_accrual_id"]: root for root in body["roots"]}
    own = roots[accrual_ids[month]]
    check(f"R06 root A {month} = 4250", own["A_accrued"] == 4250, str(own))
    check(f"R06 root balance {month} = {expected_b[month]} (never negative)",
          own["B_balance"] == expected_b[month]
          and all(r["B_balance"] >= 0 for r in body["roots"]),
          str(body["roots"])[:240])
    check(f"R06 cumulative {month} = {expected_cumulative[month]}",
          body["B_balance"] == expected_cumulative[month],
          f"got {body['B_balance']}")

# M-37a: idempotency_key uniqueness isolated (different root: other contract).
with connect() as db:
    other = db.execute(
        "SELECT fee_plan_id FROM management_contracts WHERE id=3").fetchone()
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
               VALUES (1, 3, '2026-08-01', '2026-08-01', 'MANAGEMENT_FEE',
                       'ORIGINAL', 'CASH_COLLECTED', 85000, '{}', 1, ?, 1,
                       0.05, 0.1, 0, '[]', 'FLOOR', 0, 4250, 0,
                       'r06-acc-2026-08-01', 'ACCRUED', 4, 4)""",
            (other["fee_plan_id"],))
        db.commit()
        check("M-37 idempotency_key unique alone", False, "insert succeeded")
    except Exception as error:
        db.execute("ROLLBACK")
        check("M-37 idempotency_key unique alone", "1062" in str(error),
              str(error)[:120])

# M-37b: root_key uniqueness isolated (fresh idempotency key, same root).
with connect() as db:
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
                       'ORIGINAL', 'CASH_COLLECTED', 85000, '{}', 1, ?, 1,
                       0.05, 0.1, 0, '[]', 'FLOOR', 0, 4250, 0,
                       'r06-acc-dup-root', 'ACCRUED', 4, 4)""",
            (fee_plan_id,))
        db.commit()
        check("M-37 root_key unique alone", False, "insert succeeded")
    except Exception as error:
        db.execute("ROLLBACK")
        check("M-37 root_key unique alone", "1062" in str(error), str(error)[:120])

# M-37c: effective_key uniqueness isolated (fresh idempotency key).
with connect() as db:
    row = db.execute(
        """SELECT settlement_id, settlement_line_id, root_accrual_id
           FROM management_fee_deductions WHERE tenant_id=1
           AND idempotency_key='r06-ded-2026-09-01-2026-08-01'""").fetchone()
    try:
        db.execute(
            """INSERT INTO management_fee_deductions
               (tenant_id, root_accrual_id, settlement_id, settlement_line_id,
                amount, idempotency_key, effective_status, created_by, updated_by)
               VALUES (1, ?, ?, ?, 100, 'r06-ded-dup-effective', 'EFFECTIVE', 4, 4)""",
            (row["root_accrual_id"], row["settlement_id"], row["settlement_line_id"]))
        db.commit()
        check("M-37 effective_key unique alone", False, "insert succeeded")
    except Exception as error:
        db.execute("ROLLBACK")
        check("M-37 effective_key unique alone", "1062" in str(error),
              str(error)[:120])

# M-37d: default-account race with a synchronized start.
barrier = threading.Barrier(2)


def race_default(results, idx, account_id):
    # Deadlock (1213) is a legitimate transient outcome of two writers
    # racing on one unique index; real clients retry it, and the retry
    # then deterministically meets the unique-key violation (1062).
    barrier.wait(timeout=10)
    last = None
    for _attempt in range(5):
        try:
            with connect() as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                db.execute(
                    "UPDATE fund_accounts SET is_default_collect=1 WHERE tenant_id=1 AND id=?",
                    (account_id,))
                db.commit()
            results[idx] = "ok"
            return
        except Exception as error:
            last = error
            if "1213" not in str(error) and "1205" not in str(error):
                break
    results[idx] = f"err:{str(last)[:80]}"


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
    losers = [r for r in results if r and r.startswith("err:")]
    check("concurrent default-collect: exactly one winner", winners == 1,
          str(results))
    check("concurrent default-collect: loser failed on the unique key",
          len(losers) == 1 and "1062" in losers[0], str(results))
    with connect() as db:
        final = db.execute(
            """SELECT COUNT(*) AS n FROM fund_accounts WHERE tenant_id=1
               AND account_type='OWNER_FUNDS' AND is_default_collect=1"""
        ).fetchone()["n"]
        db.execute("UPDATE fund_accounts SET is_default_collect=0 WHERE tenant_id=1")
        db.commit()
    check("concurrent default-collect: final state has exactly one default",
          final == 1, str(final))

print("FAILURES:", FAIL)
sys.exit(1 if FAIL else 0)
