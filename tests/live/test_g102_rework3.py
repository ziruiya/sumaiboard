"""G1-02 rework R3 live tests (GPT round-3 residual items, -R1-R1 fixes).

First principle (GPT round-3): build a REAL fact chain that conforms to
the frozen spec first, then verify the recomputation -- never tune a
fixture's confirmed amounts to reach an expected number, and never let
registration metadata pose as a financial fact.

Every check is written to be able to FAIL. Runs against the isolated
g102test stack only (environment guard first). Stdlib only.
Exit code = number of failures.
"""
import hashlib
import http.cookiejar
import json
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
REPO = "/root/build/sb-g101"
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


def sql_fail(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    return out.returncode != 0


def sql_error(statement):
    """M-34-R1-R1-R1: the MySQL error TEXT, so a rejection can be bound to
    the named CHECK constraint that must have caused it."""
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    return out.returncode, out.stderr


def sql_ok(statement):
    out = subprocess.run(
        ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e", statement],
        capture_output=True, text=True)
    return out.returncode == 0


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


def session_client(user_id, token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    if sql(f"SELECT COUNT(*) FROM auth_sessions WHERE token_hash='{digest}'") == "0":
        sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
               last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
               VALUES (UUID(), {user_id}, '{digest}',
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR), 'FULL', 1, 2)""")
    client = Client()
    cookie = http.cookiejar.Cookie(
        version=0, name="mallboard_session", value=token, port=None,
        port_specified=False, domain="127.0.0.1", domain_specified=False,
        domain_initial_dot=False, path="/", path_specified=True, secure=False,
        expires=None, discard=True, comment=None, comment_url=None, rest={})
    client.jar.set_cookie(cookie)
    return client


guard_environment()
exec1 = guest()
manager = demo(2)
finance = demo(3)
_ex2 = sql("SELECT id FROM users WHERE employee_code='EX-02'")
exec2 = session_client(int(_ex2), "g102-ex02-token") if _ex2 else None
_owner_user = sql("SELECT user_id FROM owner_accounts ORDER BY party_id LIMIT 1")
owner_party = int(sql("SELECT party_id FROM owner_accounts ORDER BY party_id LIMIT 1"))
owner = session_client(int(_owner_user), "g102-r3-owner-token")
CID = 2

# ===========================================================================
# M-35: frontend field name + code-level consistency
# ===========================================================================
jsx = open(f"{REPO}/frontend/src/rental.jsx").read()
check("R3-35a rental.jsx has no row.version_no (M-35-R1-R1)",
      "row.version_no" not in jsx and "version_no" not in jsx)
check("R3-35b terms list reads row.terms_version (M-35-R1-R1)",
      "row.terms_version" in jsx)

# ===========================================================================
# M-24: CHECK ENFORCED + generated columns reconciled; a NOT ENFORCED
# check must make candidate startup refuse.
# ===========================================================================
n_not_enforced = sql("""SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
                        WHERE CONSTRAINT_SCHEMA=DATABASE()
                          AND CONSTRAINT_NAME LIKE 'ck_g102%'
                          AND CONSTRAINT_TYPE='CHECK' AND ENFORCED='NO'""")
n_checks = sql("""SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
                  WHERE CONSTRAINT_SCHEMA=DATABASE()
                    AND CONSTRAINT_NAME LIKE 'ck_g102%'
                    AND CONSTRAINT_TYPE='CHECK'""")
check("R3-24a all G1-02 CHECK constraints are ENFORCED (M-24-R1-R1)",
      n_not_enforced == "0" and int(n_checks) >= 20,
      f"not_enforced={n_not_enforced} total={n_checks}")
for table, column in (("migration_batch_items", "root_identity_key"),
                      ("management_fee_accruals", "root_key"),
                      ("management_fee_deductions", "effective_key"),
                      ("contract_month_dispositions", "current_key")):
    extra = sql(f"""SELECT EXTRA FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'
                      AND COLUMN_NAME='{column}'""")
    check(f"R3-24b {table}.{column} is a STORED generated column (M-24)",
          "STORED GENERATED" in extra, extra)
backend_src = open(f"{REPO}/backend/rental.py").read()
check("R3-24c generated-column spec table + ENFORCED gate exist in code (M-24)",
      "G102_GENERATED_COLUMN_SPECS" in backend_src and "NOT ENFORCED" in backend_src)

# ===========================================================================
# M-34: dual-reversal-mode guards are DB-enforced
# ===========================================================================
_rc, _err = sql_error("""INSERT INTO management_fee_deductions (tenant_id,
                    root_accrual_id, settlement_id, settlement_line_id,
                    amount, idempotency_key, effective_status)
                  SELECT tenant_id, root_accrual_id, settlement_id,
                    settlement_line_id, amount, 'r3-rev-status', 'REVERSED'
                  FROM management_fee_deductions LIMIT 1""")
check("R3-34a deductions REVERSED status rejected BY ck_g102_mfd_status (M-34-R1-R1-R1)",
      _rc != 0 and "ck_g102_mfd_status" in _err, _err[:200])
check("R3-34a2 legal EFFECTIVE deduction insert succeeds (control)",
      sql_ok("""INSERT INTO management_fee_deductions (tenant_id,
                    root_accrual_id, settlement_id, settlement_line_id,
                    amount, idempotency_key, effective_status)
                  SELECT tenant_id,
                    (SELECT a.id FROM management_fee_accruals a
                      WHERE a.accrual_kind='ORIGINAL'
                        AND a.id <> root_accrual_id ORDER BY a.id LIMIT 1),
                    settlement_id, settlement_line_id, amount,
                    'r3-legal-ded', 'EFFECTIVE'
                  FROM management_fee_deductions LIMIT 1"""))
sql("DELETE FROM management_fee_deductions WHERE idempotency_key='r3-legal-ded'")
_rc, _err = sql_error("""INSERT INTO management_fee_accruals (tenant_id,
                    management_contract_id, fee_plan_id, fee_plan_version,
                    contract_terms_version, accrual_kind, period_month,
                    posted_month, basis_type, basis_amount, basis_detail,
                    rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
                    minimum_fee_snapshot, rounding_snapshot,
                    included_charge_types_snapshot, accrued_amount,
                    tax_amount, idempotency_key, created_by, updated_by)
                  SELECT tenant_id, management_contract_id, fee_plan_id,
                    fee_plan_version, contract_terms_version, 'REVERSAL',
                    period_month, posted_month, basis_type, basis_amount,
                    basis_detail, rate_snapshot, tax_rate_snapshot,
                    tax_inclusive_snapshot, minimum_fee_snapshot,
                    rounding_snapshot, included_charge_types_snapshot, 100,
                    tax_amount, 'r3-rev-pos', 4, 4
                  FROM management_fee_accruals WHERE accrual_kind='ORIGINAL'
                  LIMIT 1""")
check("R3-34b accrual REVERSAL with positive amount rejected BY ck_g102_mfa_reversal_sign (M-34-R1-R1-R1)",
      _rc != 0 and "ck_g102_mfa_reversal_sign" in _err, _err[:200])
check("R3-34b2 legal REVERSAL with negative amount succeeds (control)",
      sql_ok("""INSERT INTO management_fee_accruals (tenant_id,
                    management_contract_id, fee_plan_id, fee_plan_version,
                    contract_terms_version, accrual_kind, original_accrual_id,
                    period_month, posted_month, basis_type, basis_amount,
                    basis_detail, rate_snapshot, tax_rate_snapshot,
                    tax_inclusive_snapshot, minimum_fee_snapshot,
                    rounding_snapshot, included_charge_types_snapshot,
                    accrued_amount, tax_amount, idempotency_key,
                    created_by, updated_by)
                  SELECT tenant_id, management_contract_id, fee_plan_id,
                    fee_plan_version, contract_terms_version, 'REVERSAL', id,
                    period_month, posted_month, basis_type, basis_amount,
                    basis_detail, rate_snapshot, tax_rate_snapshot,
                    tax_inclusive_snapshot, minimum_fee_snapshot,
                    rounding_snapshot, included_charge_types_snapshot, -100,
                    tax_amount, 'r3-legal-rev', 4, 4
                  FROM management_fee_accruals WHERE accrual_kind='ORIGINAL'
                  LIMIT 1"""))
sql("DELETE FROM management_fee_accruals WHERE idempotency_key='r3-legal-rev'")
_rc, _err = sql_error("""INSERT INTO management_fee_credit_movements (tenant_id,
                    credit_id, movement_type, amount, source_kind, source_id,
                    accounting_month, idempotency_key, approval_ref,
                    created_actor_type, created_by, updated_by)
                  SELECT tenant_id, credit_id, 'OFFSET', -5, source_kind,
                    source_id, accounting_month, 'r3-cm-neg', approval_ref,
                    created_actor_type, 4, 4
                  FROM management_fee_credit_movements LIMIT 1""")
check("R3-34c credit movement OFFSET with negative amount rejected BY ck_g102_mfcm_sign (M-34-R1-R1-R1)",
      _rc != 0 and "ck_g102_mfcm_sign" in _err, _err[:200])
check("R3-34c2 legal OFFSET with positive amount succeeds (control)",
      sql_ok("""INSERT INTO management_fee_credit_movements (tenant_id,
                    credit_id, movement_type, amount, source_kind, source_id,
                    accounting_month, idempotency_key, approval_ref,
                    created_actor_type, created_by, updated_by)
                  SELECT tenant_id, credit_id, 'OFFSET', 5, source_kind,
                    source_id, accounting_month, 'r3-cm-pos', approval_ref,
                    created_actor_type, 4, 4
                  FROM management_fee_credit_movements LIMIT 1"""))
sql("DELETE FROM management_fee_credit_movements WHERE idempotency_key='r3-cm-pos'")

# ===========================================================================
# M-23: reference integrity -- DB foreign keys really exist for the core
# G1-02 references (the full matrix lives in the evidence notes).
# ===========================================================================
fk_pairs = sql("""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                  WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
                    AND ((TABLE_NAME='management_fee_accruals' AND COLUMN_NAME='original_accrual_id')
                      OR (TABLE_NAME='liability_fulfillments' AND COLUMN_NAME='payment_id'
                          AND REFERENCED_TABLE_NAME='expense_payments')
                      OR (TABLE_NAME='migration_batch_items' AND COLUMN_NAME='root_item_id')
                      OR (TABLE_NAME='management_fee_deductions' AND COLUMN_NAME='root_accrual_id'))""")
check("R3-23a core references are real DB foreign keys (M-23-R1-R1)",
      fk_pairs == "4", fk_pairs)
fk_total = sql("""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                  WHERE TABLE_SCHEMA=DATABASE()
                    AND REFERENCED_TABLE_NAME IS NOT NULL""")
check("R3-23b tenant FK coverage is broad (M-23)", int(fk_total) >= 40, fk_total)

# ===========================================================================
# M-04 (registration side): an amendment effective inside an already
# FINALIZED month is refused at registration. Contract 2 has 2026-11
# FINALIZED (gate suite).
# ===========================================================================
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 9},
    "reason": "r3-m04", "effective_date": "2026-11-15"})
check("R3-04a amendment effective in FINALIZED month refused at registration (M-04-R1-R1)",
      status == 422 and ("確定済" in detail(body) or "FINALIZED" in detail(body)),
      f"{status} {body}")

# M-01/M-04/M-06 run on a CLEAN contract (no settlements, no ledger
# entries): contract 2's chain is poisoned for generation purposes by
# fixture settlements and ledger entries accumulated across suites (the
# sequential opening-balance check would compare a fixture snapshot
# against a mixed ledger). The mechanisms under test are identical.
MC = 0
for _row in sql("SELECT GROUP_CONCAT(id) FROM management_contracts "
                "WHERE status='ACTIVE'").split(","):
    _c = int(_row)
    if _c == CID:
        continue
    _s = sql(f"SELECT COUNT(*) FROM owner_settlements WHERE management_contract_id={_c}")
    _l = sql(f"SELECT COUNT(*) FROM fund_ledger_entries WHERE management_contract_id={_c}")
    if _s == "0" and _l == "0":
        MC = _c
        break
check("R3-01z clean contract found for the terms-consumption proof", MC > 0,
      f"MC={MC}")

# M-04 (confirmation side): register a Dec-15 amendment while Dec is still
# open; it is confirmed only AFTER Dec is finalized below -> must refuse.
status, dec_amd = manager.call("POST", f"/api/rental/g102/management-contracts/{MC}/amendments", {
    "change_type": "CONTACT_TERMS", "changes": {"contact_note": "r3-m04"},
    "reason": "r3-m04-confirm", "effective_date": "2027-10-15"})
check("R3-04b October amendment registered while month open",
      status == 201, str(dec_amd)[:160])

# ===========================================================================
# M-03: DESTINATION payee change -- legal path, illegal pairings, and the
# before/after snapshots carrying ONLY the changed fields.
# ===========================================================================
cur_payee = int(sql(f"SELECT payee_party_id FROM management_contracts WHERE id={CID}"))
new_payee = int(sql(f"SELECT id FROM parties WHERE id<>{cur_payee} ORDER BY id LIMIT 1"))
status, dest = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": new_payee, "bank_code": "0009", "branch_code": "009",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "テスト", "effective_from": "2027-02-01"})
check("R3-03a destination for new payee created", status == 201, str(dest)[:160])
dest_id = dest["id"] if status == 201 else 0
if dest_id:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
        {"version": dest["version"]})
    check("R3-03b destination confirmed by second user", status == 200,
          f"{status} {body}")
old_dest = sql(f"""SELECT id FROM remittance_destinations
                   WHERE payee_party_id={cur_payee} AND status IN ('ACTIVE','RETIRED')
                   ORDER BY id LIMIT 1""")
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "DESTINATION",
    "changes": {"payee_party_id": new_payee, "payee_destination_id": int(old_dest or 0)},
    "reason": "r3-m03-badpair", "effective_date": "2027-02-01"})
check("R3-03c payee change paired with ANOTHER payee's destination 422 (M-03-R1-R1)",
      status == 422, f"{status} {body}")
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "DESTINATION", "changes": {"payee_party_id": new_payee},
    "reason": "r3-m03-nodest", "effective_date": "2027-02-01"})
check("R3-03d payee change without a destination 422 (M-03-R1-R1)",
      status == 422, f"{status} {body}")
status, amd = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "DESTINATION",
    "changes": {"payee_party_id": new_payee, "payee_destination_id": dest_id},
    "reason": "r3-m03", "effective_date": "2027-02-01"})
check("R3-03e legal DESTINATION payee change registered", status == 201,
      str(amd)[:200])
if status == 201:
    before = sql(f"SELECT before_snapshot FROM management_contract_amendments WHERE id={amd['id']}")
    after = sql(f"SELECT after_snapshot FROM management_contract_amendments WHERE id={amd['id']}")
    bkeys = set(json.loads(before).keys()) if before else set()
    akeys = set(json.loads(after).keys()) if after else set()
    check("R3-03f before/after snapshots carry ONLY the changed fields (M-03-R1-R1)",
          bkeys == {"payee_party_id", "payee_destination_id"}
          and akeys == {"payee_party_id", "payee_destination_id"},
          f"before={bkeys} after={akeys}")
    check("R3-03g after snapshot carries the new payee",
          json.loads(after).get("payee_party_id") == new_payee, after[:160])
    status, body = exec1.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{amd['id']}/confirm", {})
    check("R3-03h DESTINATION amendment confirmed", status == 200, f"{status} {body}")
    status, ver = finance.call(
        "GET", f"/api/rental/g102/management-contracts/{CID}/terms-versions/effective?on=2027-02-01")
    snap = ver.get("terms_snapshot") if isinstance(ver, dict) else None
    if isinstance(snap, str):
        snap = json.loads(snap)
    check("R3-03i terms resolution on effective date shows the new payee (M-03)",
          status == 200 and snap and snap.get("payee_party_id") == new_payee,
          f"{status} {snap}")

# M-03/R2A03 rerun, unconditional: composed TERM snapshot with start after
# end must be rejected by business validation (no fixture conditionality).
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "TERM",
    "changes": {"start_date": "2027-01-01", "end_date": "2026-01-01"},
    "reason": "r3-a03", "effective_date": "2027-01-01"})
check("R3-A03 TERM start after end rejected by snapshot validation (M-03, R2A03 rerun)",
      status == 422, f"{status} {body}")

# Fixture hygiene for the M-01/M-06 sections: earlier suites replaced
# unit 1's shares from 2027-01-01 with a shared pair (API T13c). Remove
# those future rows so the January gate starts from the single-holder
# baseline the frozen spec assumes.
sql("DELETE FROM ownership_shares WHERE unit_id=1 AND valid_from>='2027-01-01'")
sql("UPDATE units SET share_mode='LEGACY_SINGLE' WHERE id=1")

# ===========================================================================
# M-01: terms consumption is unified at the settlement calculation --
# a confirmed future FEE_TERMS version changes the CALCULATED fee plan
# for its month and no earlier month (behaviour, not just resolution).
# ===========================================================================
old_plan = int(sql(f"SELECT fee_plan_id FROM management_contracts WHERE id={MC}"))
old_rate = sql(f"SELECT rate FROM fee_plans WHERE id={old_plan}")
new_plan_row = sql(f"""SELECT id FROM fee_plans WHERE id<>{old_plan}
                       AND status='ACTIVE' AND rate<>{old_rate}
                       ORDER BY id LIMIT 1""")
new_plan = int(new_plan_row) if new_plan_row else 0
new_rate = sql(f"SELECT rate FROM fee_plans WHERE id={new_plan}") if new_plan else ""
check("R3-01a a distinct ACTIVE fee plan exists for the switch", new_plan > 0,
      f"old={old_plan} new={new_plan}")
status, amd1 = manager.call("POST", f"/api/rental/g102/management-contracts/{MC}/amendments", {
    "change_type": "FEE_TERMS", "changes": {"fee_plan_id": new_plan},
    "reason": "r3-m01", "effective_date": "2027-11-01"})
check("R3-01b future FEE_TERMS amendment registered", status == 201, str(amd1)[:160])
if status == 201:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{amd1['id']}/confirm", {})
    check("R3-01c future FEE_TERMS amendment confirmed", status == 200,
          f"{status} {body}")


def settlement_rate(month):
    return sql(f"""SELECT JSON_UNQUOTE(JSON_EXTRACT(calculation_snapshot,
                   '$.fee.plan.rate')) FROM owner_settlements
                   WHERE management_contract_id={MC}
                     AND settlement_month='{month}-01'
                     AND settlement_kind='REGULAR'
                     AND status<>'CANCELLED' ORDER BY id DESC LIMIT 1""")


def ensure_settlement(month):
    sid = sql(f"""SELECT id FROM owner_settlements WHERE management_contract_id={MC}
                  AND settlement_month='{month}-01' AND settlement_kind='REGULAR'
                  AND status<>'CANCELLED' AND calculation_snapshot<>'{{}}'
                  ORDER BY id DESC LIMIT 1""")
    if sid:
        return int(sid)
    status, body = finance.call("POST", "/api/rental/settlements/generate", {
        "management_contract_id": MC, "settlement_month": month})
    assert status == 201, (status, body)
    return int(body["id"])


def finalize_settlement(sid):
    st = sql(f"SELECT status FROM owner_settlements WHERE id={sid}")
    if st == "FINALIZED":
        return True
    ver = int(sql(f"SELECT version FROM owner_settlements WHERE id={sid}"))
    if st == "DRAFT":
        s, b = finance.call("POST", f"/api/rental/settlements/{sid}/submit",
                            {"version": ver})
        if s not in (200, 201):
            return False
        ver = b["version"]
    s, b = exec1.call("POST", f"/api/rental/settlements/{sid}/approve",
                      {"version": ver})
    if s not in (200, 201):
        return False
    ver = b["version"]
    s, b = finance.call("POST", f"/api/rental/settlements/{sid}/finalize",
                        {"version": ver})
    return s in (200, 201)


sql("DELETE FROM owner_settlements WHERE settlement_code='T11-DRAFT'")
dec_id = ensure_settlement("2027-10")
check("R3-01d October settlement calculated on the OLD plan (M-01-R1-R1)",
      settlement_rate("2027-10") == old_rate,
      f"oct rate={settlement_rate('2027-10')} old={old_rate}")
check("R3-01e October settlement finalizes", finalize_settlement(dec_id))
# M-04 confirmation gate now bites: Dec is FINALIZED, the Dec-15 amendment
# can no longer be confirmed.
if dec_amd.get("id"):
    status, body = exec1.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{dec_amd['id']}/confirm", {})
    check("R3-04c amendment into FINALIZED month refused at CONFIRMATION (M-04-R1-R1)",
          status == 422 and ("確定済" in detail(body) or "FINALIZED" in detail(body)),
          f"{status} {body}")
jan_id = ensure_settlement("2027-11")
check("R3-01f November settlement calculated on the NEW plan (M-01-R1-R1)",
      settlement_rate("2027-11") == new_rate,
      f"nov rate={settlement_rate('2027-11')} new={new_rate}")

print(f"rework3 part 1 done, failures so far: {len(FAILURES)}")
sys.stdout.flush()


# ===========================================================================
# M-07: cutting INSIDE an existing share period keeps BOTH outer segments
# (GPT round-3 example) -- nothing is silently dropped.
# ===========================================================================
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2028-01-01", "valid_to": "2029-01-01",
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})
check("R3-07a base period [2028-01-01,2029-01-01) single holder 200",
      status == 200, f"{status} {body}")
status, body = manager.call("PUT", "/api/rental/g102/units/1/shares", {
    "valid_from": "2028-04-01", "valid_to": "2028-07-01",
    "acquisition_reason": "TRANSFER",
    "shares": [{"party_id": 3, "numerator": 1, "denominator": 1}]})
check("R3-07b interior cut accepted", status == 200, f"{status} {body}")
segments = sql("""SELECT GROUP_CONCAT(CONCAT(valid_from, '>', IFNULL(valid_to,'open'),
                  ':', party_id, ':', share_numerator, '/', share_denominator)
                  ORDER BY valid_from, party_id SEPARATOR '|')
                  FROM ownership_shares WHERE unit_id=1
                    AND valid_from>='2028-01-01' AND valid_from<'2029-01-01'""")
check("R3-07c left segment [2028-01-01,2028-04-01) kept single holder (M-07-R1-R1)",
      "2028-01-01>2028-04-01:2:1/1" in segments, segments)
check("R3-07d right segment [2028-07-01,2029-01-01) kept single holder (M-07-R1-R1)",
      "2028-07-01>2029-01-01:2:1/1" in segments, segments)
check("R3-07e interior segment is the new single holder",
      "2028-04-01>2028-07-01:3:1/1" in segments, segments)

# ===========================================================================
# M-06: share replacement RACES settlement finalization on the same
# month. The invariant: never (FINALIZED settlement AND shared period).
# ===========================================================================
unit_mc = sql(f"SELECT unit_id FROM management_contract_units "
              f"WHERE management_contract_id={MC} ORDER BY unit_id LIMIT 1")
if not unit_mc:
    sql(f"""INSERT INTO management_contract_units (tenant_id,
              management_contract_id, unit_id, valid_from, valid_to,
              created_by, updated_by)
            VALUES (1, {MC}, 1, '2027-11-01', '2027-12-01', 4, 4)""")
    unit_mc = "1"
jan_state = sql(f"SELECT status FROM owner_settlements WHERE id={jan_id}")
jan_ver = int(sql(f"SELECT version FROM owner_settlements WHERE id={jan_id}"))
if jan_state == "DRAFT":
    s, b = finance.call("POST", f"/api/rental/settlements/{jan_id}/submit",
                        {"version": jan_ver})
    if s in (200, 201):
        jan_ver = b["version"]
        s, b = exec1.call("POST", f"/api/rental/settlements/{jan_id}/approve",
                          {"version": jan_ver})
        if s in (200, 201):
            jan_ver = b["version"]
sql(f"""INSERT INTO ownership_shares (tenant_id, unit_id, party_id,
          share_numerator, share_denominator, valid_from, valid_to,
          acquisition_reason, created_by, updated_by)
        VALUES (1, {unit_mc}, 2, 1, 2, '2027-11-01', '2027-12-01', 'OTHER', 4, 4),
               (1, {unit_mc}, 3, 1, 2, '2027-11-01', '2027-12-01', 'OTHER', 4, 4)""")
sql(f"UPDATE units SET share_mode='EXPLICIT' WHERE id={unit_mc}")
race = {}
barrier = threading.Barrier(2)


def race_shares():
    client = demo(2)
    barrier.wait()
    race["shares"] = client.call("PUT", f"/api/rental/g102/units/{unit_mc}/shares", {
        "valid_from": "2027-11-01", "valid_to": "2027-12-01",
        "acquisition_reason": "TRANSFER",
        "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})


def race_finalize():
    client = demo(3)
    barrier.wait()
    race["finalize"] = client.call(
        "POST", f"/api/rental/settlements/{jan_id}/finalize",
        {"version": jan_ver})


t1 = threading.Thread(target=race_shares)
t2 = threading.Thread(target=race_finalize)
t1.start(); t2.start(); t1.join(); t2.join()
jan_final = sql(f"SELECT status FROM owner_settlements WHERE id={jan_id}")
shared_jan = sql(f"""SELECT COUNT(*) FROM ownership_shares WHERE unit_id={unit_mc}
                    AND valid_from='2027-11-01' AND valid_to='2027-12-01'""")
check("R3-06a race produced a definite outcome on both sides (M-06-R1-R1)",
      race.get("shares", (0,))[0] in (200, 422)
      and race.get("finalize", (0,))[0] in (200, 422),
      f"shares={race.get('shares')} finalize={race.get('finalize')}")
check("R3-06b invariant: never FINALIZED + shared period (M-06-R1-R1)",
      not (jan_final == "FINALIZED" and int(shared_jan) > 1),
      f"status={jan_final} holder_rows={shared_jan}")
check("R3-06c no deadlock/500 and at least one side succeeded",
      race["shares"][0] in (200, 422) and race["finalize"][0] in (200, 422)
      and (race["shares"][0] == 200 or race["finalize"][0] == 200),
      f"shares={race['shares'][0]} finalize={race['finalize'][0]}")
if jan_final != "FINALIZED":
    # Whichever side won, leave the month gate-clean and finalized:
    # repair the window to a single holder through the API, then finalize.
    manager.call("PUT", f"/api/rental/g102/units/{unit_mc}/shares", {
        "valid_from": "2027-11-01", "valid_to": "2027-12-01",
        "acquisition_reason": "TRANSFER",
        "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})
    finalize_settlement(jan_id)

# ===========================================================================
# M-10: unified fact identity + dual control + payload binding + ACCRUAL
# ===========================================================================
def transfer2(payload):
    status, body = finance.call(
        "POST", "/api/rental/g102/fund-accounts/transfers", payload)
    if status != 201 or body.get("status") != "PENDING_CONFIRMATION":
        return status, body
    return exec1.call(
        "POST", "/api/rental/g102/fund-accounts/transfers", payload)


escrow_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
company_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='COMPANY'"))
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 100,
    "posting_date": "2027-03-15", "reason": "r3-m10-accrual",
    "business_ref": "ACCRUAL:1", "idempotency_key": "r3-m10-acc"})
check("R3-10a cross-type attempt refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")

sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'R3-FACT-1', 2, '2027-12-01', '2027-12-31', 0, 0, 4000, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 'REGULAR', 4, 4)""")
fact1 = int(sql("SELECT id FROM owner_settlements WHERE settlement_code='R3-FACT-1'"))
sql("""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2027-12-01', '2027-12-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 4000, tax_amount,
              'r3-m10-root', 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
root10 = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r3-m10-root'"))
sql(f"""INSERT INTO settlement_lines (tenant_id, settlement_id, line_type,
          source_type, source_id, description, amount, tax_amount,
          created_by, updated_by)
        SELECT tenant_id, {fact1}, 'MANAGEMENT_FEE', 'fee', {root10}, 'r3 fee',
               -4000, 0, 4, 4 FROM settlement_lines LIMIT 1""")
line1 = int(sql(f"SELECT id FROM settlement_lines WHERE settlement_id={fact1} LIMIT 1"))
sql(f"""INSERT INTO management_fee_deductions (tenant_id, root_accrual_id,
          settlement_id, settlement_line_id, amount, idempotency_key,
          effective_status)
        VALUES (1, {root10}, {fact1}, {line1}, 4000, 'r3-m10-ded', 'EFFECTIVE')""")
ded10 = int(sql("SELECT id FROM management_fee_deductions WHERE idempotency_key='r3-m10-ded'"))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
          transaction_group_id, fund_account_id, management_contract_id,
          fund_category, entry_type, direction, amount, posting_date,
          accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'R3-SEED-1', 'R3-SEED', {escrow_id}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 4000, '2027-03-01', '2027-03-01',
                'fixture', 1, 4, 4)""")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 100,
    "posting_date": "2027-03-15", "reason": "r3-m10-noreg",
    "business_ref": f"SETTLEMENT:{fact1}", "idempotency_key": "r3-m10-noreg"})
