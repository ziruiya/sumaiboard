import base64
import http.cookiejar
import json
import subprocess
import sys
import threading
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
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:160]}")
    return out.stdout.strip()


def guard_environment():
    out = subprocess.run(["docker", "exec", "g103test-app", "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g103test", out.stdout
    assert sql("SELECT DATABASE()") == "sb_g103"
    print("environment guard OK")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        status, body = self._call_once(method, path, payload)
        attempts = 0
        while status == 429 and isinstance(body, dict) and \
                "書き込み回数" in str(body.get("detail", "")) and attempts < 5:
            # The sample write limiter is 60 writes per session window;
            # under the pinned test clock the window never drains, so
            # rotate to a fresh session (auth routes are exempt).
            if getattr(self, "_login", None):
                self._call_once(*self._login)
            else:
                import time as _time
                _time.sleep(61)
            status, body = self._call_once(method, path, payload)
            attempts += 1
        return status, body

    def _call_once(self, method, path, payload=None):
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


def guest():
    client = Client()
    client._login = ("POST", "/api/auth/guest-login", {})
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


def demo(account_id):
    client = Client()
    client._login = ("POST", "/api/auth/demo-login",
                     {"account_id": account_id})
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def blockers_of(body):
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        return detail.get("blockers", [])
    return []


guard_environment()
sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
exec1 = guest()   # user 4, executive
finance = demo(3)  # user 3, hq_finance
G103 = "/api/rental/g103"

BASE_CONTRACT = int(sql("""SELECT management_contract_id FROM rent_charges
                      WHERE status IN ('UNPAID','PARTIALLY_PAID')
                      GROUP BY management_contract_id
                      ORDER BY COUNT(*) DESC LIMIT 1"""))
TENANT_NAME = sql(f"""SELECT p.display_name FROM leases l
                      JOIN parties p ON p.id=l.tenant_party_id
                      JOIN rent_charges c ON c.lease_id=l.id
                      WHERE c.management_contract_id={BASE_CONTRACT} LIMIT 1""")

MAPPING = {"transaction_date": "取引日", "amount_in": "入金額",
           "amount_out": "出金額", "balance_after": "残高",
           "counterparty_name": "名義", "description": "摘要",
           "bank_transaction_ref": "取引ID"}
HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"


def make_account(exec_client, code, account_type, number):
    status, body = exec_client.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": account_type, "is_simulated": False,
        "bank_code": "0030", "branch_code": "030",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビースリー",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    assert status == 201, (status, body)
    return body["id"]


def make_profile(bank_code="0030"):
    status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
        "bank_code": bank_code, "profile_name": f"B3-{bank_code}",
        "encoding": "UTF-8", "header_row_index": 0, "column_mapping": MAPPING,
        "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
    assert status == 201, (status, body)
    return body["id"]

def make_destination(payee_party_id=None, holder="\uff94\uff8f\uff80\uff9e\uff80\uff9b\uff73"):
    """B5: an ACTIVE remittance destination is a finalize gate fact
    (section 7.2 strict) -- suites that finalize payable>0 settlements
    register one for the cloned contracts' payee."""
    if payee_party_id is None:
        payee_party_id = int(sql(
            "SELECT payee_party_id FROM management_contracts "
            f"WHERE id={BASE_CONTRACT}"))
    existing = sql("SELECT id FROM remittance_destinations "
                   f"WHERE payee_party_id={payee_party_id} "
                   "AND status='ACTIVE' ORDER BY id LIMIT 1")
    if existing:
        return int(existing)
    status, body = finance.call(
        "POST", "/api/rental/g102/remittance-destinations", {
            "payee_party_id": payee_party_id, "bank_code": "0030",
            "branch_code": "030", "bank_account_type": "ORDINARY",
            "bank_account_number": "7654321",
            "bank_account_holder": holder,
            "effective_from": "2026-11-01"})
    assert status == 201, (status, body)
    dest_id = body["id"]
    version = body["version"]
    status, body = exec1.call(
        "POST",
        f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
        {"version": version})
    assert status == 200, (status, body)
    # Kana names are part of the frozen obligation snapshot (section
    # 8.3 file generation refuses without them) -- same fixture
    # completion as the B4 harness.
    sql(f"""UPDATE remittance_destinations
            SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
            WHERE id={dest_id}""")
    return dest_id



def make_payment(account_id, profile_id, ref, date, amount, payer):
    csv_text = "\n".join([HEADER, f"{date},{amount},,{amount},{payer},家賃,{ref}"])
    status, body = finance.call("POST", f"{G103}/bank-imports", {
        "fund_account_id": account_id, "profile_id": profile_id,
        "filename": f"{ref}.csv",
        "content_base64": base64.b64encode(csv_text.encode()).decode()})
    assert status == 201 and not body["duplicate"], (status, body)
    file_id = body["file"]["id"]
    finance.call("POST", f"{G103}/bank-imports/{file_id}/precheck", {})
    s, b = finance.call("POST", f"{G103}/bank-imports/{file_id}/confirm", {})
    assert s == 200, (s, b)
    txn_id = int(sql(f"SELECT id FROM bank_transactions WHERE bank_transaction_ref='{ref}'"))
    finance.call("POST", f"{G103}/bank-transactions/{txn_id}/classify",
                 {"nature_kind": "RENT_COLLECTION"})
    status, body = finance.call("POST", f"{G103}/bank-transactions/{txn_id}/convert", {})
    assert status == 200, (status, body)
    return body["payment"]["id"], txn_id


def clone_row(table, template_id, overrides, where_clause):
    cols = sql(f"""SET SESSION group_concat_max_len=100000;
              SELECT GROUP_CONCAT(column_name) FROM information_schema.columns
                  WHERE table_schema='sb_g103' AND table_name='{table}'
                    AND extra NOT LIKE '%GENERATED%' AND column_name<>'id'
                    AND column_name NOT IN ('created_at','updated_at')""")
    col_list = [c for c in cols.split(",") if c]
    exprs = ", ".join(overrides.get(c, c) for c in col_list)
    sql(f"INSERT INTO {table} ({', '.join(col_list)}) SELECT {exprs} "
        f"FROM {table} WHERE id={template_id}")
    return int(sql(f"SELECT id FROM {table} WHERE {where_clause} ORDER BY id DESC LIMIT 1"))


def clone_charge(contract_id, amount, service_month, tag, charge_code="RENT"):
    template = sql(f"""SELECT c.id FROM rent_charges c
                       JOIN charge_types t ON t.id=c.charge_type_id
                       WHERE c.management_contract_id={BASE_CONTRACT}
                         AND t.charge_code='{charge_code}' ORDER BY c.id LIMIT 1""")
    return clone_row("rent_charges", int(template), {
        "amount": str(amount), "service_month": f"'{service_month}'",
        "charge_code": f"'B3-{tag}'", "status": "'UNPAID'",
        "source_reference": f"'B3-{tag}'", "source_type": "'MANUAL'",
        "management_contract_id": str(contract_id)},
        f"charge_code='B3-{tag}'")


def clone_contract(tag, extra_overrides=None):
    overrides = {"contract_code": f"'B3-{tag}'", "status": "'ACTIVE'"}
    if extra_overrides:
        overrides.update(extra_overrides)
    return clone_row("management_contracts", BASE_CONTRACT, overrides,
                     f"contract_code='B3-{tag}'")


def sql_escape(text):
    return text.replace("\\", "\\\\").replace("'", "\\'")


def set_terms(contract_id, plan_id, plan_snapshot, effective_from="2026-11-01",
              effective_to=None, terms_version=1):
    """Insert a single contract terms version whose snapshot points at
    the given fee plan (the ONLY application path for fee plans)."""
    template = sql(f"""SELECT id FROM contract_terms_versions
                       WHERE contract_id={BASE_CONTRACT} ORDER BY id LIMIT 1""")
    snap = {"fee_plan_id": plan_id, "fee_plan_version": plan_snapshot["plan_version"],
            "fee_plan_snapshot": plan_snapshot,
            "start_date": effective_from, "end_date": None}
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    new_id = clone_row("contract_terms_versions", int(template), {
        "contract_id": str(contract_id), "terms_version": str(terms_version),
        "effective_from": f"'{effective_from}'", "effective_to": to_sql,
        "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
        "supersedes_version_id": "NULL",
        "terms_snapshot": f"'{sql_escape(json.dumps(snap))}'"},
        f"contract_id={contract_id} AND terms_version={terms_version}")
    return new_id


def make_plan(code, version, rate, basis="CONTRACT_RENT",
              effective_from="2026-01-01", effective_to=None, status="ACTIVE",
              minimum_fee=0):
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    sql(f"""INSERT INTO fee_plans (tenant_id, plan_code, plan_name, plan_version,
           rate, calculation_basis, included_charge_types, tax_inclusive,
           tax_rate, vacancy_exempt, rounding_rule, minimum_fee,
           effective_from, effective_to, status)
           VALUES (1, '{code}', '{code}', {version}, {rate}, '{basis}',
           '["RENT", "COMMON_FEE"]', 1, 0.100000, 0, 'FLOOR', {minimum_fee},
           '{effective_from}', {to_sql}, '{status}')""")
    return int(sql(f"SELECT id FROM fee_plans WHERE plan_code='{code}' AND plan_version={version}"))


def plan_snapshot(plan_id, code="B3PLAN", version=1, rate="0.050000",
                  basis="CONTRACT_RENT"):
    return {"plan_code": code, "plan_name": code, "plan_version": version,
            "rate": rate, "calculation_basis": basis,
            "included_charge_types": ["RENT", "COMMON_FEE"],
            "tax_inclusive": True, "tax_rate": "0.100000",
            "vacancy_exempt": False, "rounding_rule": "FLOOR",
            "minimum_fee": 0}


def seed_ledger(account_id, contract_id, category, amount, tag,
                direction="IN", source_type="OPENING_BALANCE"):
    sql(f"""INSERT INTO fund_ledger_entries
           (tenant_id, entry_code, transaction_group_id, fund_account_id,
            management_contract_id, fund_category, entry_type, direction,
            amount, posting_date, accounting_month, source_type, source_id)
           VALUES (1, 'B3LED-{tag}', 'B3LED-{tag}', {account_id},
           {contract_id if contract_id else 'NULL'}, '{category}',
           'OPENING', '{direction}', {amount}, '2026-11-05', '2026-11-01',
           '{source_type}', 0)""")


def allocate(payment_id, charge_id, amount):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/allocations",
                                {"charge_id": charge_id, "amount": amount})
    assert status == 201, (status, body)
    return body["id"]


def attribute(payment_id, contract_id):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/attributions", {
        "management_contract_id": contract_id, "basis_kind": "MANUAL",
        "basis_detail": {"note": "B3テスト帰属"}})
    assert status == 201, (status, body)
    return body


