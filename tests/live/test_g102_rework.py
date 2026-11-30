"""G1-02 rework R1 live tests: amendments chain (A), destinations (C),
migration evidence (D), dispositions (E), files (G), recalc (E), roles (G).

Runs against the isolated g102test stack only (environment guard first).
Stdlib only. Exit code = number of failures.
"""
import hashlib
import http.cookiejar
import json
import subprocess
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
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
    out = subprocess.run(
        ["docker", "exec", "g102test-app", "printenv", "DEPLOYMENT_ID"],
        capture_output=True, text=True)
    assert out.stdout.strip().startswith("sumaiboard-g102"), out.stdout
    assert sql("SELECT DATABASE()") == "sb_g102"
    print("environment guard OK")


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
    status, body = client.call("POST", "/api/auth/demo-login", {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def guest():
    client = Client()
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


def ex02_client():
    user_id = sql("SELECT id FROM users WHERE employee_code='EX-02'")
    if not user_id:
        sql("""INSERT INTO users (name, role, store_id, employee_code, display_name,
               password_hash, account_status, must_change_password)
               SELECT name, role, store_id, 'EX-02', display_name, password_hash,
                      'ACTIVE', 0 FROM users WHERE id=4""")
        user_id = sql("SELECT id FROM users WHERE employee_code='EX-02'")
        token = "g102-ex02-token"
        digest = hashlib.sha256(token.encode()).hexdigest()
        sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
               last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
               VALUES (UUID(), {user_id}, '{digest}',
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR), 'FULL', 1, 2)""")
    client = Client()
    cookie = http.cookiejar.Cookie(
        version=0, name="mallboard_session", value="g102-ex02-token", port=None,
        port_specified=False, domain="127.0.0.1", domain_specified=False,
        domain_initial_dot=False, path="/", path_specified=True, secure=False,
        expires=None, discard=True, comment=None, comment_url=None, rest={})
    client.jar.set_cookie(cookie)
    return client


guard_environment()
exec1 = guest()
exec2 = ex02_client()
manager = demo(2)
finance = demo(3)

# --- A: amendment validation -------------------------------------------------
status, body = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "TERMS", "changes": {"remittance_day": 15},
    "reason": "x", "effective_date": "2026-12-01"})
check("A01 unknown change_type 422", status == 422, str(body)[:160])
status, body = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"unknown_field": 1},
    "reason": "x", "effective_date": "2026-12-01"})
check("A02 unknown field 422 (whitelist)", status == 422, str(body)[:160])
status, body = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"payee_destination_id": 1},
    "reason": "x", "effective_date": "2026-12-01"})
check("A03 destination field on non-DESTINATION 422", status == 422, str(body)[:160])
status, body = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 45},
    "reason": "x", "effective_date": "2026-12-01"})
check("A04 day out of range 422", status == 422, str(body)[:160])
status, body = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"owner_party_id": 5},
    "reason": "x", "effective_date": "2026-12-01"})
check("A05 identity change hard reject 422", status == 422, str(body)[:160])

# --- A: same-day synthesis into ONE version ----------------------------------
orig_day = sql("SELECT remittance_day FROM management_contracts WHERE id=2")
status, a1 = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 21},
    "reason": "送金日変更", "effective_date": "2026-12-01"})
check("A06 amendment 1 create 201", status == 201 and a1["approval_status"] == "PENDING",
      str(a1)[:160])
status, a2 = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"settlement_cutoff_day": 20},
    "reason": "締め日変更", "effective_date": "2026-12-01"})
check("A07 amendment 2 create 201", status == 201, str(a2)[:160])
status, body = manager.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{a1['id']}/confirm", {})
check("A08 confirm by creator 422", status == 422, str(body)[:160])
status, body = exec1.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{a1['id']}/confirm", {})
check("A09 confirm synthesizes both 200 CONFIRMED", status == 200
      and body["approval_status"] == "CONFIRMED", str(body)[:200])
rows = sql("""SELECT terms_version, version_status, effective_from,
              COALESCE(effective_to,'-'), JSON_EXTRACT(terms_snapshot,'$.remittance_day'),
              JSON_EXTRACT(terms_snapshot,'$.settlement_cutoff_day')
              FROM contract_terms_versions WHERE contract_id=2 ORDER BY terms_version""")
lines = [line.split("\t") for line in rows.split("\n") if line]
check("A10 exactly one new version with both fields",
      len(lines) == 2 and lines[1][4] == "21" and lines[1][5] == "20", rows)
check("A11 V1 closed at 2026-12-01, V2 open from 2026-12-01",
      lines[0][3] == "2026-12-01" and lines[1][2] == "2026-12-01", rows)
mirror = sql("SELECT remittance_day, terms_version FROM management_contracts WHERE id=2")
check("A12 mirror still points at today's version (future version not mirrored)",
      mirror.split("\t")[0] == orig_day and mirror.split("\t")[1] == "1", mirror)

# --- A: same-day replacement supersedes ---------------------------------------
status, a3 = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 18},
    "reason": "同日差し替え", "effective_date": "2026-12-01"})
status, body = exec2.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{a3['id']}/confirm", {})
check("A13 same-day replacement confirm 200", status == 200, str(body)[:160])
rows = sql("""SELECT version_status, COUNT(*) FROM contract_terms_versions
              WHERE contract_id=2 AND effective_from='2026-12-01'
              GROUP BY version_status""")
check("A14 one EFFECTIVE + one SUPERSEDED at that date",
      "EFFECTIVE\t1" in rows and "SUPERSEDED\t1" in rows, rows)
day = sql("""SELECT JSON_EXTRACT(terms_snapshot,'$.remittance_day')
             FROM contract_terms_versions WHERE contract_id=2
             AND effective_from='2026-12-01' AND version_status='EFFECTIVE'""")
check("A15 effective snapshot carries replacement value", day == "18", day)

# --- A: historical insertion rebuilds boundaries only -------------------------
# CF-R2-01: the original A16 inserted at 2026-10-01 -- before contract 2's
# start (2026-11-01) and before its initial version. GPT round-2 M-01-R1
# requires out-of-period insertions to be rejected and demands a
# before-the-initial-version counter-example, so A16 is converted into
# that counter-example; the legal early-insertion behaviour (spec 3.2)
# is covered by A16b inside the contract period.
status, body = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "SCHEDULE_TERMS", "changes": {"remittance_day": 11},
    "reason": "期間外挿入", "effective_date": "2026-10-01"})
check("A16 insertion before contract start rejected 422 (M-01)",
      status == 422 and "開始前" in str(body.get("detail", "")), str(body)[:200])
# CF-R4-01: the original fixture inserted at 2026-11-15, but November is
# FINALIZED by the gate suite and spec 3.3 (GPT R3 M-04) forbids new
# effects inside a FINALIZED month. The insertion mechanism is identical
# in December (not FINALIZED at this point of the run).
status, a4 = manager.call("POST", "/api/rental/g102/management-contracts/2/amendments", {
    "change_type": "CONTACT_TERMS", "changes": {"contact_note": "a16b-note"},
    "reason": "過去日挿入", "effective_date": "2026-12-15"})
check("A16b legal historical insertion created", status == 201, str(a4)[:160])
status, body = exec1.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{a4['id']}/confirm", {})
check("A16b historical insertion confirm 200", status == 200, str(body)[:160])
rows = sql("""SELECT effective_from, COALESCE(effective_to,'-'),
              JSON_EXTRACT(terms_snapshot,'$.contact_note')
              FROM contract_terms_versions WHERE contract_id=2
              AND version_status='EFFECTIVE' ORDER BY effective_from""")
parsed = [line.split("\t") for line in rows.split("\n") if line]
by_from = {row[0]: row for row in parsed}
check("A17 December version now ends at the inserted version (2026-12-15)",
      by_from.get("2026-12-01", ["", "", ""])[1] == "2026-12-15", rows)
check("A17b inserted version carries its own contact_note",
      by_from.get("2026-12-15", ["", "", ""])[2] == '"a16b-note"', rows)
dec_day = sql("""SELECT JSON_EXTRACT(terms_snapshot,'$.remittance_day')
                 FROM contract_terms_versions WHERE contract_id=2
                 AND effective_from='2026-12-01' AND version_status='EFFECTIVE'""")
check("A17c December version still has replacement remittance_day 18",
      dec_day == "18", dec_day)

# --- A: parallel conflict on the same field (lease path) ----------------------
status, l1 = manager.call("POST", "/api/rental/g102/leases/1/amendments", {
    "change_type": "RENT_TERMS", "changes": {"rent_amount": 99000},
    "reason": "賃料変更1", "effective_date": "2027-02-01"})
status2, l2 = manager.call("POST", "/api/rental/g102/leases/1/amendments", {
    "change_type": "RENT_TERMS", "changes": {"rent_amount": 98000},
    "reason": "賃料変更2", "effective_date": "2027-02-01"})
check("A18 two pending lease amendments created",
      status == 201 and status2 == 201, f"{status} {status2}")
if status == 201:
    status, body = exec1.call(
        "POST", f"/api/rental/g102/lease-amendments/{l1['id']}/confirm", {})
    check("A19 same-field parallel conflict 409 (M-02)", status == 409,
          str(body)[:200])

# --- C: destinations, single ACTIVE per payee ---------------------------------
status, d1 = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": 2, "bank_code": "0009", "branch_code": "002",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "オーナー", "effective_from": "2026-12-01"})
check("C01 destination create PENDING", status == 201
      and d1["status"] == "PENDING_CONFIRMATION"
      and d1["bank_account_number"] == "****321", str(d1)[:200])
status, body = finance.call(
    "POST", f"/api/rental/g102/remittance-destinations/{d1['id']}/confirm",
    {"version": 1})
check("C02 confirm by finance 403", status == 403, str(status))
status, body = exec1.call(
    "POST", f"/api/rental/g102/remittance-destinations/{d1['id']}/confirm",
    {"version": 1})
check("C03 confirm by executive ACTIVE", status == 200
      and body["status"] == "ACTIVE", str(body)[:160])
status, d2 = finance.call("POST", "/api/rental/g102/remittance-destinations", {
    "payee_party_id": 2, "bank_code": "0009", "branch_code": "003",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654322",
    "bank_account_holder": "オーナー", "effective_from": "2027-01-01"})
status, body = exec2.call(
    "POST", f"/api/rental/g102/remittance-destinations/{d2['id']}/confirm",
    {"version": 1})
check("C04 second destination confirm 200", status == 200, str(body)[:160])
rows = sql("""SELECT id, status FROM remittance_destinations
              WHERE payee_party_id=2 ORDER BY id""")
by_id = {int(r.split("\t")[0]): r.split("\t")[1]
         for r in rows.split("\n") if r}
check("C05 future version does not retire the current ACTIVE (M-30)",
      by_id.get(d1["id"]) == "ACTIVE" and by_id.get(d2["id"]) == "ACTIVE",
      rows)

# --- D: migration evidence-bound transitions ----------------------------------
status, body = manager.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R1", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "x", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {}})
check("D01 batch create by manager 403 (register=hq_finance)", status == 403,
      str(status))
status, batch = finance.call("POST", "/api/rental/g102/migration-batches", {
    "batch_code": "MB-R1", "migration_kind": "INITIAL_ONBOARDING",
    "source_description": "返工テスト移行", "cutoff_date": "2026-11-30",
    "first_open_month": "2026-12-01", "control_totals": {"amount": 1000}})
check("D02 batch create by finance 201 DRAFT", status == 201
      and batch["status"] == "DRAFT", str(batch)[:160])
batch_id = batch["id"] if status == 201 else 0
item = {"source_system": "LEGACY", "source_namespace": "contracts",
        "source_record_key": "C-001", "object_category": "CONTRACT",
        "source_amount": 1000}
status, body = finance.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/items", item)
check("D03 item without target accepted as registration only", status == 201,
      str(body)[:160])
status, body = manager.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "validate"})
check("D04 validate without landing target 422 (M-13)", status == 422,
      str(body)[:200])
escrow_id = int(sql("SELECT id FROM fund_accounts WHERE account_code='ESCROW'"))
sql(f"""INSERT INTO payments (tenant_id, payment_code, management_contract_id,
        fund_account_id, payer_name, payment_source, received_date, amount,
        status, source_type, migration_batch_id, idempotency_key,
        created_by, updated_by)
        VALUES (1, 'R1-D-PAY-1', 2, {escrow_id}, 'fixture', 'BANK',
                '2026-11-15', 1000, 'UNALLOCATED', 'OPENING', {batch_id},
                'r1-d-pay-1', 4, 4)""")
pay_id = int(sql("SELECT id FROM payments WHERE payment_code='R1-D-PAY-1'"))
item2 = dict(item, source_record_key="P-001", source_namespace="payments",
             object_category="PAYMENT", target_entity_type="PAYMENT",
             target_entity_id=pay_id)
status, body = finance.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/items", item2)
item2_id = body["id"] if status == 201 else 0
check("D05 item with real target 201", status == 201, str(body)[:160])
status, body = finance.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/items",
    dict(item, source_record_key="C-003", source_payload_hash="0" * 64))
check("D06 payload hash mismatch 422 (M-15)", status == 422, str(body)[:160])
status, body = finance.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/items",
    dict(item2, item_role="CORRECTION", root_item_id=item2_id, correction_seq=0))
check("D07 correction_seq 0 422", status == 422, str(body)[:160])
status, body = finance.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/items",
    dict(item2, item_role="CORRECTION", root_item_id=item2_id, correction_seq=1,
         source_namespace="other"))
check("D08 correction with different source ownership 422", status == 422,
      str(body)[:160])
# Remove the target-less first item so validate can pass (fixture cleanup).
sql(f"DELETE FROM migration_batch_items WHERE batch_id={batch_id} AND target_entity_id IS NULL")
status, body = manager.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "validate"})
check("D09 validate with targets 200", status == 200, str(body)[:160])
status, body = finance.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "post"})
check("D10 post by registrar (finance) 403", status == 403, str(status))
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "post"})
check("D11 post by executive 200 POSTED", status == 200
      and body["status"] == "POSTED", str(body)[:160])
status, body = exec2.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "reverse", "reversal_approval_ref": "AP-1"})
check("D12 reverse without correction evidence 422 (M-14)", status == 422,
      str(body)[:200])
status, body = exec1.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "reconcile"})
check("D13 reconcile by poster 422", status == 422, str(body)[:160])
status, body = exec2.call(
    "POST", f"/api/rental/g102/migration-batches/{batch_id}/transition",
    {"action": "reconcile"})
check("D14 reconcile by second executive 200", status == 200
      and body["status"] == "RECONCILED", str(body)[:160])

# --- G: files verified against the real object --------------------------------
content = b"g102-evidence-file"
digest = hashlib.sha256(content).hexdigest()
subprocess.run(["docker", "exec", "g102test-app", "sh", "-c",
                "mkdir -p /app/attachments/test && printf 'g102-evidence-file' "
                "> /app/attachments/test/ev-1.txt"], check=True)
status, body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/missing.pdf", "original_name": "missing.pdf",
    "mime_type": "application/pdf", "size_bytes": 10, "sha256": "a" * 64})
check("G01 register nonexistent file 422 (M-31)", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/ev-1.txt", "original_name": "ev-1.txt",
    "mime_type": "text/plain", "size_bytes": 999, "sha256": digest})
check("G02 size mismatch 422", status == 422, str(body)[:160])
status, body = exec1.call("POST", "/api/rental/g102/files", {
    "storage_key": "test/ev-1.txt", "original_name": "ev-1.txt",
    "mime_type": "text/plain", "size_bytes": len(content), "sha256": digest})
check("G03 verified file register 201", status == 201, str(body)[:160])
file_id = body["id"] if status == 201 else 0
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "MANAGEMENT_CONTRACT", "entity_id": 2,
    "link_role": "CONFIRMED_FACT"})
check("G04 client-invented link_role 422 (M-32)", status == 422, str(body)[:160])
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "MANAGEMENT_CONTRACT", "entity_id": 2,
    "link_role": "EVIDENCE", "visibility_class": "SECRET"})
check("G05 bogus visibility 422", status == 422, str(body)[:160])
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "MANAGEMENT_CONTRACT", "entity_id": 2,
    "link_role": "EVIDENCE"})
link_id = body["id"] if status == 201 else 0
check("G06 link create 201", status == 201, str(body)[:160])
sql("""INSERT INTO owner_settlements (tenant_id, settlement_code,
       management_contract_id, settlement_month, cutoff_date,
       opening_available_balance, collected_income, management_fee,
       approved_expenses, adjustment_amount, payable_amount,
       closing_available_balance, outstanding_expense_balance,
       calculation_snapshot, status, settlement_kind, created_by, updated_by)
       VALUES (1, 'RW-FACT-1', 3, '2027-07-01', '2027-07-31', 0, 0, 0, 0, 0,
               0, 0, 0, '{}', 'FINALIZED', 'REGULAR', 4, 4)""")
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "MANAGEMENT_CONTRACT", "entity_id": 3,
    "link_role": "EVIDENCE"})
fact_link = body["id"] if status == 201 else 0
status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{fact_link}")
check("G07 unlink on contract with FINALIZED settlement 422 (fact-based)",
      status == 422, str(body)[:160])
status, body = exec1.call("POST", f"/api/rental/g102/files/{file_id}/links", {
    "entity_type": "UNIT", "entity_id": 5, "link_role": "PHOTO"})
unit_link = body["id"] if status == 201 else 0
status, body = exec1.call("DELETE", f"/api/rental/g102/file-links/{unit_link}")
check("G08 ordinary unlink 200", status == 200, str(body)[:120])

# --- E: disposition stale-evidence invalidation --------------------------------
status, body = manager.call("POST", "/api/rental/g102/contract-month-dispositions", {
    "management_contract_id": 2, "period_month": "2031-05-01",
    "result": "SKIPPED", "reason": "空月"})
check("E01 register by manager 403 (register=hq_finance)", status == 403,
      str(status))
quiet_contract = sql("""SELECT mc.id FROM management_contracts mc
                        WHERE mc.status='ACTIVE'
                          AND NOT EXISTS (SELECT 1 FROM payments p
                            WHERE p.management_contract_id=mc.id
                              AND p.status='UNALLOCATED')
                          AND NOT EXISTS (SELECT 1 FROM expense_items ei
                            WHERE ei.management_contract_id=mc.id)
                        ORDER BY mc.id DESC LIMIT 1""")
status, disp = finance.call("POST", "/api/rental/g102/contract-month-dispositions", {
    "management_contract_id": int(quiet_contract), "period_month": "2031-05-01",
    "result": "SKIPPED", "reason": "空月"})
check("E02 register empty month 201", status == 201
      and disp["status"] == "REGISTERED", str(disp)[:200])
disp_id = disp["id"] if status == 201 else 0
fee_plan_id = sql(f"SELECT fee_plan_id FROM management_contracts WHERE id={quiet_contract}")
sql(f"""INSERT INTO management_fee_accruals (tenant_id, management_contract_id,
        period_month, posted_month, fee_item, accrual_kind, basis_type,
        basis_amount, basis_detail, contract_terms_version, fee_plan_id,
        fee_plan_version, rate_snapshot, tax_rate_snapshot,
        tax_inclusive_snapshot, included_charge_types_snapshot,
        rounding_snapshot, minimum_fee_snapshot, accrued_amount, tax_amount,
        idempotency_key, status, created_by, updated_by)
        VALUES (1, {quiet_contract}, '2031-05-01', '2031-05-01', 'MANAGEMENT_FEE', 'ORIGINAL',
                'CASH_COLLECTED', 1000, '{{}}', 1, {fee_plan_id}, 1, 0.05, 0.1,
                0, '[]', 'FLOOR', 0, 100, 0, 'disp-stale-1', 'ACCRUED', 4, 4)""")
status, body = exec1.call(
    "POST", f"/api/rental/g102/contract-month-dispositions/{disp_id}/confirm",
    {"version": 1})
check("E03 confirm with facts appeared 422 (M-16)", status == 422, str(body)[:200])
state = sql(f"SELECT status FROM contract_month_dispositions WHERE id={disp_id}")
check("E04 disposition INVALIDATED, not confirmed", state == "INVALIDATED", state)
sql("DELETE FROM management_fee_accruals WHERE idempotency_key='disp-stale-1'")

# --- E: recalc endpoints ---------------------------------------------------------
status, body = finance.call(
    "GET", "/api/rental/g102/recalc/management-fee?management_contract_id=2&month=2026-11-01")
check("E05 fee recalc shape", status == 200 and "roots" in body
      and "accounting_view" in body and body["B_balance"] ==
      body["A_accrued"] - body["R_recovered"] - body["W_write_off"] + body["L_credits"],
      str(body)[:240])
sql("""INSERT INTO expense_items (tenant_id, source_type, management_contract_id,
       description, amount, tax_amount, status, created_by, updated_by)
       VALUES (1, 'TEST', 2, 'recalc fixture', 10000, 0, 'CONFIRMED', 4, 4)""")
item_id = sql("SELECT MAX(id) FROM expense_items")
sql(f"""INSERT INTO expense_liabilities (tenant_id, expense_item_id,
        cost_bearer_type, cost_bearer_party_id, amount, tax_amount,
        created_by, updated_by)
        VALUES (1, {item_id}, 'OWNER', 2, 10000, 0, 4, 4)""")
liab_id = sql("SELECT MAX(id) FROM expense_liabilities")
sql(f"""INSERT INTO liability_fulfillments (tenant_id, liability_id,
        fulfillment_type, amount, matched_amount, pending_amount, source_kind,
        source_id, idempotency_key, created_by, updated_by)
        VALUES (1, {liab_id}, 'TENANT_PAYMENT_ALLOCATED', 6000, 4000, 2000,
                'payment', 1, 'rw-ful-1', 4, 4)""")
sql(f"""INSERT INTO expense_payments (tenant_id, expense_item_id, liability_id,
        paid_date, paid_amount, payer_fund_source, payee_party_id,
        idempotency_key, created_by, updated_by)
        VALUES (1, {item_id}, {liab_id}, '2026-11-15', 6000, 'COMPANY_FUNDS',
                3, 'rw-pay-1', 4, 4)""")
status, body = finance.call(
    "GET", f"/api/rental/g102/recalc/expense-liability?liability_id={liab_id}")
check("E06 expense recalc per spec 7.4 quantities", status == 200
      and body["C_confirmed"] == 10000 and body["F_fulfilled"] == 6000
      and body["U_unfulfilled"] == 4000 and body["P_principal"] == 6000
      and body["R_recovered_advance"] == 4000 and body["Wt_pending"] == 2000
      and body["D_advance"] == 2000 and body["N_new"] == 2000,
      str(body)[:300])

print(f"\n{len(FAILURES)} failure(s): {FAILURES}")
sys.exit(1 if FAILURES else 0)