check("R3-10b executive cross-type attempt also refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = transfer2({
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 3000,
    "posting_date": "2027-03-15", "reason": "r3-m10",
    "business_ref": f"SETTLEMENT:{fact1}", "idempotency_key": "r3-m10-s1"})
check("R3-10c SETTLEMENT conversion refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
_n_conv = sql(f"""SELECT COUNT(*) FROM fund_ledger_entries
                 WHERE source_type LIKE 'business_fact:%'""")
_n_reg = sql("""SELECT COUNT(*) FROM audit_events
                WHERE action='g102.fund_accounts.transfer_register'""")
check("R3-10c2 refusal wrote no ledger pair and no registration audit",
      _n_conv == "0" and _n_reg == "0", f"entries={_n_conv} audits={_n_reg}")
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 1500,
    "posting_date": "2027-03-15", "reason": "r3-m10-over",
    "business_ref": f"DEDUCTION:{ded10}", "idempotency_key": "r3-m10-d1"})
check("R3-10d DEDUCTION conversion refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = transfer2({
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 1000,
    "posting_date": "2027-03-15", "reason": "r3-m10-rest",
    "business_ref": f"DEDUCTION:{ded10}", "idempotency_key": "r3-m10-d2"})
check("R3-10e DEDUCTION conversion of the exact remainder also refused (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
# Payload binding: register 700 under a key, confirm attempt with 701.
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'R3-FACT-2', 2, '2028-02-01', '2028-02-29', 0, 0, 2000, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 'REGULAR', 4, 4)""")
fact2 = int(sql("SELECT id FROM owner_settlements WHERE settlement_code='R3-FACT-2'"))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
          transaction_group_id, fund_account_id, management_contract_id,
          fund_category, entry_type, direction, amount, posting_date,
          accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'R3-SEED-2', 'R3-SEED2', {escrow_id}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 2000, '2027-03-01', '2027-03-01',
                'fixture', 1, 4, 4)""")