def activate_cutover():
    status, body = finance.call("GET", f"{G103}/cutover")
    states = {item["domain"]: item["state"] for item in body["items"]}
    walk = {"NOT_STARTED": "PREPARING", "PREPARING": "READY",
            "READY": "ACTIVATED", "FAILED": "PREPARING"}
    for domain in ("management_fee", "expenses"):
        guard = 0
        while states.get(domain) != "ACTIVATED" and guard < 5:
            target = walk[states[domain]]
            payload = {"state": target}
            if target == "ACTIVATED":
                payload["first_month"] = "2026-11-01"
            s, b = exec1.call("POST", f"{G103}/cutover/{domain}/state", payload)
            assert s == 200, (domain, s, b)
            states[domain] = target
            guard += 1


def finish():
    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    sys.exit(len(FAILURES))

"""FIX-L WS-C live suite: fee-deduction completion path for FINALIZED
REGULAR settlements (contract section 5, form alpha). Baseline red
form: a settlement finalized with fee=0 (fee generation blocked)
cannot be corrected -- the maintenance path does not exist (404).
Green: after fee accruals are generated through the regular path, the
authorised maintenance operation appends the MANAGEMENT_FEE line,
creates the deduction directly as EFFECTIVE under the finalize B-cap
guard, recomputes totals, and corrects the linked OPEN obligation in
the same transaction; the corrected payable equals an independent
recalculation (a twin contract whose fee existed before its DRAFT was
computed). Predicate limits, fail-closed skips, idempotency and the
snapshot addendum (original snapshot never overwritten) are asserted.
Stack: g103test. Exit = failure count."""

