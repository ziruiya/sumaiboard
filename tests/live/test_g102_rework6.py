"""G1-02 rework R7 live tests (GPT round-6 residual 3 P0 items,
-R1-R1-R1-R1-R1: M-01 half-open terms interval, M-06 conservative
whitelist, M-16 fact-side SKIPPED trigger + real commit race).

Every check is written to be able to FAIL; the detail string names the
target fault each assertion distinguishes. Runs against the isolated
g102test stack only (environment guard first). Stdlib only.
Exit code = number of failures.
"""
import http.cookiejar
import json
import subprocess
import sys
import threading
import time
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


def detail(body):
    return str(body.get("detail", "")) if isinstance(body, dict) else ""


guard_environment()
exec1 = guest()
manager = demo(2)
finance = demo(3)
CID = 2


def clean_contracts(exclude=()):
    out = []
    for _row in sql("SELECT GROUP_CONCAT(id) FROM management_contracts "
                    "WHERE status='ACTIVE'").split(","):
        _c = int(_row)
        if _c == CID or _c in exclude:
            continue
        _s = sql(f"SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id={_c}")
        _l = sql(f"SELECT COUNT(*) FROM fund_ledger_entries WHERE management_contract_id={_c}")
        _d = sql(f"SELECT COUNT(*) FROM contract_month_dispositions WHERE management_contract_id={_c}")
        _e = sql(f"SELECT COUNT(*) FROM expense_items WHERE management_contract_id={_c}")
        if _s == "0" and _l == "0" and _d == "0" and _e == "0":
            out.append(_c)
    return out


def fresh_unit_contract(exclude=()):
    """A clean contract whose (already-mapped) unit is LEGACY_SINGLE
    with NO ownership share rows at all -- the T13a first-registration
    shape."""
    for _c in clean_contracts(exclude):
        _u = sql(f"""SELECT unit_id FROM management_contract_units
                     WHERE management_contract_id={_c}
                     ORDER BY unit_id LIMIT 1""")
        if not _u:
            continue
        _u = int(_u)
        _rows = sql(f"SELECT COUNT(*) FROM ownership_shares WHERE unit_id={_u}")
        _mode = sql(f"SELECT share_mode FROM units WHERE id={_u}")
        if _rows == "0" and _mode == "LEGACY_SINGLE":
            return _c, _u
    return 0, 0


def contract_unit(contract_id, month_from, month_to):
    unit = sql(f"""SELECT unit_id FROM management_contract_units
                   WHERE management_contract_id={contract_id}
                   ORDER BY unit_id LIMIT 1""")
    if unit:
        return int(unit)
    sql(f"""INSERT INTO management_contract_units (tenant_id,
              management_contract_id, unit_id, valid_from, valid_to,
              created_by, updated_by)
            VALUES (1, {contract_id}, 1, '{month_from}', '{month_to}', 4, 4)""")
    return 1


def finalize_settlement(contract_id, month_label):
    status, body = finance.call("POST", "/api/rental/settlements/generate", {
        "management_contract_id": contract_id, "settlement_month": month_label})
    if status != 201:
        return 0, f"generate {status} {body}"
    sid = int(body["id"])
    ver = int(sql(f"SELECT version FROM owner_settlements WHERE id={sid}"))
    s, b = finance.call("POST", f"/api/rental/settlements/{sid}/submit",
                        {"version": ver})
    if s in (200, 201):
        ver = b["version"]
    s, b = exec1.call("POST", f"/api/rental/settlements/{sid}/approve",
                      {"version": ver})
    if s in (200, 201):
        ver = b["version"]
    s, b = finance.call("POST", f"/api/rental/settlements/{sid}/finalize",
                        {"version": ver})
    state = sql(f"SELECT status FROM owner_settlements WHERE id={sid}")
    return (sid if state == "FINALIZED" else 0), f"finalize {s} state={state}"


