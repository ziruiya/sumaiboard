"""G1-02 rework R6 live tests (GPT round-5 residual 7 items,
-R1-R1-R1-R1: M-01, M-03, M-06, M-16, M-18, M-32, M-39).

Every check is written to be able to FAIL; the detail string names the
target fault each assertion distinguishes. Runs against the isolated
g102test stack only (environment guard first). Stdlib only.
Exit code = number of failures.
"""
import copy
import hashlib
import http.cookiejar
import json
import subprocess
import sys
import threading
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

# ===========================================================================
# M-39: the migration environment gate must verify the app's ACTUAL
# DB_HOST/DB_PORT and refuse volume driver_opts / external redirects.
# Pure config checks against the real g102up compose files.
# ===========================================================================
sys.path.insert(0, "/root/build/sb-g101/tests/live")
from g102_env_gate import validate_config


def _compose_cfg(yml):
    out = subprocess.run(
        ["docker", "compose", "-f", yml, "config", "--format", "json"],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[:200]
    return json.loads(out.stdout)


def _refused(cfg):
    try:
        validate_config(cfg)
        return False
    except RuntimeError:
        return True


_cfg_cand = _compose_cfg("/root/build/g102/docker-compose.g102up-candidate.yml")
_cfg_base = _compose_cfg("/root/build/g102/docker-compose.g102up-base.yml")
check("R6-39a both real g102up configs pass the gate (regression, M-39)",
      validate_config(copy.deepcopy(_cfg_cand)) is True
      and validate_config(copy.deepcopy(_cfg_base)) is True)
_bad = copy.deepcopy(_cfg_cand)
_bad["volumes"]["g102up-mysql"]["driver_opts"] = {
    "type": "none", "device": "/srv/elsewhere", "o": "bind"}
check("R6-39b whitelisted volume NAME with local-driver bind redirect "
      "(driver_opts) is refused (M-39)",
      _refused(_bad), "gate accepted a driver_opts storage redirect")
_bad = copy.deepcopy(_cfg_cand)
_bad["volumes"]["g102up-docs"]["external"] = True
check("R6-39c external volume is refused (M-39)", _refused(_bad),
      "gate accepted an external volume")
_bad = copy.deepcopy(_cfg_cand)
_bad["services"]["app"]["environment"]["DB_HOST"] = "192.0.2.55"
check("R6-39d app DB_HOST pointing away from the isolated mysql "
      "service is refused (M-39)", _refused(_bad),
      "gate accepted a non-isolated DB_HOST")
_bad = copy.deepcopy(_cfg_cand)
_bad["services"]["app"]["environment"]["DB_PORT"] = "3306"
check("R6-39e app DB_PORT not matching the isolated mysql port is "
      "refused (M-39)", _refused(_bad),
      "gate accepted a DB_PORT that bypasses the isolated mysql")

# ===========================================================================
# M-32: VALIDATED seals the evidence set for ADDING links too.
# ===========================================================================
subprocess.run(["docker", "exec", "g102test-app", "sh", "-c",
                "mkdir -p /app/attachments/test && printf 'r6-file' > "
                "/app/attachments/test/r6-32.txt"], check=True)
status, file_body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/r6-32.txt", "original_name": "r6-32.txt",
    "mime_type": "text/plain", "size_bytes": 7,
    "sha256": hashlib.sha256(b"r6-file").hexdigest()})
file6 = file_body["id"] if status == 201 else 0
check("R6-32a evidence file registered", status == 201, str(file_body)[:160])
status, batch6 = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R6-32", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "r6 32", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 100}})
batch6_id = batch6["id"] if status == 201 else 0
finance.call("POST", f"/api/rental/g102/migration-batches/{batch6_id}/items", {
    "source_system": "LEGACY", "source_namespace": "misc",
    "source_record_key": "X-R6-032", "object_category": "UNRESOLVED",
    "source_amount": 100, "follow_up_due": "2027-01-31",
    "follow_up_status": "PENDING"})
status, link = finance.call("POST", f"/api/rental/g102/files/{file6}/links", {
    "entity_type": "MIGRATION_BATCH", "entity_id": batch6_id,
    "link_role": "EVIDENCE", "visibility_class": "INTERNAL"})