bind_payload = {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 700,
    "posting_date": "2027-03-15", "reason": "r3-bind",
    "business_ref": f"SETTLEMENT:{fact2}", "idempotency_key": "r3-bind-1"}
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers",
                            bind_payload)
check("R3-10f registration refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers",
                          dict(bind_payload, amount=701))
check("R3-10g different amount under the same key refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers",
                          dict(bind_payload, fund_category="OWNER_FUNDS"))
check("R3-10h different fund_category refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
status, body = exec1.call("POST", "/api/rental/g102/fund-accounts/transfers",
                          bind_payload)
check("R3-10i identical payload also refused at the closed entry (M-10-R1-R1-R1)",
      status == 422 and "資金性質変換は本バッチでは無効" in detail(body),
      f"{status} {body}")
# Concurrency (round-5 replacement for the old R3-10j, per M-10
# disposition): the conversion race is closed with the entry, so the
# REAL race is now on SAME-TYPE transfers: one attribution balance of
# 1300, two concurrent transfers of 800 -- at most one may succeed and
# the balance may never go negative.
for _code in ("R5-RACE-A", "R5-RACE-B"):
    exec1.call("POST", "/api/rental/g102/fund-accounts", {
        "account_code": _code, "account_name": _code,
        "account_type": "OWNER_FUNDS", "is_simulated": True,
        "capabilities": ["CAN_INTERNAL", "CAN_COLLECT"]})
race_a = int(sql("SELECT id FROM fund_accounts WHERE account_code='R5-RACE-A'"))
race_b = int(sql("SELECT id FROM fund_accounts WHERE account_code='R5-RACE-B'"))
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
          transaction_group_id, fund_account_id, management_contract_id,
          fund_category, entry_type, direction, amount, posting_date,
          accounting_month, source_type, source_id, created_by, updated_by)
        VALUES (1, 'R5-SEED-RACE', 'R5-RACE', {race_a}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 1300, '2027-03-01', '2027-03-01',
                'fixture', 1, 4, 4)""")
results = {}
cbarrier = threading.Barrier(2)


def race_convert(idx):
    fin = demo(3)
    cbarrier.wait()
    payload = {
        "from_account_id": race_a, "to_account_id": race_b,
        "amount": 800, "posting_date": "2027-03-15",
        "reason": f"r5-cc-{idx}", "management_contract_id": 2,
        "idempotency_key": f"r5-cc-{idx}"}
    s, b = fin.call("POST", "/api/rental/g102/fund-accounts/transfers", payload)
    results[idx] = s


ct1 = threading.Thread(target=race_convert, args=(1,))
ct2 = threading.Thread(target=race_convert, args=(2,))
ct1.start(); ct2.start(); ct1.join(); ct2.join()
race_balance = sql(f"""SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
                        ELSE -amount END),0) FROM fund_ledger_entries
                       WHERE fund_account_id={race_a}
                         AND management_contract_id=2
                         AND fund_category='UNALLOCATED'""")
check("R3-10j same-type race: exactly one of two 800 transfers against 1300 succeeds, balance 500 never negative (M-10-R1-R1-R1)",
      sorted(results.values()) == [201, 422] and race_balance == "500",
      f"results={results} balance={race_balance}")

# ===========================================================================
# M-13: two migration ROOTs claiming the SAME landed fact -- only one
# may ever post.
# ===========================================================================
status, batch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R3", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r3", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 500}})
batch3 = batch["id"] if status == 201 else 0
sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
        fund_account_id, payer_name, payment_source, received_date, amount,
        status, source_type, migration_batch_id, idempotency_key,
        created_by, updated_by)
        VALUES (1, 'R3-PAY-1', 2, {escrow_id}, 'fixture', 'BANK', '2026-11-15',
                500, 'UNALLOCATED', 'OPENING', {batch3}, 'r3-pay-1', 4, 4)""")
