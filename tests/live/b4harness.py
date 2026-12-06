"""Shared harness for G1-03 B4 live suites (mirrors the B3 suites)."""
import base64
import http.cookiejar
import json
import subprocess
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []
G103 = "/api/rental/g103"
G102 = "/api/rental/g102"


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement, db="sb_g103"):
    out = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", db, "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:160]}")
    return out.stdout.strip()


def guard_environment():
    out = subprocess.run(["docker", "exec", "g103test-app", "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g103test", out.stdout
    assert sql("SELECT DATABASE()") == "sb_g103"
    # N-01 (RW-6): the faketime premise of the whole B4+ suite family
    # must be VERIFIED at harness start, not assumed -- the app clock
    # has to sit at the compose-configured frozen instant.
    fake_env = subprocess.run(
        ["docker", "exec", "g103test-app", "printenv", "FAKETIME"],
        capture_output=True, text=True).stdout.strip()
    app_date = subprocess.run(
        ["docker", "exec", "g103test-app", "date", "-u", "+%Y-%m-%d"],
        capture_output=True, text=True).stdout.strip()
    assert fake_env and fake_env.startswith(app_date), (
        f"faketime NOT in effect: FAKETIME={fake_env!r} "
        f"app date={app_date!r}")
    print(f"environment guard OK (faketime self-check: {fake_env})")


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
            if getattr(self, "_login", None):
                self._call_once(*self._login)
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


def finish():
    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    sys.exit(len(FAILURES))


# ---------------------------------------------------------------------------
guard_environment()
exec1 = guest()    # user 4, executive
finance = demo(3)  # user 3, hq_finance

BASE_CONTRACT = int(sql("""SELECT management_contract_id FROM rent_charges
                      WHERE status IN ('UNPAID','PARTIALLY_PAID')
                      GROUP BY management_contract_id
                      ORDER BY COUNT(*) DESC LIMIT 1"""))
TENANT_NAME = sql(f"""SELECT p.display_name FROM leases l
                      JOIN parties p ON p.id=l.tenant_party_id
                      JOIN rent_charges c ON c.lease_id=l.id
                      WHERE c.management_contract_id={BASE_CONTRACT} LIMIT 1""")
PAYEE_PARTY = int(sql("SELECT payee_party_id FROM management_contracts "
                      f"WHERE id={BASE_CONTRACT}"))

MAPPING = {"transaction_date": "取引日", "amount_in": "入金額",
           "amount_out": "出金額", "balance_after": "残高",
           "counterparty_name": "名義", "description": "摘要",
           "bank_transaction_ref": "取引ID"}
HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"


def make_account(code, account_type="OWNER_FUNDS", number=None):
    if number is None:
        import random
        number = str(random.randint(1000000, 8999999))
        code = f"{code}-{random.randint(1000, 9999)}"
    status, body = exec1.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": account_type, "is_simulated": False,
        "bank_code": "0030", "branch_code": "030",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ﾋﾞｰﾖﾝ",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    assert status == 201, (status, body)
    account_id = body["id"]
    sql(f"""UPDATE fund_accounts SET remitter_code='1234567890',
            bank_name_kana='ﾃｽﾄｷﾞﾝｺｳ', branch_name_kana='ﾎﾝﾃﾝ',
            remitter_name_kana='ｽﾏｲｶﾝﾘ'
            WHERE id={account_id}""")
    if account_type == "OWNER_FUNDS":
        s2, b2 = exec1.call("POST",
                            f"{G103}/fund-accounts/{account_id}/set-default",
                            {"purpose": "PAYOUT"})
        assert s2 == 200, (s2, b2)
    return account_id


def make_profile(bank_code="0030"):
    status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
        "bank_code": bank_code, "profile_name": f"B4-{bank_code}",
        "encoding": "UTF-8", "header_row_index": 0, "column_mapping": MAPPING,
        "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
    assert status == 201, (status, body)
    return body["id"]


def make_payment(account_id, profile_id, ref, date, amount, payer, *,
                 review_import=None):
    csv_text = "\n".join([HEADER, f"{date},{amount},,,{payer},家賃,{ref}"])
    status, body = finance.call("POST", f"{G103}/bank-imports", {
        "fund_account_id": account_id, "profile_id": profile_id,
        "filename": f"{ref}.csv",
        "content_base64": base64.b64encode(csv_text.encode()).decode()})
    assert status == 201 and not body["duplicate"], (status, body)
    file_id = body["file"]["id"]
    finance.call("POST", f"{G103}/bank-imports/{file_id}/precheck", {})
    if review_import is not None:
        review_import(file_id)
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
        "charge_code": f"'B4-{tag}'", "status": "'UNPAID'",
        "source_reference": f"'B4-{tag}'", "source_type": "'MANUAL'",
        "management_contract_id": str(contract_id)},
        f"charge_code='B4-{tag}'")