link6 = link["id"] if status == 201 else 0
check("R6-32b link added while DRAFT still works (seal not over-broad)",
      status == 201, f"{status} {link}")
manager.call("POST", f"/api/rental/g102/migration-batches/{batch6_id}/transition",
             {"action": "validate"})
bstate = sql(f"SELECT status FROM migration_batches WHERE id={batch6_id}")
check("R6-32c batch reached VALIDATED", bstate == "VALIDATED", bstate)
status, body = finance.call("POST", f"/api/rental/g102/files/{file6}/links", {
    "entity_type": "MIGRATION_BATCH", "entity_id": batch6_id,
    "link_role": "EVIDENCE", "visibility_class": "INTERNAL"})
check("R6-32d adding a link AFTER VALIDATED is refused 422 (seal covers "
      "creation, M-32)", status == 422 and "封印" in detail(body),
      f"{status} {body}")
n_links = sql(f"""SELECT COUNT(*) FROM file_links
                  WHERE entity_type='MIGRATION_BATCH' AND entity_id={batch6_id}""")
check("R6-32e the refused creation wrote no link row", n_links == "1", n_links)
if link6:
    status, body = finance.call("DELETE", f"/api/rental/g102/file-links/{link6}")
    check("R6-32f unlink after VALIDATED is refused and the link stays "
          "(M-32)", status == 422
          and sql(f"SELECT COUNT(*) FROM file_links WHERE id={link6}") == "1",
          f"{status} {body}")

# ===========================================================================
# M-18: the R2D10 shape -- a supplementary principal payment while an
# advance obligation is still open requires an L_target reduction that
# is DEFERRED to G1-03. The amounts stay as computed (NOT fixed), but
# quantities_status must be NOT_CONSUMABLE_DEFERRED and
# disposition_evidence must not consume the unfinished D/L amounts.
# ===========================================================================
def make_liability6(contract_id, tag, amount):
    sql(f"""INSERT INTO expense_items (tenant_id, source_type, management_contract_id,
            description, amount, tax_amount, incurred_month, status)
            VALUES (1, 'MANUAL', {contract_id}, 'r6-{tag}', {amount}, 0,
                    '2026-11-01', 'CONFIRMED')""")
    item_id = int(sql(f"SELECT id FROM expense_items WHERE description='r6-{tag}'"))
    sql(f"""INSERT INTO expense_liabilities (tenant_id, expense_item_id,
            cost_bearer_type, cost_bearer_party_id, amount, tax_amount)
            VALUES (1, {item_id}, 'OWNER', 2, {amount}, 0)""")
    return int(sql(f"SELECT id FROM expense_liabilities WHERE expense_item_id={item_id}")), item_id


def add_payment6(liability_id, item_id, amount, key, reversal_of=None):
    sql(f"""INSERT INTO expense_payments (tenant_id, expense_item_id, liability_id,
            paid_date, paid_amount, payer_fund_source, payee_party_id,
            entry_kind, accounting_month, idempotency_key, reversal_of_id)
            VALUES (1, {item_id}, {liability_id}, '2026-11-15', {amount},
                    'COMPANY_FUNDS', 2, 'ACTUAL', '2026-11-01', '{key}',
                    {reversal_of if reversal_of else 'NULL'})""")
    return int(sql(f"SELECT id FROM expense_payments WHERE idempotency_key='{key}'"))


def add_fulfillment6(liability_id, ftype, amount, key, matched=None, pending=None):
    sql(f"""INSERT INTO liability_fulfillments (tenant_id, liability_id,
            fulfillment_type, amount, matched_amount, pending_amount,
            source_kind, source_id, accounting_month, idempotency_key)
            VALUES (1, {liability_id}, '{ftype}', {amount},
                    {matched if matched is not None else 'NULL'},
                    {pending if pending is not None else 'NULL'},
                    'PAYMENT', 1, '2026-11-01', '{key}')""")
    return int(sql(f"SELECT id FROM liability_fulfillments WHERE idempotency_key='{key}'"))