pay3 = int(sql("SELECT id FROM payments WHERE payment_code='R3-PAY-1'"))
item_ids = []
for idx in (1, 2):
    status, it = finance.call(
        "POST", f"/api/rental/g102/migration-batches/{batch3}/items", {
            "source_system": "LEGACY", "source_namespace": "payments",
            "source_record_key": f"P-R3-00{idx}", "object_category": "PAYMENT",
            "source_amount": 500, "target_entity_type": "PAYMENT",
            "target_entity_id": pay3})
    item_ids.append(it["id"] if status == 201 else 0)
manager.call("POST", f"/api/rental/g102/migration-batches/{batch3}/transition",
             {"action": "validate"})
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch3}/transition",
    {"action": "post"})
posted = sql(f"""SELECT COUNT(*) FROM migration_batch_items
                 WHERE id IN ({item_ids[0]},{item_ids[1]}) AND result='POSTED'""")
failed_reason = sql(f"""SELECT IFNULL(failure_reason,'') FROM migration_batch_items
                        WHERE id={item_ids[1]}""")
check("R3-13a double claim on one fact cannot post (M-13-R1-R1)",
      status == 422 and posted == "0", f"{status} posted={posted}")
check("R3-13b second claim carries a failure reason",
      failed_reason != "", failed_reason[:120])