# ===========================================================================
# M-01: terms versions are HALF-OPEN [effective_from, effective_to).
# Service period 2029-03-01..03-31 (lease 1). A version ending
# 2029-03-31 covers only up to 03-30 -> the whole run must refuse with
# zero writes (the old code added +1 day and accepted it). A version
# ending 2029-04-01 covers the whole period -> generation succeeds.
# ===========================================================================
sql("""UPDATE lease_terms_versions SET effective_to='2029-03-31'
       WHERE contract_id=1 AND terms_version=1""")
charges_mid = sql("SELECT COUNT(*) FROM rent_charges")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2029-03"})
check("R7-01a version [2029-03-01, 2029-03-31) covers only up to "
      "03-30 of the 03-01..03-31 service period: the run is refused "
      "(half-open end is effective_to itself, M-01)",
      status == 422 and "一部しか覆っていない" in detail(body),
      f"{status} {body}")
check("R7-01b the one-day-short refusal wrote zero charges",
      sql("SELECT COUNT(*) FROM rent_charges") == charges_mid, charges_mid)
sql("""UPDATE lease_terms_versions SET effective_to='2029-04-01'
       WHERE contract_id=1 AND terms_version=1""")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2029-03"})
check("R7-01c legal control: version [2029-03-01, 2029-04-01) covers "
      "the whole service period: generation succeeds (M-01)",
      status == 200, f"{status} {body}")
sql("""UPDATE lease_terms_versions SET effective_to=NULL
       WHERE contract_id=1 AND terms_version=1""")

# ===========================================================================
# M-06: conservative whitelist. Over a FINALIZED month, ONLY a
# LEGACY_SINGLE unit's FIRST explicit registration (no existing share
# rows) naming the mirror holder alone at 100% is allowed. Everything
# else -- changing the holder, re-registering the same composition
# over existing rows, or an EXPLICIT-mode blank cover relying on the
# mirror fallback -- is refused, and refused writes change nothing.
# ===========================================================================
C7, U7 = fresh_unit_contract()
check("R7-06a T13a shape found: LEGACY_SINGLE unit with no share rows "
      "on a clean contract (M-06 setup)", C7 > 0 and U7 > 0,
      f"C7={C7} U7={U7}")
mirror7 = int(sql(f"SELECT owner_party_id FROM units WHERE id={U7}")) if U7 else 0
other7 = 3 if mirror7 != 3 else 2
sid7, msg7 = finalize_settlement(C7, "2029-08") if C7 else (0, "no contract")
check("R7-06b the future month's settlement FINALIZED before any "
      "share registration (setup)", sid7 > 0, msg7)
status, body = manager.call("PUT", f"/api/rental/g102/units/{U7}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": mirror7, "numerator": 1, "denominator": 1}]})
check("R7-06c WHITELIST: LEGACY_SINGLE first registration naming the "
      "mirror holder alone at 100% over a FINALIZED month is allowed "
      "(T13a regression, M-06)", status == 200, f"{status} {body}")


def share_state(unit_id):
    return sql(f"""SELECT GROUP_CONCAT(CONCAT(id, ':', party_id, ':',
                  share_numerator, '/', share_denominator, ':',
                  IFNULL(valid_from, 'NULL'), ':', IFNULL(valid_to, 'NULL'),
                  ':', version, ':', updated_at) ORDER BY id SEPARATOR '|')
                  FROM ownership_shares WHERE unit_id={unit_id}""")


rows7 = share_state(U7) if U7 else ""
status, body = manager.call("PUT", f"/api/rental/g102/units/{U7}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "TRANSFER",
    "shares": [{"party_id": other7, "numerator": 1, "denominator": 1}]})
check("R7-06d SERIAL counter-example (R6-06d shape): changing the "
      "holder over the FINALIZED month is refused (M-06)",
      status == 422 and "確定済み精算" in detail(body), f"{status} {body}")
status, body = manager.call("PUT", f"/api/rental/g102/units/{U7}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "TRANSFER",
    "shares": [{"party_id": mirror7, "numerator": 1, "denominator": 1}]})