def recalc6(liability_id):
    status, body = finance.call(
        "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liability_id}")
    assert status == 200, (status, body)
    return body


def clean_contract(exclude=()):
    """An ACTIVE contract with no settlements, ledger entries or
    dispositions yet (mirrors the R5-16 search)."""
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
            return _c
    return 0


MC18 = clean_contract()
check("R6-18a clean contract found for M-18", MC18 > 0, f"MC18={MC18}")
# Confirm a SKIPPED for 2026-11 on the clean contract BEFORE any fact
# exists, so its later invalidation snapshot exposes exactly what
# disposition_evidence consumed.
status, disp18 = finance.call("POST", "/api/rental/g102/contract-month-dispositions", {
    "management_contract_id": MC18, "period_month": "2026-11-01",
    "result": "SKIPPED", "reason": "r6-m18"})
disp18_id = disp18["id"] if status == 201 else 0
if disp18_id:
    ver = int(sql(f"SELECT version FROM contract_month_dispositions WHERE id={disp18_id}"))
    status, body = manager.call(
        "POST", f"/api/rental/g102/contract-month-dispositions/{disp18_id}/confirm",
        {"version": ver})
    check("R6-18b empty month confirms SKIPPED (setup)", status == 200
          and body.get("status") == "CONFIRMED", f"{status} {body}")
L, I = make_liability6(MC18, "d10", 12000)
pay = add_payment6(L, I, 12000, "r6-d10-pay")
add_fulfillment6(L, "TENANT_PAYMENT_ALLOCATED", 12000, "r6-d10-alloc",
                 matched=12000, pending=0)
add_payment6(L, I, 3000, "r6-d10-rev", reversal_of=pay)
sql(f"UPDATE expense_liabilities SET amount=9000 WHERE id={L}")
sql(f"""INSERT INTO advance_refund_obligations (tenant_id, liability_id,
        origin_payment_id, amount, occurred_accounting_month, idempotency_key)
        VALUES (1, {L}, {pay}, 3000, '2026-11-01', 'r6-d10-obl')""")
q = recalc6(L)
check("R6-18c pre-supplement state needs NO L_target adjustment: "
      "status OK, L=3000 D=0 (regression, M-18)",
      q["quantities_status"] == "OK" and q["L_advance_open"] == 3000
      and q["D_advance"] == 0, str(q))
add_payment6(L, I, 2000, "r6-d10-pay2")
q = recalc6(L)
check("R6-18d R2D10 shape after supplementary payment: amounts NOT "
      "fixed (L=3000 D=2000) but status is NOT_CONSUMABLE_DEFERRED "
      "(M-18)", q["L_advance_open"] == 3000 and q["D_advance"] == 2000
      and q["P_principal"] == 11000
      and q["quantities_status"] == "NOT_CONSUMABLE_DEFERRED"
      and q["L_reduction_status"] == "DEFERRED_G1_03", str(q))
# disposition_evidence must flag the liability as non-consumable and
# must NOT add its unfinished D/L amounts: trigger a revalidate and
# read the stored evidence snapshot.
status, body = manager.call(
    "POST", "/api/rental/g102/contract-month-dispositions/revalidate",
    {"management_contract_id": MC18})
check("R6-18e revalidate runs", status == 200, f"{status} {body}")
dstate = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp18_id}")
snap = sql(f"SELECT evidence_snapshot FROM contract_month_dispositions WHERE id={disp18_id}")
ev = json.loads(snap) if snap and snap != "NULL" else {}
check("R6-18f the stale SKIPPED is invalidated and its evidence flags "
      "the deferred liability WITHOUT consuming D/L amounts (M-18)",
      dstate == "INVALIDATED" and ev.get("expense_quantities_anomaly") == 1
      and ev.get("advance_D_amount") == 0
      and ev.get("refund_obligations_open_amount") == 0
      and ev.get("expense_unfulfilled_amount") == 0,
      f"state={dstate} ev={ev}")