sql(f"DELETE FROM migration_batch_items WHERE id={item_ids[1]}")
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch3}/transition",
    {"action": "post"})
posted_amount = sql(f"SELECT IFNULL(posted_amount,'') FROM migration_batch_items WHERE id={item_ids[0]}")
check("R3-13c single claim posts once the rival claim is removed",
      status == 200 and posted_amount == "500",
      f"{status} posted_amount={posted_amount}")

# ===========================================================================
# M-11: account close validates PER contract/category attribution plus
# unmatched entries -- an account netting to zero overall still refuses.
# ===========================================================================
status, acct = exec1.call("POST", "/api/rental/g102/fund-accounts", {
    "account_code": "R3-CLOSE", "account_name": "R3 close",
    "account_type": "COMPANY_FUNDS", "is_simulated": True,
    "capabilities": ["CAN_INTERNAL"]})
check("R3-11a0 close-test account created", status == 201, str(acct)[:160])
acct3 = acct["id"] if status == 201 else 0
other_contract = int(sql("SELECT id FROM management_contracts WHERE id<>2 ORDER BY id LIMIT 1"))
for code, cid_sql, direction, amount in (
        ("R3-CL-1", "2", "IN", 10000), ("R3-CL-2", str(other_contract), "OUT", 10000),
        ("R3-CL-3", "NULL", "IN", 500), ("R3-CL-4", "2", "OUT", 500)):
    sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
              transaction_group_id, fund_account_id, management_contract_id,
              fund_category, entry_type, direction, amount, posting_date,
              accounting_month, source_type, source_id, created_by, updated_by)
            VALUES (1, '{code}', 'R3-CL', {acct3}, {cid_sql}, 'OWNER_FUNDS',
                    'OPENING', '{direction}', {amount}, '2027-01-10',
                    '2027-01-01', 'fixture', 1, 4, 4)""")
net = sql(f"""SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
              ELSE -amount END),0) FROM fund_ledger_entries
              WHERE fund_account_id={acct3}""")
check("R3-11a fixture account nets to zero overall", net == "0", net)
status, body = exec1.call(
    "POST", f"/api/rental/g102/fund-accounts/{acct3}/close",
    {"version": acct["version"]})
check("R3-11b close refused despite zero total: per-attribution blockers (M-11-R1-R1)",
      status == 409 and ("帰属" in detail(body) or "未照合" in detail(body)
                         or "契約" in detail(body)),
      f"{status} {body}")

# ===========================================================================
# M-16: a CONFIRMED SKIPPED month is invalidated when an EARLIER month
# gains an uncleared root afterwards (revalidation sweep).
# ===========================================================================
clean_contract = 0
for row in sql("SELECT GROUP_CONCAT(id) FROM management_contracts").split(","):
    cid_c = int(row)
    roots = sql(f"""SELECT COUNT(*) FROM management_fee_accruals
                    WHERE management_contract_id={cid_c}""")
    unalloc = sql(f"""SELECT COUNT(*) FROM payments WHERE management_contract_id={cid_c}
                      AND status IN ('UNALLOCATED','PARTIALLY_ALLOCATED')""")
    rem_open = sql(f"""SELECT COUNT(*) FROM remittance_obligations o
                        JOIN owner_settlements s ON s.id=o.settlement_id WHERE s.management_contract_id={cid_c} AND o.status='OPEN'""")
    if roots == "0" and unalloc == "0" and rem_open == "0":
        clean_contract = cid_c
        break
check("R3-16a a contract with a clean evidence slate exists", clean_contract > 0,
      f"clean={clean_contract}")
if clean_contract:
    status, disp = finance.call("POST", "/api/rental/g102/contract-month-dispositions", {
        "management_contract_id": clean_contract, "period_month": "2028-05-01",
        "result": "SKIPPED", "reason": "r3 empty month"})
    check("R3-16b disposition registered", status == 201, str(disp)[:160])
    if status == 201:
        status, body = exec1.call(
            "POST", f"/api/rental/g102/contract-month-dispositions/{disp['id']}/confirm",
            {"version": disp["version"]})
        check("R3-16c empty month confirms SKIPPED", status == 200
              and body.get("status") == "CONFIRMED", f"{status} {body}")
        sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
               fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
               period_month, posted_month, basis_type, basis_amount, basis_detail,
               rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
               minimum_fee_snapshot, rounding_snapshot,
               included_charge_types_snapshot, accrued_amount, tax_amount,
               idempotency_key, created_by, updated_by)
               SELECT 1, {clean_contract}, fee_plan_id, fee_plan_version,
                      contract_terms_version, 'ORIGINAL', '2028-04-01',
                      '2028-04-01', basis_type, basis_amount, basis_detail,
                      rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
                      minimum_fee_snapshot, rounding_snapshot,
                      included_charge_types_snapshot, 3000, tax_amount,
                      'r3-m16-root', 4, 4
               FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
        status, body = exec1.call(
            "POST", "/api/rental/g102/contract-month-dispositions/revalidate",
            {"management_contract_id": clean_contract,
             "period_month": "2028-05-01"})
        state = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp['id']}")
        check("R3-16d earlier uncleared root invalidates the confirmed SKIPPED (M-16-R1-R1)",
              status == 200 and state == "INVALIDATED",
              f"{status} state={state} body={body}")

# ===========================================================================
# M-17: a legal REVERSAL movement releases source usage -- the anomaly
# clears; amounts resolve through the reversal's origin movement.
# ===========================================================================
sql(f"""INSERT INTO fund_ledger_entries (tenant_id, entry_code,
          transaction_group_id, fund_account_id, management_contract_id, fund_category, entry_type,
          direction, amount, posting_date, accounting_month, source_type,
          source_id, created_by, updated_by)
        VALUES (1, 'R3-SRC', 'R3-SRCG', {escrow_id}, 2, 'UNALLOCATED',
                'OPENING', 'IN', 500, '2027-01-10', '2027-01-01',
                'fixture', 1, 4, 4)""")
src3 = int(sql("SELECT id FROM fund_ledger_entries WHERE entry_code='R3-SRC'"))
sql("""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
       fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
       period_month, posted_month, basis_type, basis_amount, basis_detail,
       rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
       minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
       accrued_amount, tax_amount, idempotency_key, created_by, updated_by)
       SELECT 1, 2, fee_plan_id, fee_plan_version, contract_terms_version,
              'ORIGINAL', '2028-03-01', '2028-03-01', basis_type, basis_amount,
              basis_detail, rate_snapshot, tax_rate_snapshot,
              tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
              included_charge_types_snapshot, 950, tax_amount,
              'r3-m17-root', 4, 4
       FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