check("R7-06e re-registering the SAME composition over EXISTING share "
      "rows in a FINALIZED period is refused: the whitelist covers "
      "first registration only, and consumed share rows are never "
      "rewritten (M-06)",
      status == 422 and "確定済み精算" in detail(body), f"{status} {body}")
check("R7-06f both refusals left the share rows byte-identical "
      "(content, version and updated_at unchanged)",
      share_state(U7) == rows7 and rows7 != "",
      f"before={rows7} after={share_state(U7)}")

# EXPLICIT-mode blank cover: a unit already in EXPLICIT mode, with NO
# share rows overlapping the FINALIZED period (the old sampling check
# fell back to the mirror holder and allowed naming the mirror). The
# whitelist requires LEGACY_SINGLE, so this must now be refused.
C7b, U7b = fresh_unit_contract(exclude=(C7,))
check("R7-06g second fresh unit found for the EXPLICIT blank-cover "
      "case (setup)", C7b > 0 and U7b > 0, f"C7b={C7b} U7b={U7b}")
mirror7b = int(sql(f"SELECT owner_party_id FROM units WHERE id={U7b}")) if U7b else 0
sid7b, msg7b = finalize_settlement(C7b, "2029-08") if C7b else (0, "no contract")
check("R7-06h second future settlement FINALIZED (setup)",
      sid7b > 0, msg7b)
status, body = manager.call("PUT", f"/api/rental/g102/units/{U7b}/shares", {
    "valid_from": "2030-01-01", "valid_to": "2030-02-01",
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": mirror7b, "numerator": 1, "denominator": 1}]})
check("R7-06i an unrelated future registration flips the unit to "
      "EXPLICIT mode (setup)", status == 200
      and sql(f"SELECT share_mode FROM units WHERE id={U7b}") == "EXPLICIT",
      f"{status} {body}")
overlap7b = sql(f"""SELECT COUNT(*) FROM ownership_shares WHERE unit_id={U7b}
                    AND valid_from < '2029-09-01'
                    AND (valid_to IS NULL OR valid_to > '2029-08-01')""")
check("R7-06j blank cover shape confirmed: no share rows overlap the "
      "FINALIZED period (setup)", overlap7b == "0", overlap7b)
status, body = manager.call("PUT", f"/api/rental/g102/units/{U7b}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": mirror7b, "numerator": 1, "denominator": 1}]})
check("R7-06k EXPLICIT-mode blank cover naming the mirror holder over "
      "a FINALIZED period is REFUSED: the mirror fallback is not "
      "equivalence proof outside the LEGACY_SINGLE whitelist (M-06)",
      status == 422 and "確定済み精算" in detail(body), f"{status} {body}")

# ===========================================================================
# M-16: REAL commit race, no pre-inserted facts. The fact (an owner
# settlement) is created by the API itself during the race.
# Order B (fact commits first, confirmation afterwards): the
# confirmation must see the fact.
# Order A (confirmation started first while the contract row lock is
# held by a third transaction; the fact write queues behind the same
# lock): whichever acquires the lock first, the end state must not
# leave a consumable CONFIRMED SKIPPED.
# ===========================================================================
def register_disp(contract_id, month, tag):
    status, disp = finance.call(
        "POST", "/api/rental/g102/contract-month-dispositions", {
            "management_contract_id": contract_id, "period_month": month,
            "result": "SKIPPED", "reason": tag})
    return (disp["id"] if status == 201 else 0), status, disp


# ---- Order B: fact first
CB16_list = clean_contracts(exclude=(C7, C7b))
CB16 = CB16_list[0] if CB16_list else 0
check("R7-16a clean contract found for order B (setup)", CB16 > 0,
      f"CB16={CB16}")
if CB16:
    contract_unit(CB16, "2029-11-01", "2029-12-01")
disp_b, st_b, dispbody_b = register_disp(CB16, "2029-11-01", "r7-m16-b") \
    if CB16 else (0, 0, {})
check("R7-16b disposition registered on the empty month (setup)",
      st_b == 201, f"{st_b} {dispbody_b}")