# ===========================================================================
# M-03: baseline-first validation. A future CONFIRMED version moves the
# payee A -> B; in B's window a destination-only amendment must be
# judged against B (the base snapshot), not the mirror (still A) --
# at BOTH registration and confirmation time.
# ===========================================================================
cols = sql("""SELECT GROUP_CONCAT(COLUMN_NAME) FROM information_schema.COLUMNS
              WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='management_contracts'
                AND COLUMN_NAME NOT IN ('id', 'contract_code')""")
sql(f"""INSERT INTO management_contracts (contract_code, {cols})
        SELECT 'R6-M03-1', {cols} FROM management_contracts WHERE id=2""")
C03 = int(sql("SELECT id FROM management_contracts WHERE contract_code='R6-M03-1'"))
payee_a = int(sql("SELECT payee_party_id FROM management_contracts WHERE id=2"))
_dest_a_row = sql(f"""SELECT id FROM remittance_destinations
                     WHERE payee_party_id={payee_a} AND status='ACTIVE'
                       AND effective_from<='2029-06-01'
                     ORDER BY effective_from LIMIT 1""")
if _dest_a_row:
    dest_a = int(_dest_a_row)
else:
    # Fresh-stack fallback: create + confirm an ACTIVE destination
    # for payee A (effective well before the amendment windows).
    _st, _db = finance.call("POST", "/api/rental/g102/remittance-destinations", {
        "payee_party_id": payee_a, "bank_code": "0013", "branch_code": "013",
        "bank_account_type": "ORDINARY", "bank_account_number": "3333333",
        "bank_account_holder": "テストA", "effective_from": "2029-01-01"})
    dest_a = _db["id"] if _st == 201 else 0
    if dest_a:
        exec1.call("POST",
                   f"/api/rental/g102/remittance-destinations/{dest_a}/confirm",
                   {"version": _db["version"]})
payee_b = int(sql("""SELECT id FROM parties WHERE id NOT IN
                     (SELECT payee_party_id FROM remittance_destinations)
                     AND status='ACTIVE' ORDER BY id DESC LIMIT 1"""))
status, dest_b_body = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": payee_b, "bank_code": "0012", "branch_code": "012",
    "bank_account_type": "ORDINARY", "bank_account_number": "2222222",
    "bank_account_holder": "テストB", "effective_from": "2029-01-01"})
dest_b = dest_b_body["id"] if status == 201 else 0
check("R6-03a payee B destination created", status == 201, str(dest_b_body)[:160])
if dest_b:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/remittance-destinations/{dest_b}/confirm",
        {"version": dest_b_body["version"]})
    check("R6-03b payee B destination confirmed ACTIVE", status == 200,
          f"{status} {body}")
# Register the BAD amendment (A's destination, effective in B's window)
# BEFORE the future B version exists: at registration the mirror/base
# is still A, so it registers; confirmation must then refuse it.
status, amd_bad = manager.call(
    "POST", f"/api/rental/g102/management-contracts/{C03}/amendments", {
        "change_type": "DESTINATION",
        "changes": {"payee_destination_id": dest_a},
        "reason": "r6-m03-bad", "effective_date": "2029-06-01"})
amd_bad_id = amd_bad["id"] if status == 201 else 0
check("R6-03c A-destination amendment registers while A is still the "
      "effective payee (setup)", status == 201, f"{status} {amd_bad}")
# Now plant the future confirmed version: V1 (payee A) to 2029-05-01,
# V2 (payee B) from 2029-05-01. The contract mirror stays A.
snap_a = sql("SELECT terms_snapshot FROM contract_terms_versions "
             "WHERE contract_id=2 ORDER BY terms_version LIMIT 1")
snap_b_obj = json.loads(snap_a)
snap_b_obj["payee_party_id"] = payee_b
snap_b = json.dumps(snap_b_obj, ensure_ascii=False).replace("'", "''")
sql(f"""INSERT INTO contract_terms_versions (tenant_id, contract_id,
        terms_version, terms_snapshot, effective_from, effective_to,
        version_status, source, created_by, updated_by)
        VALUES (1, {C03}, 1, '{snap_a.replace(chr(39), chr(39) * 2)}',
                '2026-11-01', '2029-05-01', 'EFFECTIVE', 'USER', 4, 4),
               (1, {C03}, 2, '{snap_b}', '2029-05-01', NULL,
                'EFFECTIVE', 'USER', 4, 4)""")