activate_cutover()
account_id = make_account(exec1, "FIXLC-FEE", "OWNER_FUNDS", "7652021")
profile_id = make_profile()
make_destination()
MAINT = f"{G103}/maintenance/complete-fee-deductions"


def fee_generate(contract_id, month):
    return finance.call("POST", f"{G103}/management-fees/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})


def settle_generate(contract_id, month):
    return finance.call("POST", f"{G103}/settlements/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})


def finalize(stl):
    finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
    return finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})


_DAYS = {"FIXLC-1": 16, "FIXLC-T": 17, "FIXLC-E": 18}


def seed_paid_contract(tag, plan_code, amount=85000):
    cid = clone_contract(tag)
    plan = make_plan(plan_code, 1, "0.050000")
    set_terms(cid, plan, plan_snapshot(plan, plan_code))
    charge = clone_charge(cid, amount, "2026-11-01", tag)
    pay, _ = make_payment(account_id, profile_id, f"TXN-{tag}-001",
                          f"2026/11/{_DAYS[tag]}", amount, TENANT_NAME)
    attribute(pay, cid)
    allocate(pay, charge, amount)
    return cid


# --- Target: finalized with fee=0 (fee generation blocked state) -----
contractC = seed_paid_contract("FIXLC-1", "FIXLC1")
status, body = settle_generate(contractC, "2026-11-01")
stlC = body["id"]
check("FIXLC-01 settlement generated with fee=0 (no accrual yet): "
      "payable 85000",
      status == 201 and body["payable_amount"] == 85000
      and body["management_fee"] == 0, str(body)[:200])