def clone_contract(tag, extra_overrides=None):
    overrides = {"contract_code": f"'B4-{tag}'", "status": "'ACTIVE'"}
    if extra_overrides:
        overrides.update(extra_overrides)
    return clone_row("management_contracts", BASE_CONTRACT, overrides,
                     f"contract_code='B4-{tag}'")


def sql_escape(text):
    return text.replace("\\", "\\\\").replace("'", "\\'")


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


def plan_snapshot(plan_id, code="B4PLAN", version=1, rate="0.050000",
                  basis="CONTRACT_RENT"):
    return {"plan_code": code, "plan_name": code, "plan_version": version,
            "rate": rate, "calculation_basis": basis,
            "included_charge_types": ["RENT", "COMMON_FEE"],
            "tax_inclusive": True, "tax_rate": "0.100000",
            "vacancy_exempt": False, "rounding_rule": "FLOOR",
            "minimum_fee": 0}


def set_terms(contract_id, plan_id, plan_snapshot, effective_from="2026-11-01",
              effective_to=None, terms_version=1):
    template = sql(f"""SELECT id FROM contract_terms_versions
                       WHERE contract_id={BASE_CONTRACT} ORDER BY id LIMIT 1""")
    snap = {"fee_plan_id": plan_id, "fee_plan_version": plan_snapshot["plan_version"],
            "fee_plan_snapshot": plan_snapshot,
            "start_date": effective_from, "end_date": None}
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    return clone_row("contract_terms_versions", int(template), {
        "contract_id": str(contract_id), "terms_version": str(terms_version),
        "effective_from": f"'{effective_from}'", "effective_to": to_sql,
        "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
        "supersedes_version_id": "NULL",
        "terms_snapshot": f"'{sql_escape(json.dumps(snap))}'"},
        f"contract_id={contract_id} AND terms_version={terms_version}")


def allocate(payment_id, charge_id, amount):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/allocations",
                                {"charge_id": charge_id, "amount": amount})
    assert status == 201, (status, body)
    return body["id"]


def attribute(payment_id, contract_id):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/attributions", {
        "management_contract_id": contract_id, "basis_kind": "MANUAL",
        "basis_detail": {"note": "B4テスト帰属"}})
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


def make_destination(payee_party_id, holder, number="7654321",
                     bank_name_kana="ｱｵｿﾞﾗｷﾞﾝｺｳ", branch_name_kana="ﾅｺﾞﾔ",
                     effective_from="2026-11-01"):
    status, body = finance.call("POST", f"{G102}/remittance-destinations", {
        "payee_party_id": payee_party_id, "bank_code": "0030",
        "branch_code": "030", "bank_account_type": "ORDINARY",
        "bank_account_number": number, "bank_account_holder": holder,
        "effective_from": effective_from})
    assert status == 201, (status, body)
    dest_id = body["id"]
    created_version = body["version"]
    sql(f"""UPDATE remittance_destinations SET bank_name_kana='{bank_name_kana}',
            branch_name_kana='{branch_name_kana}' WHERE id={dest_id}""")
    status, body = exec1.call("POST", f"{G102}/remittance-destinations/{dest_id}/confirm",
                              {"version": created_version})
    assert status == 200, (status, body)
    return dest_id


def build_finalized_settlement(tag, amount, month="2026-11-01",
                               pay_date="2026/11/16", account_id=None,
                               profile_id=None, *, review_import=None):
    """Clone contract + charge, pay in full, settle to FINALIZED.
    Returns (contract_id, settlement_id, body)."""
    contract_id = clone_contract(tag)
    plan_id = make_plan(f"B4{tag}", 1, "0.050000")
    set_terms(contract_id, plan_id, plan_snapshot(plan_id, f"B4{tag}"))
    charge_id = clone_charge(contract_id, amount, month, tag)
    pay_id, _ = make_payment(account_id, profile_id, f"TXN-B4-{tag}",
                             pay_date, amount, TENANT_NAME,
                             review_import=review_import)
    attribute(pay_id, contract_id)
    allocate(pay_id, charge_id, amount)
    status, body = finance.call("POST", f"{G103}/settlements/generate",
                                {"management_contract_id": contract_id,
                                 "period_month": month})
    assert status == 201, (status, body)
    settlement_id = body["id"]
    finance.call("POST", f"{G103}/settlements/{settlement_id}/submit", {})
    s, b = exec1.call("POST", f"{G103}/settlements/{settlement_id}/approve", {})
    assert s == 200, (s, b)
    status, body = finance.call("POST", f"{G103}/settlements/{settlement_id}/finalize", {})
    assert status == 200, (status, body)
    return contract_id, settlement_id, body


def obligation_of(settlement_id):
    status, body = finance.call("GET", f"{G103}/remittance-obligations")
    assert status == 200, (status, body)
    for item in body["items"]:
        if item["settlement_id"] == settlement_id:
            return item
    return None


def import_result(lines, evidence_type="BANK_RESULT_FILE", client=None):
    caller = client if client is not None else finance
    status, body = caller.call("POST", f"{G103}/remittance-results/import", {
        "evidence_type": evidence_type, "lines": lines})
    assert status == 201, (status, body)
    return body