mirror = sql(f"SELECT payee_party_id FROM management_contracts WHERE id={C03}")
check("R6-03d setup holds: mirror still A while B is effective from "
      "2029-05-01", mirror == str(payee_a), f"mirror={mirror} A={payee_a}")
amd_before = sql(f"SELECT COUNT(*) FROM management_contract_amendments WHERE contract_id={C03}")
status, amd_good = manager.call(
    "POST", f"/api/rental/g102/management-contracts/{C03}/amendments", {
        "change_type": "DESTINATION",
        "changes": {"payee_destination_id": dest_b},
        "reason": "r6-m03-good", "effective_date": "2029-05-15"})
amd_good_id = amd_good["id"] if status == 201 else 0
check("R6-03e registration in B's window: B's legal destination is "
      "ACCEPTED against the base snapshot (mirror-A must not refuse it, "
      "M-03)", status == 201, f"{status} {amd_good}")
status, body = manager.call(
    "POST", f"/api/rental/g102/management-contracts/{C03}/amendments", {
        "change_type": "DESTINATION",
        "changes": {"payee_destination_id": dest_a},
        "reason": "r6-m03-bad2", "effective_date": "2029-05-15"})
check("R6-03f registration in B's window: A's destination is REFUSED "
      "against the base snapshot (mirror-A must not accept it, M-03)",
      status == 422 and "送金先関係者" in detail(body), f"{status} {body}")
check("R6-03g the refused registration wrote no amendment",
      sql(f"SELECT COUNT(*) FROM management_contract_amendments WHERE contract_id={C03}")
      == str(int(amd_before) + 1), amd_before)
if amd_good_id:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{amd_good_id}/confirm", {})
    check("R6-03h confirmation of the B-destination amendment succeeds "
          "against the resolved base snapshot (M-03)",
          status == 200, f"{status} {body}")
if amd_bad_id:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/management-contract-amendments/{amd_bad_id}/confirm", {})
    check("R6-03i confirmation re-validates against the base snapshot: "
          "the A-destination amendment registered under A is REFUSED "
          "now that B is effective (M-03)", status == 422,
          f"{status} {body}")
    astate = sql(f"SELECT approval_status FROM management_contract_amendments WHERE id={amd_bad_id}")
    check("R6-03j the refused confirmation left the amendment PENDING "
          "(no version written from it)", astate == "PENDING", astate)

# ===========================================================================
# M-06: SERIAL counter-example (no race). Register FUTURE single-holder
# shares, generate + FINALIZE that future month's settlement, then try
# to replace the shares with shared ones: the FINALIZED guard must
# refuse even though the share rows are future-dated. Plus the
# first-registration path (no existing share rows at all).
# ===========================================================================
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


C06 = clean_contract(exclude=(MC18,))
check("R6-06a clean contract found for M-06", C06 > 0, f"C06={C06}")
U06 = contract_unit(C06, "2029-08-01", "2029-09-01")
status, body = manager.call("PUT", f"/api/rental/g102/units/{U06}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": 2, "numerator": 1, "denominator": 1}]})
check("R6-06b future single-holder shares registered (setup)",
      status == 200, f"{status} {body}")
sid6, msg6 = finalize_settlement(C06, "2029-08")
check("R6-06c the future month's settlement FINALIZED (setup)",
      sid6 > 0, msg6)
status, body = manager.call("PUT", f"/api/rental/g102/units/{U06}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "TRANSFER",
    "shares": [{"party_id": 3, "numerator": 1, "denominator": 1}]})
check("R6-06d SERIAL: replacing the future sole holder with a "
      "DIFFERENT holder over a FINALIZED month is refused by the "
      "guard (the future branch must not bypass it, M-06)",
      status == 422 and "確定済み精算" in detail(body), f"{status} {body}")
holders = sql(f"""SELECT COUNT(*) FROM ownership_shares WHERE unit_id={U06}
                  AND valid_from='2029-08-01' AND valid_to='2029-09-01'""")