root17 = int(sql("SELECT id FROM management_fee_accruals WHERE idempotency_key='r3-m17-root'"))
sql(f"""INSERT INTO management_fee_dispositions (tenant_id, root_accrual_id,
          disposition_type, amount, accounting_month, submitted_by, reason,
          idempotency_key, created_by, updated_by)
        VALUES (1, {root17}, 'EXTERNAL_RECOVERY', 950, '2027-01-01', 4,
                'r3 origin', 'r3-m17-disp', 4, 4)""")
disp17 = int(sql("SELECT id FROM management_fee_dispositions WHERE idempotency_key='r3-m17-disp'"))
movement_ids = []
credit_ids = []
for idx, amt in ((1, 300), (2, 250)):
    sql(f"""INSERT INTO management_fee_credits (tenant_id, root_accrual_id,
              amount, occurred_accounting_month, origin_disposition_id,
              idempotency_key, created_by, updated_by)
            VALUES (1, {root17}, {amt}, '2027-01-01', {disp17},
                    'r3-m17-credit-{idx}', 4, 4)""")
    credit_id = int(sql(f"SELECT id FROM management_fee_credits WHERE idempotency_key='r3-m17-credit-{idx}'"))
    sql(f"""INSERT INTO management_fee_credit_movements (tenant_id, credit_id,
              movement_type, amount, source_kind, source_id, accounting_month,
              idempotency_key, approval_ref, created_by, updated_by)
            VALUES (1, {credit_id}, 'OFFSET', {amt}, 'FUND_ENTRY', {src3},
                    '2027-02-01', 'r3-m17-mv-{idx}', 'R3-APP', 4, 4)""")
    movement_ids.append(int(sql(f"SELECT id FROM management_fee_credit_movements WHERE idempotency_key='r3-m17-mv-{idx}'")))
    credit_ids.append(credit_id)


def anomalies_for(source_id):
    status, body = finance.call(
        "GET", "/api/rental/g102/recalc/management-fee?management_contract_id=2&month=2027-02-01")
    return [a for a in body.get("source_usage_anomalies", [])
            if a["source_id"] == source_id]


anoms = anomalies_for(src3)
check("R3-17a over-use of a 500 source by 550 is flagged (M-17)",
      len(anoms) == 1 and anoms[0]["used"] == 550, str(anoms))
sql(f"""INSERT INTO management_fee_credit_movements (tenant_id, credit_id,
          movement_type, amount, source_kind, source_id, reversal_of_id,
          accounting_month, idempotency_key, approval_ref, created_by,
          updated_by)
        VALUES (1, {credit_ids[0]}, 'REVERSAL', -200, 'MOVEMENT', {movement_ids[0]},
               {movement_ids[0]}, '2027-02-01', 'r3-m17-rev', 'R3-APP', 4, 4)""")
anoms = anomalies_for(src3)
check("R3-17b legal reversal of 200 releases the source: anomaly clears (M-17-R1-R1)",
      anoms == [], str(anoms))

# ===========================================================================
# M-18: partial reversal deducts BY AMOUNT; one payment cannot carry
# two allocations' transfers beyond its own amount.
# ===========================================================================
def make_liability3(tag, amount):
    sql(f"""INSERT INTO expense_items (tenant_id, source_type, management_contract_id,
            description, amount, tax_amount, incurred_month, status)
            VALUES (1, 'MANUAL', 2, 'r3-{tag}', {amount}, 0, '2026-11-01', 'CONFIRMED')""")
    item_id = int(sql(f"SELECT id FROM expense_items WHERE description='r3-{tag}'"))
    sql(f"""INSERT INTO expense_liabilities (tenant_id, expense_item_id,
            cost_bearer_type, cost_bearer_party_id, amount, tax_amount)
            VALUES (1, {item_id}, 'OWNER', 2, {amount}, 0)""")
    return int(sql(f"SELECT id FROM expense_liabilities WHERE expense_item_id={item_id}")), item_id


def add_payment3(liability_id, item_id, amount, key):
    sql(f"""INSERT INTO expense_payments (tenant_id, expense_item_id, liability_id,
            paid_date, paid_amount, payer_fund_source, payee_party_id,
            entry_kind, accounting_month, idempotency_key)
            VALUES (1, {item_id}, {liability_id}, '2026-11-15', {amount},
                    'COMPANY_FUNDS', 2, 'ACTUAL', '2026-11-01', '{key}')""")
    return int(sql(f"SELECT id FROM expense_payments WHERE idempotency_key='{key}'"))


def add_fulfillment3(liability_id, ftype, amount, key, matched=None, pending=None,
                     source_kind="PAYMENT", source_id=1, reversal_of=None,
                     payment_id=None):
    sql(f"""INSERT INTO liability_fulfillments (tenant_id, liability_id,
            fulfillment_type, amount, matched_amount, pending_amount,
            source_kind, source_id, reversal_of_id, accounting_month,
            idempotency_key, payment_id)
            VALUES (1, {liability_id}, '{ftype}', {amount},
                    {matched if matched is not None else "NULL"},
                    {pending if pending is not None else "NULL"},
                    '{source_kind}', {source_id},
                    {reversal_of if reversal_of else "NULL"}, '2026-11-01',
                    '{key}', {payment_id if payment_id else "NULL"})""")
    return int(sql(f"SELECT id FROM liability_fulfillments WHERE idempotency_key='{key}'"))


def recalc3(liability_id):
    status, body = finance.call(
        "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liability_id}")
    assert status == 200, (status, body)
    return body


L, I = make_liability3("p1", 10000)
pay = add_payment3(L, I, 10000, "r3-p1-pay")
rec = add_fulfillment3(L, "ADVANCE_RECOVERY", 10000, "r3-p1-rec",
                       source_kind="PAYMENT", source_id=pay)
add_fulfillment3(L, "REVERSAL", -2000, "r3-p1-rev", reversal_of=rec)
q = recalc3(L)
check("R3-18a partial reversal 2000 of 10000 recovery: R=8000 (M-18-R1-R1)",
      q["R_recovered_advance"] == 8000, str(q))
L, I = make_liability3("p2", 8000)
pay = add_payment3(L, I, 4000, "r3-p2-pay")
a1 = add_fulfillment3(L, "TENANT_PAYMENT_ALLOCATED", 4000, "r3-p2-a1",
                      matched=0, pending=4000)