status, body = finalize(stlC)
obl_c = sql(f"""SELECT CONCAT(amount,'/',status) FROM
                remittance_obligations WHERE settlement_id={stlC}""")
check("FIXLC-02 finalized fee=0; OPEN obligation carries the "
      "uncorrected payable 85000",
      status == 200 and obl_c == "85000/OPEN", f"{status} {obl_c}")
snap_before = sql(f"""SELECT calculation_snapshot FROM owner_settlements
                      WHERE id={stlC}""")
status, body = finance.call("POST", MAINT, {})
check("FIXLC-03 before fee accrual exists the path corrects nothing "
      "(skip NO_FEE_ACCRUAL; baseline red form: path itself is 404)",
      status == 200 and body["corrected"] == 0
      and (body["skip_reasons"].get("NO_FEE_ACCRUAL", 0) >= 1),
      str(body)[:240])
status, body = fee_generate(contractC, "2026-11-01")
rootC = body["results"][0]["accrual_id"]
check("FIXLC-04 fee accrual generated through the regular path (4250)",
      status == 200 and body["results"][0]["amount"] == 4250,
      str(body)[:200])
status, body = finance.call("POST", MAINT, {})
check("FIXLC-05 correction applies: corrected=1 for the target",
      status == 200 and body["corrected"] == 1
      and body["corrected_settlement_ids"] == [stlC], str(body)[:300])
check("FIXLC-06 corrected totals: management_fee 4250, payable 80750; "
      "obligation corrected to 80750 in the same transaction",
      sql(f"""SELECT CONCAT(management_fee,'/',payable_amount)
              FROM owner_settlements WHERE id={stlC}""") == "4250/80750"
      and sql(f"""SELECT amount FROM remittance_obligations
                  WHERE settlement_id={stlC}""") == "80750")
check("FIXLC-07 deduction created directly as EFFECTIVE with the "
      "canonical idempotency key, amount within the family B guard "
      "(amount == B-before == 4250)",
      sql(f"""SELECT CONCAT(amount,'/',effective_status,'/',
              idempotency_key) FROM management_fee_deductions
              WHERE settlement_id={stlC}""")
      == f"4250/EFFECTIVE/ded:{stlC}:{rootC}")
snap_after = json.loads(sql(f"""SELECT calculation_snapshot FROM
                                owner_settlements WHERE id={stlC}"""))
orig_before = json.loads(snap_before)
check("FIXLC-08 snapshot addendum recorded and the original snapshot "
      "content is NOT overwritten (inputs/components identical)",
      "fixl_correction_addendum" in snap_after
      and snap_after.get("inputs") == orig_before.get("inputs")
      and snap_after.get("components") == orig_before.get("components")
      and snap_after["fixl_correction_addendum"]["before_totals"]
      == {"management_fee": 0, "payable_amount": 85000}
      and snap_after["fixl_correction_addendum"]["after_totals"]
      == {"management_fee": 4250, "payable_amount": 80750})