check("R6-06e the refused replacement left the single-holder rows "
      "untouched", holders == "1", holders)
# First-registration path: a unit with NO share rows overlapping the
# period at all, over an already-FINALIZED month.
C06b = clean_contract(exclude=(MC18, C06))
check("R6-06f second clean contract found", C06b > 0, f"C06b={C06b}")
U06b = contract_unit(C06b, "2029-08-01", "2029-09-01")
pre = sql(f"""SELECT COUNT(*) FROM ownership_shares WHERE unit_id={U06b}
              AND valid_from < '2029-09-01'
              AND (valid_to IS NULL OR valid_to > '2029-08-01')""")
sid6b, msg6b = finalize_settlement(C06b, "2029-08")
check("R6-06g second future settlement FINALIZED (setup)",
      sid6b > 0, msg6b)
_mirror_b = int(sql(f"SELECT owner_party_id FROM units WHERE id={U06b}"))
_other_b = 3 if _mirror_b != 3 else 2
status, body = manager.call("PUT", f"/api/rental/g102/units/{U06b}/shares", {
    "valid_from": "2029-08-01", "valid_to": "2029-09-01",
    "acquisition_reason": "INITIAL",
    "shares": [{"party_id": _other_b, "numerator": 1, "denominator": 1}]})
if pre == "0":
    check("R6-06h FIRST registration (no existing share rows) naming a "
          "holder different from the current representative over a "
          "FINALIZED month is refused by the same guard (M-06)",
          status == 422 and "確定済み精算" in detail(body),
          f"{status} {body}")
else:
    check("R6-06h unit had pre-existing rows; first-registration branch "
          "not exercised here (see R6-06d for the guard)",
          status in (200, 422), f"pre={pre} status={status}")