a2 = add_fulfillment3(L, "TENANT_PAYMENT_ALLOCATED", 4000, "r3-p2-a2",
                      matched=0, pending=4000)
add_fulfillment3(L, "ADVANCE_RECOVERY", 4000, "r3-p2-t1",
                 source_kind="ALLOCATION", source_id=a1, payment_id=pay)
add_fulfillment3(L, "ADVANCE_RECOVERY", 4000, "r3-p2-t2",
                 source_kind="ALLOCATION", source_id=a2, payment_id=pay)
q = recalc3(L)
check("R3-18b one 4000 payment carries at most 4000 of transfers: Wt=4000, anomaly flagged, R and payment side consistent (M-18-R1-R1-R1)",
      q["Wt_pending"] == 4000 and q["Wt_anomaly"] is True
      and q["R_recovered_advance"] == 4000
      and q["P_principal"] == 4000
      and q["quantities_status"] == "NOT_CONSUMABLE_ANOMALY", str(q))

# ===========================================================================
# M-27: link authorization is per object type; BUILDING visibility for an
# owner requires owning ALL of its units.
# ===========================================================================
subprocess.run(["docker", "exec", "g102test-app", "sh", "-c",
                "mkdir -p /app/attachments/test && printf 'r3-file' > /app/attachments/test/r3.txt"],
               check=True)
content = b"r3-file"
status, file_body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/r3.txt", "original_name": "r3.txt",
    "mime_type": "text/plain", "size_bytes": len(content),
    "sha256": hashlib.sha256(content).hexdigest()})
file3 = file_body["id"] if status == 201 else 0
check("R3-27a evidence file registered", status == 201, str(file_body)[:160])
sql("""INSERT INTO leases (tenant_id, lease_code, unit_id, tenant_party_id, contract_type, start_date, rent_amount, common_fee_amount, deposit_amount, key_money_amount, payment_due_day, proration_rule, external_signature_status, status, created_by, updated_by) SELECT tenant_id, 'R3-DRAFT', unit_id, tenant_party_id, contract_type, start_date, rent_amount, common_fee_amount, deposit_amount, key_money_amount, payment_due_day, proration_rule, external_signature_status, 'DRAFT', 4, 4 FROM leases LIMIT 1""")
draft_lease = sql("SELECT id FROM leases WHERE status='DRAFT' ORDER BY id LIMIT 1")
check("R3-27b draft lease fixture exists (no conditional skip)", draft_lease != "",
      draft_lease)
if file3 and draft_lease:
    status, body = finance.call("POST", f"/api/rental/g102/files/{file3}/links", {
        "entity_type": "LEASE", "entity_id": int(draft_lease),
        "link_role": "EVIDENCE"})
    check("R3-27c hq_finance may NOT link a LEASE file (M-27-R1-R1)",
          status == 403, f"{status} {body}")
    status, body = manager.call("POST", f"/api/rental/g102/files/{file3}/links", {
        "entity_type": "LEASE", "entity_id": int(draft_lease),
        "link_role": "EVIDENCE"})
    check("R3-27d manager links a LEASE file 201", status == 201, f"{status} {body}")
    link3 = body["id"] if status == 201 else 0
    # M-32 rerun (R2F09, unconditional): unlink on a DRAFT lease is the
    # legal release path for an unconfirmed object.
    status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{link3}")
    check("R3-32a unlink on draft lease allowed (M-32, R2F09 rerun)",
          status == 200, f"{status} {body}")
    # M-32: a link on a CONFIRMED fact (ACTIVE management contract) is
    # locked against unlink.
    status, body = manager.call("POST", f"/api/rental/g102/files/{file3}/links", {
        "entity_type": "MANAGEMENT_CONTRACT", "entity_id": CID,
        "link_role": "EVIDENCE"})
    link_c = body["id"] if status == 201 else 0
    check("R3-32b manager links a contract file 201", status == 201, f"{status} {body}")
    if link_c:
        status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{link_c}")
        check("R3-32c unlink on confirmed contract fact blocked (M-32-R1-R1)",
              status == 422, f"{status} {body}")
# BUILDING owner scope: full ownership vs partial ownership.
b_full = sql("SELECT id FROM buildings ORDER BY id LIMIT 1")
b_part = sql(f"SELECT b.id FROM buildings b JOIN units u ON u.building_id=b.id WHERE b.id<>{b_full} GROUP BY b.id HAVING COUNT(*)>=2 ORDER BY b.id LIMIT 1")
check("R3-27e0 building fixtures exist (no conditional skip)", b_full != "" and b_part != "", f"full={b_full} part={b_part}")
if b_full:
    sql(f"UPDATE units SET owner_party_id={owner_party} WHERE building_id={b_full}")
other_party = int(sql(f"SELECT id FROM parties WHERE id<>{owner_party} ORDER BY id LIMIT 1"))
if b_part:
    min_u = sql(f"SELECT MIN(id) FROM units WHERE building_id={b_part}")
    sql(f"UPDATE units SET owner_party_id={owner_party} WHERE id={min_u}")
    sql(f"UPDATE units SET owner_party_id={other_party} WHERE building_id={b_part} AND id<>{min_u}")
if file3 and b_full:
    manager.call("POST", f"/api/rental/g102/files/{file3}/links", {
        "entity_type": "BUILDING", "entity_id": int(b_full),
        "link_role": "EVIDENCE", "visibility_class": "OWNER_VISIBLE"})
    status, body = owner.call("GET", f"/api/rental/g102/files/links?entity_type=BUILDING&entity_id={int(b_full)}")
    check("R3-27e owner of ALL units sees the BUILDING links (M-27-R1-R1)",
          status == 200 and len(body) >= 1, f"{status} {body}")
if file3 and b_part:
    manager.call("POST", f"/api/rental/g102/files/{file3}/links", {
        "entity_type": "BUILDING", "entity_id": int(b_part),
        "link_role": "EVIDENCE", "visibility_class": "OWNER_VISIBLE"})
    status, body = owner.call("GET", f"/api/rental/g102/files/links?entity_type=BUILDING&entity_id={int(b_part)}")
    check("R3-27f owner of only SOME units may NOT see the BUILDING links (M-27-R1-R1)",
          status == 403, f"{status} {body}")

# M-30: destination resolution at three time points -- registration
# status (ACTIVE/RETIRED) is not the same as historical validity.
# ===========================================================================
party30 = int(sql(f"SELECT id FROM parties WHERE id NOT IN ({cur_payee},{new_payee}) ORDER BY id LIMIT 1"))
dest_ids = []
for version, eff in ((1, "2026-01-01"), (2, "2027-06-01")):
    status, d = finance.call("POST", "/api/rental/g102/remittance-destinations", {
        "payee_party_id": party30, "bank_code": "0009", "branch_code": "009",
        "bank_account_type": "ORDINARY",
        "bank_account_number": f"100000{version}",
        "bank_account_holder": "テスト", "effective_from": eff})
    if status == 201:
        exec1.call("POST", f"/api/rental/g102/remittance-destinations/{d['id']}/confirm", {"version": d["version"]})
        dest_ids.append(d["id"])
check("R3-30a two destination versions confirmed", len(dest_ids) == 2,
      str(dest_ids))
if len(dest_ids) == 2:
    status, cur = finance.call(
        "GET", f"/api/rental/g102/remittance-destinations/current?payee_party_id={party30}&on=2026-06-01")
    check("R3-30b past date resolves version 1 (M-30-R1-R1)",
          status == 200 and cur.get("id") == dest_ids[0], f"{status} {cur}")
    status, cur = finance.call(
        "GET", f"/api/rental/g102/remittance-destinations/current?payee_party_id={party30}&on=2027-06-01")
    check("R3-30c effective date resolves version 2 (M-30-R1-R1)",
          status == 200 and cur.get("id") == dest_ids[1], f"{status} {cur}")
    status, cur = finance.call(
        "GET", f"/api/rental/g102/remittance-destinations/current?payee_party_id={party30}&on=2025-01-01")
    check("R3-30d date before any version has no destination (M-30)",
          status == 422, f"{status} {cur}")
    v1_status = sql(f"SELECT status FROM remittance_destinations WHERE id={dest_ids[0]}")