# Independent recalculation: twin contract, fee existed BEFORE its
# DRAFT was computed -- its payable must equal the corrected payable.
contractT = seed_paid_contract("FIXLC-T", "FIXLCT")
status, body = fee_generate(contractT, "2026-11-01")
status, body = settle_generate(contractT, "2026-11-01")
check("FIXLC-09 independent recalculation (twin DRAFT with fee from "
      "the start) payable == corrected payable 80750 (section 5.4)",
      status == 201 and body["payable_amount"] == 80750, str(body)[:200])
stlT = body["id"]
status, body = finalize(stlT)
status, body = finance.call("POST", MAINT, {})
check("FIXLC-10 predicate limits + idempotency: the twin (already "
      "deducted) and the corrected settlement are out of scope; "
      "re-run is a no-op with corrected=0",
      status == 200 and body["corrected"] == 0
      and stlC not in body["corrected_settlement_ids"]
      and sql(f"""SELECT COUNT(*) FROM management_fee_deductions
                  WHERE settlement_id={stlC}""") == "1", str(body)[:240])
# Fail-closed: obligation not OPEN (executed/batched form).
contractE = seed_paid_contract("FIXLC-E", "FIXLCE", amount=86000)
status, body = settle_generate(contractE, "2026-11-01")
stlE = body["id"]
finalize(stlE)
fee_generate(contractE, "2026-11-01")
sql(f"""UPDATE remittance_obligations SET status='INSTRUCTED'
        WHERE settlement_id={stlE}""")
status, body = finance.call("POST", MAINT, {})
check("FIXLC-11 fail-closed: obligation not OPEN -> skip "
      "OBLIGATION_NOT_OPEN, settlement and obligation unchanged",
      status == 200 and body["corrected"] == 0
      and (body["skipped_settlement_ids"].get("OBLIGATION_NOT_OPEN")
           == [stlE])
      and sql(f"""SELECT payable_amount FROM owner_settlements
                  WHERE id={stlE}""") == "86000"
      and sql(f"""SELECT amount FROM remittance_obligations
                  WHERE settlement_id={stlE}""") == "86000",
      str(body)[:240])
# No-obligation settlement: payable 0 target corrects fee line only.
contractZ = clone_contract("FIXLC-Z")
planZ = make_plan("FIXLCZ", 1, "0.050000")
set_terms(contractZ, planZ, plan_snapshot(planZ, "FIXLCZ"))
clone_charge(contractZ, 85000, "2026-11-01", "FIXLC-Z")
status, body = settle_generate(contractZ, "2026-11-01")
stlZ = body["id"]
finalize(stlZ)
status, body = fee_generate(contractZ, "2026-11-01")
rootZ = body["results"][0]["accrual_id"]
status, body = finance.call("POST", MAINT, {})
status_f, famZ = finance.call("GET", f"{G103}/management-fees/{rootZ}")
check("FIXLC-12 settlement without an obligation and without fee "
      "backing: not a correction target (skip NO_FEE_ACCRUAL), no fee "
      "line is created and the root keeps B = 4250",
      status == 200 and stlZ not in body["corrected_settlement_ids"]
      and (body["skipped_settlement_ids"].get("NO_FEE_ACCRUAL")
           == [stlZ])
      and sql(f"""SELECT COUNT(*) FROM settlement_lines
                  WHERE settlement_id={stlZ}
                    AND line_type='MANAGEMENT_FEE'""") == "0"
      and sql(f"""SELECT COUNT(*) FROM management_fee_deductions
                  WHERE settlement_id={stlZ}""") == "0"
      and sql(f"""SELECT COUNT(*) FROM remittance_obligations
                  WHERE settlement_id={stlZ}""") == "0"
      and status_f == 200 and famZ["B"] == 4250, str(body)[:240])
# Side-effect scope: audit rows exist for the batch and the target.
check("FIXLC-13 audit trail: fee_deduction_completion audit events "
      "recorded in audit_events",
      sql("SELECT COUNT(*) FROM audit_events WHERE action LIKE "
          "'g103.maintenance.fee_deduction_completion%'") != "0")

finish()