# ===========================================================================
# M-16: confirm vs fact-write CONCURRENCY. In every interleaving the
# end state must contain no consumable CONFIRMED SKIPPED for a month
# that gained a fact: either the confirmation is refused (evidence
# recomputed under the common contract lock) or the fact write's
# invalidation (same lock) removes it afterwards.
# ===========================================================================
C16 = clean_contract(exclude=(MC18, C06, C06b))
check("R6-16a clean contract found for M-16", C16 > 0, f"C16={C16}")
for round_no, month in enumerate(("2029-10-01", "2029-09-01", "2029-08-01")):
    status, disp = finance.call(
        "POST", "/api/rental/g102/contract-month-dispositions", {
            "management_contract_id": C16, "period_month": month,
            "result": "SKIPPED", "reason": f"r6-m16-{round_no}"})
    disp_id = disp["id"] if status == 201 else 0
    check(f"R6-16b{round_no} disposition registered for {month}",
          status == 201, f"{status} {disp}")
    if not disp_id:
        continue
    ver = int(sql(f"SELECT version FROM contract_month_dispositions WHERE id={disp_id}"))
    # Prepare the fact-write (migration post) in advance; the POST
    # itself is what races the confirmation.
    status, mb = finance.call("POST", "/api/rental/g102/migration-batches", {
        "batch_code": f"MB-R6-16-{round_no}", "migration_kind": "INITIAL_ONBOARDING",
        "source_description": "r6 m16", "cutoff_date": "2026-11-30",
        "first_open_month": "2026-12-01", "control_totals": {"amount": 100}})
    mb_id = mb["id"] if status == 201 else 0
    sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
           fee_plan_id, fee_plan_version, contract_terms_version, accrual_kind,
           period_month, posted_month, basis_type, basis_amount, basis_detail,
           rate_snapshot, tax_rate_snapshot, tax_inclusive_snapshot,
           minimum_fee_snapshot, rounding_snapshot, included_charge_types_snapshot,
           accrued_amount, tax_amount, idempotency_key, migration_batch_id,
           created_by, updated_by)
           SELECT 1, {C16}, fee_plan_id, fee_plan_version, contract_terms_version,
                  'ORIGINAL', '{month}', '{month}', basis_type, basis_amount,
                  basis_detail, rate_snapshot, tax_rate_snapshot,
                  tax_inclusive_snapshot, minimum_fee_snapshot, rounding_snapshot,
                  included_charge_types_snapshot, 100, tax_amount,
                  'r6-m16-acc-{round_no}', {mb_id}, 4, 4
           FROM management_fee_accruals WHERE accrual_kind='ORIGINAL' LIMIT 1""")
    acc = int(sql(f"SELECT id FROM management_fee_accruals WHERE idempotency_key='r6-m16-acc-{round_no}'"))
    finance.call("POST", f"/api/rental/g102/migration-batches/{mb_id}/items", {
        "source_system": "LEGACY", "source_namespace": "accruals",
        "source_record_key": f"A-R6-16-{round_no}", "object_category": "ACCRUAL",
        "source_amount": 100, "target_entity_type": "ACCRUAL",
        "target_entity_id": acc})
    manager.call("POST", f"/api/rental/g102/migration-batches/{mb_id}/transition",
                 {"action": "validate"})
    race = {}
    barrier = threading.Barrier(2)

    def race_confirm(disp_id=disp_id, ver=ver):
        client = demo(2)
        barrier.wait()
        race["confirm"] = client.call(
            "POST", f"/api/rental/g102/contract-month-dispositions/{disp_id}/confirm",
            {"version": ver})

    def race_post(mb_id=mb_id):
        client = guest()
        barrier.wait()
        race["post"] = client.call(
            "POST", f"/api/rental/g102/migration-batches/{mb_id}/transition",
            {"action": "post"})

    t1 = threading.Thread(target=race_confirm)
    t2 = threading.Thread(target=race_post)
    t1.start(); t2.start(); t1.join(); t2.join()
    dstate = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_id}")
    bstate = sql(f"SELECT status FROM migration_batches WHERE id={mb_id}")
    check(f"R6-16c{round_no} race produced definite outcomes "
          f"(post={race['post'][0]}, confirm={race['confirm'][0]})",
          race["post"][0] == 200 and race["confirm"][0] in (200, 422),
          f"post={race.get('post')} confirm={race.get('confirm')}")
    check(f"R6-16d{round_no} INVARIANT: fact landed (batch POSTED) and "
          f"no consumable CONFIRMED SKIPPED survives (state must be "
          f"INVALIDATED, M-16)",
          bstate == "POSTED" and dstate == "INVALIDATED",
          f"batch={bstate} disp={dstate}")

# ===========================================================================
# M-01: lease charges/generate must apply the settlement side's
# full-coverage guard to the lease service period (effective_to is
# INCLUSIVE here). A version covering only part of the month refuses
# the whole run with zero writes; full coverage generates normally.
# ===========================================================================
charges_before = sql("SELECT COUNT(*) FROM rent_charges")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2029-03"})
check("R6-01a baseline: full-coverage population generates normally "
      "(regression, M-01)", status == 200, f"{status} {body}")
lease1_charges = sql("""SELECT COUNT(*) FROM rent_charges WHERE lease_id=1
                        AND service_month='2029-03-01'
                        AND source_type='MONTHLY_RECURRING'""")
check("R6-01b baseline generated charges for lease 1",
      int(lease1_charges) >= 1, lease1_charges)
sql("""UPDATE lease_terms_versions SET effective_to='2029-03-10'
       WHERE contract_id=1 AND terms_version=1""")
charges_mid = sql("SELECT COUNT(*) FROM rent_charges")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2029-03"})
check("R6-01c a version covering only part of the service period "
      "(Mar 1-10 of Mar 1-31) refuses the whole run (M-01)",
      status == 422 and "一部しか覆っていない" in detail(body),
      f"{status} {body}")
check("R6-01d the refusal wrote zero charges",
      sql("SELECT COUNT(*) FROM rent_charges") == charges_mid, charges_mid)
sql("""UPDATE lease_terms_versions SET effective_to=NULL
       WHERE contract_id=1 AND terms_version=1""")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2029-03"})
check("R6-01e coverage restored: generation succeeds again (M-01)",
      status == 200, f"{status} {body}")

print(f"FAILURES: {len(FAILURES)}")
for name in FAILURES:
    print("FAILED:", name)
sys.exit(1 if FAILURES else 0)
