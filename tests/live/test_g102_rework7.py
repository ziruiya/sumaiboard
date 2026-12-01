"""G1-02 rework R8 live tests (GPT round-7 residual 1 P0 item,
M-16-R1-R1-R1-R1-R1-R1: invalidation coverage == evidence coverage).

disposition_evidence() counts a contract's UNALLOCATED payments
across ALL months (no period filter), so a September receipt is
evidence against EVERY month of that contract; the round-7 wiring
invalidated only the receipt month, leaving other months' CONFIRMED
SKIPPED consumable. The migration post fact-side contract resolution
likewise handled ACCRUAL targets only, while TARGET_TABLES supports
PAYMENT / CHARGE / SETTLEMENT and other evidence-bearing types.

Every check is written to be able to FAIL. Runs against the isolated
g102test stack only (environment guard first). Stdlib only.
Exit code = number of failures.
"""
import http.cookiejar
import json
import subprocess
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:120]}")
    return out.stdout.strip()


def guard_environment():
    import os
    deployment_id = os.environ.get("DEPLOYMENT_ID", "")
    assert deployment_id.startswith("sumaiboard-g102"), \
        f"refusing to run outside the isolated test stack: {deployment_id!r}"
    assert sql("SELECT DATABASE()") == "sb_g102"
    print(f"environment guard OK: DEPLOYMENT_ID={deployment_id}, DB=sb_g102")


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


def demo(account_id):
    client = Client()
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def guest():
    client = Client()
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


guard_environment()
exec1 = guest()
manager = demo(2)
finance = demo(3)
ESCROW = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))


def clean_contracts(exclude=()):
    out = []
    raw = sql("SELECT GROUP_CONCAT(id) FROM management_contracts "
              "WHERE status='ACTIVE'")
    for _row in (raw.split(",") if raw else []):
        _c = int(_row)
        if _c in exclude:
            continue
        _s = sql(f"SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id={_c}")
        _l = sql(f"SELECT COUNT(*) FROM fund_ledger_entries WHERE management_contract_id={_c}")
        _d = sql(f"SELECT COUNT(*) FROM contract_month_dispositions WHERE management_contract_id={_c}")
        _e = sql(f"SELECT COUNT(*) FROM expense_items WHERE management_contract_id={_c}")
        _p = sql(f"SELECT COUNT(*) FROM payments WHERE management_contract_id={_c}")
        if _s == "0" and _l == "0" and _d == "0" and _e == "0" and _p == "0":
            out.append(_c)
    return out


def register_confirm(contract_id, month, tag):
    """Register a SKIPPED disposition (finance) and confirm it
    (manager, a different user). Returns the disposition id or 0."""
    status, disp = finance.call(
        "POST", "/api/rental/g102/contract-month-dispositions", {
            "management_contract_id": contract_id, "period_month": month,
            "result": "SKIPPED", "reason": tag})
    if status != 201:
        return 0
    disp_id = int(disp["id"])
    ver = int(sql(f"SELECT version FROM contract_month_dispositions WHERE id={disp_id}"))
    status, body = manager.call(
        "POST", f"/api/rental/g102/contract-month-dispositions/{disp_id}/confirm",
        {"version": ver})
    if status != 200:
        return 0
    state = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_id}")
    return disp_id if state == "CONFIRMED" else 0


def disp_status(disp_id):
    return sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_id}")


def create_payment(contract_id, received_date, key):
    return finance.call("POST", "/api/rental/payments", {
        "received_date": received_date, "amount": 5000,
        "payer_name": "r8 fixture", "payment_source": "OTHER",
        "fund_account_id": ESCROW, "idempotency_key": key,
        "management_contract_id": contract_id})


# ===========================================================================
# R8-16a: cross-month serial counter-example (GPT round 7). One
# contract, TWO months CONFIRMED SKIPPED; one UNALLOCATED payment
# created in the LATER month. The evidence query is contract-wide,
# so BOTH months must be invalidated -- the round-7 per-month wiring
# left the earlier month CONFIRMED (consumable on stale evidence).
# ===========================================================================
PAIRS = [("2026-08-01", "2026-09-01", "2026-09-15"),
         ("2026-09-01", "2026-10-01", "2026-10-15")]
used = []
CA = 0
M1 = M2 = PAYDAY = ""
D1 = D2 = 0
for _c in clean_contracts():
    for _m1, _m2, _payday in PAIRS:
        _d1 = register_confirm(_c, _m1, "r8-16a-m1")
        if not _d1:
            continue
        _d2 = register_confirm(_c, _m2, "r8-16a-m2")
        if not _d2:
            continue
        CA, M1, M2, PAYDAY, D1, D2 = _c, _m1, _m2, _payday, _d1, _d2
        break
    if CA:
        break
    used.append(_c)
check("R8-16a setup: one contract carries CONFIRMED SKIPPED for two "
      "distinct months", CA > 0 and D1 > 0 and D2 > 0,
      f"CA={CA} D1={D1} D2={D2}")