status, body = finance.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": CB16, "settlement_month": "2029-11"})
check("R7-16c the fact (settlement) is created by the API and "
      "commits BEFORE the confirmation starts (order B setup)",
      status == 201, f"{status} {body}")
if disp_b:
    ver_b = int(sql(f"SELECT version FROM contract_month_dispositions WHERE id={disp_b}"))
    status, body = manager.call(
        "POST", f"/api/rental/g102/contract-month-dispositions/{disp_b}/confirm",
        {"version": ver_b})
    check("R7-16d order B: the confirmation SEES the committed fact "
          "and is refused (M-16)", status == 422, f"{status} {body}")
    dstate_b = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_b}")
    check("R7-16e order B end state: disposition INVALIDATED, no "
          "consumable CONFIRMED SKIPPED (M-16)",
          dstate_b == "INVALIDATED", dstate_b)

# ---- Order A: confirmation first, fact write delayed behind a held
# contract lock, then released so the two race for the same lock.
CA16_list = clean_contracts(exclude=(C7, C7b, CB16))
CA16 = CA16_list[0] if CA16_list else 0
check("R7-16f clean contract found for order A (setup)", CA16 > 0,
      f"CA16={CA16}")
if CA16:
    contract_unit(CA16, "2029-10-01", "2029-11-01")
disp_a, st_a, dispbody_a = register_disp(CA16, "2029-10-01", "r7-m16-a") \
    if CA16 else (0, 0, {})
check("R7-16g disposition registered on the empty month (setup)",
      st_a == 201, f"{st_a} {dispbody_a}")
if disp_a:
    ver_a = int(sql(f"SELECT version FROM contract_month_dispositions WHERE id={disp_a}"))
    race = {}

    def hold_lock():
        subprocess.run(
            ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
             "-pg102test-password", "sb_g102", "-e",
             f"BEGIN; SELECT id FROM management_contracts WHERE id={CA16} "
             f"FOR UPDATE; SELECT SLEEP(6); COMMIT;"],
            capture_output=True, text=True)

    def race_confirm():
        client = demo(2)
        race["confirm"] = client.call(
            "POST", f"/api/rental/g102/contract-month-dispositions/{disp_a}/confirm",
            {"version": ver_a})

    def race_fact():
        client = demo(3)
        race["fact"] = client.call("POST", "/api/rental/settlements/generate", {
            "management_contract_id": CA16, "settlement_month": "2029-10"})

    t_hold = threading.Thread(target=hold_lock)
    t_hold.start()
    time.sleep(2)  # the third transaction now holds the contract lock
    t_conf = threading.Thread(target=race_confirm)
    t_fact = threading.Thread(target=race_fact)
    t_conf.start()
    t_fact.start()
    t_conf.join(90)
    t_fact.join(90)
    t_hold.join(90)
    check("R7-16h order A race produced definite outcomes "
          f"(fact={race.get('fact', (None,))[0]}, "
          f"confirm={race.get('confirm', (None,))[0]})",
          race.get("fact", (0,))[0] == 201
          and race.get("confirm", (0,))[0] in (200, 422),
          f"fact={race.get('fact')} confirm={race.get('confirm')}")
    dstate_a = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_a}")
    sstate_a = sql(f"""SELECT status FROM owner_settlements
                       WHERE management_contract_id={CA16}
                         AND settlement_month='2029-10-01'""")
    check("R7-16i order A INVARIANT: the fact landed (settlement "
          "exists) and NO consumable CONFIRMED SKIPPED survives -- "
          "the disposition is INVALIDATED in either lock order (M-16)",
          sstate_a in ("DRAFT", "SUBMITTED", "APPROVED", "FINALIZED")
          and dstate_a == "INVALIDATED",
          f"settlement={sstate_a} disp={dstate_a}")

print(f"FAILURES: {len(FAILURES)}")
for name in FAILURES:
    print("FAILED:", name)
sys.exit(len(FAILURES))