status, d3 = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": party30, "bank_code": "0009", "branch_code": "009",
    "bank_account_type": "ORDINARY",
    "bank_account_number": "1000003",
    "bank_account_holder": "テスト", "effective_from": "2026-06-01"})
if status == 201:
    exec1.call("POST", f"/api/rental/g102/remittance-destinations/{d3['id']}/confirm", {"version": d3["version"]})
v1_after = sql(f"SELECT status FROM remittance_destinations WHERE id={dest_ids[0]}")
status, cur = finance.call("GET", f"/api/rental/g102/remittance-destinations/current?payee_party_id={party30}&on=2026-03-01")
check("R3-30e superseded version is RETIRED yet still resolves historically (M-30-R1-R1)",
      v1_after == "RETIRED" and status == 200 and cur.get("id") == dest_ids[0],
      f"v1={v1_after} resolve={status} {cur}")
status, cur = finance.call("GET", f"/api/rental/g102/remittance-destinations/current?payee_party_id={party30}&on=2026-06-01")
check("R3-30f successor version resolves from its effective date (M-30)",
      status == 200 and cur.get("id") != dest_ids[0], f"{status} {cur}")

# ===========================================================================
# M-33: type validation sweep on open entry points
# ===========================================================================
status, body = finance.call("POST", "/api/rental/g102/fund-accounts/transfers", {
    "from_account_id": escrow_id, "to_account_id": company_id, "amount": 100,
    "posting_date": "2027-03-15", "reason": 123,
    "management_contract_id": 2, "idempotency_key": "r3-m33-a"})
check("R3-33a non-string reason rejected BY THE REASON TYPE GUARD (distinct accounts, M-38-R1-R1-R1)",
      status == 422 and "reason" in detail(body), f"{status} {body}")
status, batch33 = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R3-T", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r3 types", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": "700"}})
check("R3-33b0 string amount is stored at creation; enforcement is at reconcile", status == 201, str(batch33)[:120])
b33 = batch33["id"]
sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
        fund_account_id, payer_name, payment_source, received_date, amount,
        status, source_type, migration_batch_id, idempotency_key,
        created_by, updated_by)
        VALUES (1, 'R3-PAY-33', 2, {escrow_id}, 'fixture', 'BANK', '2026-11-15',
                700, 'UNALLOCATED', 'OPENING', {b33}, 'r3-pay-33', 4, 4)""")
pay33 = int(sql("SELECT id FROM payments WHERE payment_code='R3-PAY-33'"))
finance.call("POST", f"/api/rental/g102/migration-batches/{b33}/items", {
    "source_system": "LEGACY", "source_namespace": "payments",
    "source_record_key": "P-R3-33", "object_category": "PAYMENT",
    "source_amount": 700, "target_entity_type": "PAYMENT",
    "target_entity_id": pay33})
manager.call("POST", f"/api/rental/g102/migration-batches/{b33}/transition", {"action": "validate"})
exec1.call("POST", f"/api/rental/g102/migration-batches/{b33}/transition", {"action": "post"})
status, body = exec2.call("POST", f"/api/rental/g102/migration-batches/{b33}/transition", {"action": "reconcile"})
check("R3-33b string control_totals.amount rejected at reconcile 422 (M-33-R1-R1)",
      status == 422, f"{status} {body}")


# ===========================================================================
# M-38 (content, not counts): a rejected amendment leaves the contract
# row byte-identical.
# ===========================================================================
def contract_signature():
    return sql(f"""SELECT CONCAT(c.status, ':', c.terms_version, ':', c.payee_party_id,
                  c.settlement_cutoff_day, ':', c.remittance_day, ':', c.version,
                  ':amd=', (SELECT COUNT(*) FROM management_contract_amendments
                            WHERE contract_id=c.id),
                  ':tv=', (SELECT COALESCE(MAX(terms_version),0)
                           FROM contract_terms_versions WHERE contract_id=c.id))
                  FROM management_contracts c WHERE c.id={CID}""")


sig_before = contract_signature()
status, body = manager.call("POST", f"/api/rental/g102/management-contracts/{CID}/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 9},
    "reason": "r3-m38", "effective_date": "2026-11-20"})
sig_after = contract_signature()
check("R3-38a rejected amendment (FINALIZED month) has zero side effects on contract + amendments + terms versions (M-38-R1-R1-R1)",
      status == 422 and sig_before == sig_after,
      f"{status} {sig_before} -> {sig_after}")

# ===========================================================================
# M-24 (startup refusal): demote a CHECK to NOT ENFORCED; the candidate
# must refuse to start. Restore and verify recovery. LAST section: it
# restarts the app container.
# ===========================================================================
clause = sql("""SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS
                WHERE CONSTRAINT_SCHEMA=DATABASE()
                  AND CONSTRAINT_NAME='ck_g102_mfd_status'""")
sql("ALTER TABLE management_fee_deductions DROP CHECK ck_g102_mfd_status")
sql(f"ALTER TABLE management_fee_deductions ADD CONSTRAINT ck_g102_mfd_status "
    f"CHECK (effective_status IN ('CANDIDATE','EFFECTIVE')) NOT ENFORCED")
subprocess.run(["docker", "restart", "g102test-app"], capture_output=True)


def health_code():
    return subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
         "http://127.0.0.1:18299/api/health"],
        capture_output=True, text=True).stdout.strip()


def app_logs():
    out = subprocess.run(["docker", "logs", "g102test-app"],
                         capture_output=True, text=True)
    return out.stdout + out.stderr


def wait_health(want_ok, seconds=90):
    """M-24-R1-R1-R1: a refusal is proven by (a) the explicit startup
    refusal in the container log naming the demoted CHECK, (b) the
    container being exited/restarting, and (c) health NEVER answering
    200 across a sustained window -- a single failed probe proves
    nothing (that was the old false-positive)."""
    deadline = time.time() + seconds
    if want_ok:
        while time.time() < deadline:
            if health_code() == "200":
                return True
            time.sleep(3)
        return False
    down_since = None
    while time.time() < deadline:
        code = health_code()
        if code == "200":
            down_since = None
        elif down_since is None:
            down_since = time.time()
        state = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Status}}", "g102test-app"],
            capture_output=True, text=True).stdout.strip()
        if (down_since is not None and time.time() - down_since >= 6
                and state in ("exited", "restarting")
                and "NOT ENFORCED" in app_logs()):
            return True
        time.sleep(2)
    return False


check("R3-24d candidate refuses to start with a NOT ENFORCED check: refusal log + exited container + sustained non-service (M-24-R1-R1-R1)",
      wait_health(False, 90))
sql("ALTER TABLE management_fee_deductions DROP CHECK ck_g102_mfd_status")
sql(f"ALTER TABLE management_fee_deductions ADD CONSTRAINT ck_g102_mfd_status "
    f"CHECK (effective_status IN ('CANDIDATE','EFFECTIVE')) ENFORCED")
subprocess.run(["docker", "restart", "g102test-app"], capture_output=True)
check("R3-24e candidate healthy again after restoring ENFORCED",
      wait_health(True, 120))
# Generated-column expression tamper: an actual startup refusal naming
# the generation expression (not a source-string existence check).
sql("""ALTER TABLE migration_batch_items MODIFY root_identity_key
       VARCHAR(400) GENERATED ALWAYS AS
       (CASE WHEN item_role='ROOT' THEN CONCAT(source_identity_key, ':X') END)
       STORED""")
subprocess.run(["docker", "restart", "g102test-app"], capture_output=True)
_gen_deadline = time.time() + 90
_gen_refused = False
while time.time() < _gen_deadline:
    if "generation expression" in app_logs() and health_code() != "200":
        _gen_refused = True
        break
    time.sleep(2)
check("R3-24f tampered generated-column expression refuses startup, naming the expression (M-24-R1-R1-R1)",
      _gen_refused)
sql("""ALTER TABLE migration_batch_items MODIFY root_identity_key
       VARCHAR(400) GENERATED ALWAYS AS
       (CASE WHEN item_role='ROOT' THEN source_identity_key END) STORED""")
subprocess.run(["docker", "restart", "g102test-app"], capture_output=True)
check("R3-24g candidate healthy again after restoring the generated expression",
      wait_health(True, 120))

print(f"FAILURES: {len(FAILURES)}")
for name in FAILURES:
    print("FAILED:", name)
sys.exit(1 if FAILURES else 0)