if CA:
    used.append(CA)
    status, body = create_payment(CA, PAYDAY, f"r8-16a-{CA}")
    check("R8-16a the UNALLOCATED payment is created by the API in "
          "the later month", status == 201, f"{status} {body}")
    check("R8-16a later month: CONFIRMED SKIPPED invalidated by the "
          "receipt (as before)", disp_status(D2) == "INVALIDATED",
          disp_status(D2))
    check("R8-16a CROSS-MONTH: the EARLIER month's CONFIRMED SKIPPED "
          "is also invalidated -- the unallocated-payment evidence is "
          "contract-wide, so no consumable CONFIRMED may survive in "
          "any month (M-16-R1-R1-R1-R1-R1-R1)",
          disp_status(D1) == "INVALIDATED", disp_status(D1))

# ===========================================================================
# R8-16c: single-month regression anchor. Only the receipt month has
# a CONFIRMED SKIPPED; the receipt still invalidates exactly it.
# ===========================================================================
CC = 0
DC = 0
for _c in clean_contracts(exclude=tuple(used)):
    _d = register_confirm(_c, "2026-09-01", "r8-16c")
    if _d:
        CC, DC = _c, _d
        break
    used.append(_c)
check("R8-16c setup: single-month CONFIRMED SKIPPED registered",
      CC > 0 and DC > 0, f"CC={CC} DC={DC}")
if CC:
    used.append(CC)
    status, body = create_payment(CC, "2026-09-15", f"r8-16c-{CC}")
    check("R8-16c payment created", status == 201, f"{status} {body}")
    check("R8-16c single-month shape unchanged: the month's CONFIRMED "
          "SKIPPED is invalidated by its own month's receipt",
          disp_status(DC) == "INVALIDATED", disp_status(DC))

# ===========================================================================
# R8-16b: non-ACCRUAL migration fact. A PAYMENT fact landed through
# migration post (the fact row is fixture-inserted with the batch id,
# exactly as the migration suites land facts; the disposition is
# confirmed BEFORE the fact exists) must resolve its contract by the
# item's actual target type and invalidate the CONFIRMED SKIPPED.
# The round-7 resolver handled ACCRUAL only.
# ===========================================================================
CB = 0
DB = 0
for _c in clean_contracts(exclude=tuple(used)):
    for _m in ("2026-08-01", "2026-09-01", "2026-10-01"):
        _d = register_confirm(_c, _m, "r8-16b")
        if _d:
            CB, DB = _c, _d
            break
    if CB:
        break
    used.append(_c)
check("R8-16b setup: CONFIRMED SKIPPED on a clean contract before "
      "any migration fact exists", CB > 0 and DB > 0, f"CB={CB} DB={DB}")
if CB:
    used.append(CB)
    status, batch = finance.call("POST", "/api/rental/g102/migration-batches", {
        "batch_code": "MB-R8", "migration_kind": "INITIAL_ONBOARDING",
        "source_description": "r8 rework migration", "cutoff_date": "2026-11-30",
        "first_open_month": "2026-12-01", "control_totals": {"amount": 1000}})
    check("R8-16b migration batch created", status == 201, f"{status} {batch}")
    batch_id = int(batch["id"]) if status == 201 else 0
    sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
            fund_account_id, payer_name, payment_source, received_date, amount,
            status, source_type, migration_batch_id, idempotency_key,
            created_by, updated_by)
            VALUES (1, 'R8-PAY-1', {CB}, {ESCROW}, 'fixture', 'BANK',
                    '2026-11-15', 1000, 'UNALLOCATED', 'OPENING', {batch_id},
                    'r8-pay-1', 4, 4)""")
    pay_id = int(sql("SELECT id FROM payments WHERE payment_code='R8-PAY-1'"))
    status, body = finance.call(
        "POST", f"/api/rental/g102/migration-batches/{batch_id}/items", {
            "source_system": "LEGACY", "source_namespace": "payments",
            "source_record_key": "P-R8-001", "object_category": "PAYMENT",
            "source_amount": 1000, "target_entity_type": "PAYMENT",
            "target_entity_id": pay_id})
    check("R8-16b PAYMENT item registered against the landed fact",
          status == 201, f"{status} {body}")
    status, body = manager.call(
        "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
        {"action": "validate"})
    check("R8-16b batch validated", status == 200, f"{status} {body}")
    status, body = exec1.call(
        "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
        {"action": "post"})
    check("R8-16b batch posted by executive", status == 200
          and body.get("status") == "POSTED", f"{status} {body}")
    check("R8-16b the posted PAYMENT fact invalidates the contract's "
          "CONFIRMED SKIPPED: migration post resolves contracts by "
          "actual target type, not ACCRUAL only "
          "(M-16-R1-R1-R1-R1-R1-R1)",
          disp_status(DB) == "INVALIDATED", disp_status(DB))

print(f"FAILURES: {len(FAILURES)}")
for name in FAILURES:
    print("FAILED:", name)
sys.exit(len(FAILURES))
