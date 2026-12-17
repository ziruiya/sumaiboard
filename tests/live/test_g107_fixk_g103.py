"""G1-07 FIX-K live suite (g103 stack): WS-1 (F-R5-04 terms snapshot
fee_plan keys recomposition), WS-2 (F-R5-05 contract_available103
received_date attribution), WS-4 (F-R5-08 expense refund ledger
binding + correction path), WS-5 (F-R5-06 destination kana intake +
obligation snapshot kana recomposition).

Red form (baseline be8ea70): the WS-1 / WS-4-correction / WS-5
maintenance endpoints do not exist (404); fee generation over a
g106-shape terms version FAILS on the missing fee_plan_id; an April
settlement captures 0 of an April payment allocated in November;
a bank-txn refund leaves fund_ledger_entry_id NULL; a destination
created with kana fields does not persist them.

Stack: g103test (127.0.0.1:18299, DB sb_g103, pinned clock 2026-11-30).
Exit = failure count.
"""
import base64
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
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:160]}")
    return out.stdout.strip()


def sql1(statement):
    try:
        return sql(statement)
    except Exception:  # noqa: BLE001
        return ""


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
        except Exception as exc:  # noqa: BLE001 - red-run counting
            return 0, {"error": str(exc)}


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
sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12','2026-10')")
exec1 = guest()   # user 4, executive
finance = demo(3)  # user 3, hq_finance
manager = demo(2)  # user 2, manager (staff)
G103 = "/api/rental/g103"
G102 = "/api/rental/g102"

BASE_CONTRACT = int(sql("""SELECT management_contract_id FROM rent_charges
                      WHERE status IN ('UNPAID','PARTIALLY_PAID')
                      GROUP BY management_contract_id
                      ORDER BY COUNT(*) DESC LIMIT 1"""))
TENANT_NAME = sql(f"""SELECT p.display_name FROM leases l
                      JOIN parties p ON p.id=l.tenant_party_id
                      JOIN rent_charges c ON c.lease_id=l.id
                      WHERE c.management_contract_id={BASE_CONTRACT} LIMIT 1""")
BASE_PAYEE = int(sql("SELECT payee_party_id FROM management_contracts "
                     f"WHERE id={BASE_CONTRACT}"))

MAPPING = {"transaction_date": "取引日", "amount_in": "入金額",
           "amount_out": "出金額", "balance_after": "残高",
           "counterparty_name": "名義", "description": "摘要",
           "bank_transaction_ref": "取引ID"}
HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"


def make_account(code, account_type, number):
    status, body = exec1.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": account_type, "is_simulated": False,
        "bank_code": "0030", "branch_code": "030",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "カナ",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    assert status == 201, (status, body)
    return body["id"]


def make_profile():
    status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
        "bank_code": "0030", "profile_name": "FIXK-0030",
        "encoding": "UTF-8", "header_row_index": 0, "column_mapping": MAPPING,
        "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
    assert status == 201, (status, body)
    return body["id"]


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
    if s != 200:
        # Rows the precheck holds (NEEDS_CONFIRM / SUSPECT_DUP) are
        # judged through the regular judge entrance, then confirmed.
        rows = sql1("SELECT GROUP_CONCAT(CONCAT(p.id, ':', "
                    "p.classification)) FROM bank_statement_line_parses p "
                    "JOIN bank_statement_lines l "
                    "ON l.id=p.statement_line_id "
                    f"WHERE l.statement_file_id={file_id} AND p.is_current=1")
        for entry in (rows or "").split(","):
            if ":" not in entry:
                continue
            parse_id, classification = entry.split(":", 1)
            decision = "CONFIRM_NEEDS" if classification == "NEEDS_CONFIRM" \
                else "REAL_TRANSACTION"
            finance.call("POST",
                         f"{G103}/bank-imports/parses/{parse_id}/judge",
                         {"decision": decision,
                          "note": "FIXK fixture: distinct real transaction"})
        s, b = finance.call("POST", f"{G103}/bank-imports/{file_id}/confirm", {})
    assert s == 200, (s, b)
    txn_id = int(sql(f"SELECT id FROM bank_transactions WHERE bank_transaction_ref='{ref}'"))
    finance.call("POST", f"{G103}/bank-transactions/{txn_id}/classify",
                 {"nature_kind": "RENT_COLLECTION"})
    status, body = finance.call("POST", f"{G103}/bank-transactions/{txn_id}/convert", {})
    assert status == 200, (status, body)
    return body["payment"]["id"], txn_id


def clone_row(table, template_id, overrides, where_clause):
    cols = sql("""SET SESSION group_concat_max_len=100000;
              SELECT GROUP_CONCAT(column_name) FROM information_schema.columns
                  WHERE table_schema='sb_g103' AND table_name='""" + table + """'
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
        "charge_code": f"'FIXK-{tag}'", "status": "'UNPAID'",
        "source_reference": f"'FIXK-{tag}'", "source_type": "'MANUAL'",
        "management_contract_id": str(contract_id)},
        f"charge_code='FIXK-{tag}'")


def clone_contract(tag, extra_overrides=None):
    overrides = {"contract_code": f"'FIXK-{tag}'", "status": "'ACTIVE'"}
    if extra_overrides:
        overrides.update(extra_overrides)
    return clone_row("management_contracts", BASE_CONTRACT, overrides,
                     f"contract_code='FIXK-{tag}'")


def sql_escape(text):
    return text.replace("\\", "\\\\").replace("'", "\\'")


def set_terms(contract_id, snapshot, effective_from="2026-11-01",
              terms_version=1):
    template = sql(f"""SELECT id FROM contract_terms_versions
                       WHERE contract_id={BASE_CONTRACT} ORDER BY id LIMIT 1""")
    return clone_row("contract_terms_versions", int(template), {
        "contract_id": str(contract_id), "terms_version": str(terms_version),
        "effective_from": f"'{effective_from}'", "effective_to": "NULL",
        "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
        "supersedes_version_id": "NULL",
        "terms_snapshot": f"'{sql_escape(json.dumps(snapshot))}'"},
        f"contract_id={contract_id} AND terms_version={terms_version}")


def make_plan(code, version, rate):
    sql(f"""INSERT INTO fee_plans (tenant_id, plan_code, plan_name, plan_version,
           rate, calculation_basis, included_charge_types, tax_inclusive,
           tax_rate, vacancy_exempt, rounding_rule, minimum_fee,
           effective_from, effective_to, status)
           VALUES (1, '{code}', '{code}', {version}, {rate}, 'CONTRACT_RENT',
           '["RENT", "COMMON_FEE"]', 1, 0.100000, 0, 'FLOOR', 0,
           '2026-01-01', NULL, 'ACTIVE')""")
    return int(sql(f"SELECT id FROM fee_plans WHERE plan_code='{code}' AND plan_version={version}"))


def plan_snapshot(code, version=1, rate="0.050000"):
    return {"plan_code": code, "plan_name": code, "plan_version": version,
            "rate": rate, "calculation_basis": "CONTRACT_RENT",
            "included_charge_types": ["RENT", "COMMON_FEE"],
            "tax_inclusive": True, "tax_rate": "0.100000",
            "vacancy_exempt": False, "rounding_rule": "FLOOR",
            "minimum_fee": 0}


def normal_snapshot(plan_id, code, version=1):
    return {"fee_plan_id": plan_id, "fee_plan_version": version,
            "fee_plan_snapshot": plan_snapshot(code, version),
            "start_date": "2026-11-01", "end_date": None}


def g106_snapshot(code, version=1):
    return {"fee_plan_snapshot": plan_snapshot(code, version),
            "charge_rule_snapshot": {},
            "source": "MIGRATION",
            "migration": {"source": "MIGRATION", "baseline_date": "2026-03-31"}}


def seed_ledger(account_id, contract_id, category, amount, tag):
    sql(f"""INSERT INTO fund_ledger_entries
           (tenant_id, entry_code, transaction_group_id, fund_account_id,
            management_contract_id, fund_category, entry_type, direction,
            amount, posting_date, accounting_month, source_type, source_id)
           VALUES (1, 'FIXKLED-{tag}', 'FIXKLED-{tag}', {account_id},
           {contract_id}, '{category}', 'OPENING', 'IN', {amount},
           '2026-11-05', '2026-11-01', 'OPENING_BALANCE', 0)""")


def allocate(payment_id, charge_id, amount):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/allocations",
                                {"charge_id": charge_id, "amount": amount})
    assert status == 201, (status, body)
    return body["id"]


def attribute(payment_id, contract_id):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/attributions", {
        "management_contract_id": contract_id, "basis_kind": "MANUAL",
        "basis_detail": {"note": "FIXK帰属"}})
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


def make_destination(payee_party_id, kana=None, number="7654321",
                     effective_from="2026-11-01", holder="ﾔﾏﾀﾞﾀﾛｳ"):
    payload = {"payee_party_id": payee_party_id, "bank_code": "0030",
               "branch_code": "030", "bank_account_type": "ORDINARY",
               "bank_account_number": number,
               "bank_account_holder": holder,
               "effective_from": effective_from}
    if kana:
        payload.update(kana)
    status, body = finance.call("POST", f"{G102}/remittance-destinations",
                                payload)
    if status != 201 and kana:
        # Baseline form (red runs): the create endpoint rejects the
        # kana fields outright (422). Fall back to the kana-less form
        # so the fixture exists; FIXK5-01 records the dropped fields.
        payload = {k: v for k, v in payload.items()
                   if k not in ("bank_name_kana", "branch_name_kana")}
        status, body = finance.call(
            "POST", f"{G102}/remittance-destinations", payload)
    assert status == 201, (status, body)
    dest_id = body["id"]
    status, body = exec1.call(
        "POST", f"{G102}/remittance-destinations/{dest_id}/confirm",
        {"version": body["version"]})
    assert status == 200, (status, body)
    return dest_id


def mk_party(code):
    sql(f"""INSERT INTO parties (tenant_id, party_code, party_type,
            display_name, status, created_by, updated_by)
            VALUES (1, '{code}', 'individual', '{code}', 'ACTIVE', 4, 4)""")
    return int(sql(f"SELECT id FROM parties WHERE party_code='{code}'"))


def terms_snapshot_of(contract_id, version=1):
    raw = sql1("SELECT terms_snapshot FROM contract_terms_versions "
               f"WHERE contract_id={contract_id} AND terms_version={version}")
    return json.loads(raw) if raw else None



# ===========================================================================
# Shared fixtures: fund accounts, CSV profile, cutover, base destination
# ===========================================================================
company_account = make_account("FIXK-COMPANY", "COMPANY_FUNDS", "7654321")
owner_account = make_account("FIXK-OWNER", "OWNER_FUNDS", "1002003")
profile_id = make_profile()
PAYEE = mk_party("FIXKPAYEE")
activate_cutover()
make_destination(BASE_PAYEE,
                 kana={"bank_name_kana": "ｱｵｿﾞﾗｷﾞﾝｺｳ",
                       "branch_name_kana": "ﾅｺﾞﾔ"},
                 effective_from="2026-01-01")


def settle_finalize(contract_id, month):
    status, body = finance.call("POST", f"{G103}/settlements/generate",
                                {"management_contract_id": contract_id,
                                 "period_month": month})
    assert status == 201, (status, body)
    stl = body["id"]
    finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
    status, body = finance.call(
        "POST", f"{G103}/settlements/{stl}/finalize", {})
    assert status == 200, (status, body)
    return stl


def obligation_of(settlement_id):
    s, b = finance.call("GET",
                        f"{G103}/settlements/{settlement_id}/obligation")
    assert s == 200, (s, b)
    return b


# ===========================================================================
# WS-1 (F-R5-04): terms snapshot fee_plan keys recomposition
# ===========================================================================
EP1 = "/api/rental/maintenance/recompose-terms-snapshot-fee-plan-keys"
k1_plan = make_plan("FIXK1P", 1, "0.050000")
k1 = clone_contract("WS1A")
sql(f"UPDATE management_contracts SET fee_plan_id={k1_plan}, "
    f"fee_plan_version=1 WHERE id={k1}")
set_terms(k1, g106_snapshot("FIXK1P"))
K1_BEFORE = terms_snapshot_of(k1)

k1b_plan = make_plan("FIXK1B", 1, "0.050000")
k1b = clone_contract("WS1B")
sql(f"UPDATE management_contracts SET fee_plan_id={k1b_plan}, "
    f"fee_plan_version=1 WHERE id={k1b}")
snap1b = g106_snapshot("FIXK1B")
snap1b["fee_plan_snapshot"] = plan_snapshot("FIXK1ZZZ")
set_terms(k1b, snap1b)
K1B_BEFORE = terms_snapshot_of(k1b)

k1d = clone_contract("WS1D")  # no terms version at all

k1c_plan = make_plan("FIXK1C", 1, "0.050000")
k1c = clone_contract("WS1C")
sql(f"UPDATE management_contracts SET fee_plan_id={k1c_plan}, "
    f"fee_plan_version=1 WHERE id={k1c}")
set_terms(k1c, normal_snapshot(k1c_plan, "FIXK1C"))
K1C_BEFORE = terms_snapshot_of(k1c)


def fee_generate(contract_id, month="2026-11-01"):
    return finance.call("POST", f"{G103}/management-fees/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})


s0, b0 = fee_generate(k1)
r0 = (b0.get("results") or [{}])[0] if isinstance(b0, dict) else {}
check("FIXK1-00 pre-correction: management fee generation over the "
      "g106-shape terms version FAILS (fee_plan_id missing)",
      s0 == 200 and r0.get("status") == "FAILED"
      and "fee_plan_id" in str(r0.get("reason") or ""),
      f"{s0} {str(b0)[:240]}")

status1, body1 = manager.call("POST", EP1, {})
recomposed_ids = body1.get("recomposed_contract_ids") or []
skipped_ids = body1.get("skipped_contract_ids") or {}
check("FIXK1-01 endpoint exists and recomposes exactly the g106-shape "
      "fixture contract (full fixture set counted, no sampling)",
      status1 == 200 and k1 in recomposed_ids
      and body1.get("recomposed") == len(recomposed_ids)
      and body1.get("skipped") == sum(len(v) for v in skipped_ids.values())
      and k1c not in recomposed_ids,
      f"{status1} {body1}")
# NOTE (WS-1 / FEE_PLAN_MISSING): the FEE_PLAN_MISSING skip branch of
# the recomposition endpoint is unreachable with normal data --
# management_contracts.fee_plan_id is NOT NULL with a foreign key, so
# a contract row without a fee plan cannot exist (fixture attempts
# fail with MySQL ERROR 1048). The branch is kept for symmetry with
# the FIX-J WS-B endpoint and so that the skip-reason accounting
# stays complete (FEE_PLAN_MISSING / PLAN_SNAPSHOT_MISMATCH /
# NO_TERMS_VERSION); it is not exercised by a fixture in this suite.
check("FIXK1-02 fail-closed skips are counted with distinct reasons: "
      "PLAN_SNAPSHOT_MISMATCH (WS1B) and NO_TERMS_VERSION (WS1D); "
      "their snapshots are unchanged",
      k1b in (skipped_ids.get("PLAN_SNAPSHOT_MISMATCH") or [])
      and k1d in (skipped_ids.get("NO_TERMS_VERSION") or [])
      and terms_snapshot_of(k1b) == K1B_BEFORE,
      f"{status1} {body1}")
after1 = terms_snapshot_of(k1)
check("FIXK1-03 recomposed snapshot carries fee_plan_id / "
      "fee_plan_version equal to the contract row frozen values, and "
      "every other embedded element is unchanged",
      after1 is not None
      and after1.get("fee_plan_id") == k1_plan
      and after1.get("fee_plan_version") == 1
      and {k: v for k, v in after1.items()
           if k not in ("fee_plan_id", "fee_plan_version")} == K1_BEFORE,
      f"{after1}")
check("FIXK1-04 contract row untouched, no new terms version created, "
      "positive-form fixture byte-identical (no-op)",
      sql1("SELECT CONCAT(fee_plan_id, ':', fee_plan_version) "
           f"FROM management_contracts WHERE id={k1}") == f"{k1_plan}:1"
      and sql("SELECT COUNT(*) FROM contract_terms_versions "
              f"WHERE contract_id={k1}") == "1"
      and terms_snapshot_of(k1c) == K1C_BEFORE, "")
s5, b5 = fee_generate(k1)
r5 = (b5.get("results") or [{}])[0] if isinstance(b5, dict) else {}
check("FIXK1-05 after recomposition, management fee generation "
      "succeeds for the fixture contract (fee_segments resolves via "
      "FROZEN_PLAN_ROW / embedded snapshot)",
      s5 == 200 and r5.get("status") in ("GENERATED", "NO_DIFFERENCE"),
      f"{s5} {str(b5)[:240]}")
status2, body2 = manager.call("POST", EP1, {})
check("FIXK1-06 idempotent re-run: the fixture contract is not "
      "recomposed again and its snapshot is unchanged",
      status2 == 200
      and k1 not in (body2.get("recomposed_contract_ids") or [])
      and terms_snapshot_of(k1) == after1,
      f"{status2} {body2}")
check("FIXK1-07 audit row recorded for the recomposition action",
      int(sql1("SELECT COUNT(*) FROM audit_events WHERE action="
               "'rental.maintenance.terms_snapshot_fee_plan_keys_recomposed'")
          or 0) >= 1, "")


# ===========================================================================
# WS-2 (F-R5-05): contract_available103 attribution by received_date
# ===========================================================================
k2_plan = make_plan("FIXK2P", 1, "0.050000")
k2 = clone_contract("WS2")
sql(f"UPDATE management_contracts SET fee_plan_id={k2_plan}, "
    f"fee_plan_version=1 WHERE id={k2}")
set_terms(k2, normal_snapshot(k2_plan, "FIXK2P"),
          effective_from="2026-01-01")
charge_apr = clone_charge(k2, 50000, "2026-04-01", "WS2APR")
charge_may = clone_charge(k2, 30000, "2026-05-01", "WS2MAY")
charge_jun = clone_charge(k2, 20000, "2026-06-01", "WS2JUN")
pay_apr, _ = make_payment(owner_account, profile_id, "TXN-FIXK2-001",
                          "2026/04/20", 80000, TENANT_NAME)
attribute(pay_apr, k2)
alloc_apr = allocate(pay_apr, charge_apr, 50000)
alloc_may = allocate(pay_apr, charge_may, 30000)
pay_adv, _ = make_payment(owner_account, profile_id, "TXN-FIXK2-002",
                          "2026/04/25", 20000, TENANT_NAME)
attribute(pay_adv, k2)
alloc_jun = allocate(pay_adv, charge_jun, 20000)
ALLOC_DATES_BEFORE = sql1(
    "SELECT GROUP_CONCAT(CONCAT(id, '=', allocation_date) ORDER BY id) "
    f"FROM payment_allocations WHERE id IN ({alloc_apr},{alloc_may},{alloc_jun})")

status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": k2,
                             "period_month": "2026-04-01"})
check("FIXK2-01 April settlement captures the April-received payment "
      "allocated in the execution month (November): payable includes "
      "the 50000 April allocation -- baseline captures 0",
      status == 201 and int(body.get("payable_amount") or 0) == 50000,
      f"{status} {str(body)[:300]}")
stl_apr = body.get("id") if isinstance(body, dict) else None
check("FIXK2-02 attribution is by received_date only: the same "
      "payment's May-service allocation is NOT captured in April "
      "(eligible = max(received Apr, service May) = May), and the "
      "June-service advance allocation is NOT captured either",
      status == 201 and int(body.get("payable_amount") or 0) == 50000,
      f"{status} {str(body)[:300]}")
# Finalize the April settlement first: the FINALIZED consumption
# must then exclude the April allocation from every later capture.
if stl_apr:
    finance.call("POST", f"{G103}/settlements/{stl_apr}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl_apr}/approve", {})
    s_fin, b_fin = finance.call(
        "POST", f"{G103}/settlements/{stl_apr}/finalize", {})
else:
    s_fin, b_fin = 0, {}
check("FIXK2-03 the April settlement finalizes (gate facts landed: "
      "cutover ACTIVATED, destination ACTIVE for the payee)",
      s_fin == 200, f"{s_fin} {str(b_fin)[:200]}")
# Execute the April obligation to CONFIRMED through the regular batch
# flow (the frozen Available pool counts an OPEN obligation against
# the finalized payable until it is executed). On the baseline the
# April settlement never finalizes, so no obligation exists and this
# block is skipped; FIXK2-04 then records the failure as a check.
oid_apr_raw = sql1(
    f"SELECT id FROM remittance_obligations WHERE settlement_id={stl_apr}") \
    if stl_apr else ""
if oid_apr_raw:
    oid_apr_id = int(oid_apr_raw)
    acct_apr = int(sql1(
        f"SELECT fund_account_id FROM remittance_obligations "
        f"WHERE id={oid_apr_id}"))
    s_ic, b_ic = exec1.call(
        "POST", f"{G103}/fund-accounts/{acct_apr}/identity-correction", {
            "fields": {"bank_name_kana": "ｱｵｿﾞﾗｷﾞﾝｺｳ",
                       "branch_name_kana": "ﾅｺﾞﾔ",
                       "remitter_name_kana": "ｽﾏｲﾀﾛｳ",
                       "remitter_code": "1234567890"},
            "reason": "FIXK WS-2 execution fixture",
            "evidence_ref": "fixk2-evidence",
            "approval_ref": "fixk2-approval"})
    assert s_ic == 200, (s_ic, b_ic)
    s, b = finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": acct_apr, "transfer_date": "2026-11-25",
        "obligation_ids": [oid_apr_id]})
    assert s == 201, (s, b)
    batch_apr = b
    attempt_apr = b["lines"][0]["id"]
    exec1.call("POST",
               f"{G103}/remittance-batches/{batch_apr['id']}/approve", {})
    s, b = finance.call(
        "POST",
        f"{G103}/remittance-batches/{batch_apr['id']}/generate-file", {})
    assert s == 200, (s, str(b)[:200])
    finance.call("POST",
                 f"{G103}/remittance-batches/{batch_apr['id']}/submit",
                 {"bank_reference": "BANK-REF-FIXK2"})
    s, b = exec1.call("POST", f"{G103}/remittance-results/import", {
        "evidence_type": "BANK_RESULT_FILE",
        "lines": [{"attempt_id": attempt_apr, "result": "SUCCEEDED",
                   "actual_amount": 50000, "debit_confirmed": True,
                   "bank_reference": "BANK-REF-FIXK2"}]})
    assert s == 201, (s, b)
    assert sql1("SELECT status FROM remittance_obligations "
                f"WHERE id={oid_apr_id}") == "CONFIRMED"
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": k2,
                             "period_month": "2026-05-01"})
may_payable = int(body.get("payable_amount") or 0) \
    if isinstance(body, dict) else -1
check("FIXK2-04 May settlement captures only the May-service "
      "allocation (30000): the April allocation was consumed by the "
      "FINALIZED April settlement and is not captured twice, and the "
      "June advance allocation is not captured either",
      status == 201 and may_payable == 30000,
      f"{status} payable={may_payable} {str(body)[:300]}")
check("FIXK2-05 history untouched: existing allocations keep their "
      "allocation_date byte-identical after the fix",
      sql1("SELECT GROUP_CONCAT(CONCAT(id, '=', allocation_date) "
           "ORDER BY id) FROM payment_allocations "
           f"WHERE id IN ({alloc_apr},{alloc_may},{alloc_jun})")
      == ALLOC_DATES_BEFORE, "")
# Regenerating a submitted/finalized settlement is refused by the
# existing product guard (no silent double generation).
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": k2,
                             "period_month": "2026-04-01"})
check("FIXK2-06 regenerating the FINALIZED April settlement does "
      "not create a second capture (product guard 409, or a zero "
      "supplementary)",
      status == 409 or (status == 201
                        and int(body.get("payable_amount") or 0) == 0),
      f"{status} {str(body)[:200]}")

# ===========================================================================
# WS-4 (F-R5-08): expense refund ledger binding + correction path
# ===========================================================================
EP4 = "/api/rental/g103/maintenance/bind-expense-refund-ledger-entries"


def make_expense(contract_id, tag, amount, bearer="OWNER"):
    status, body = finance.call("POST", f"{G103}/expenses", {
        "management_contract_id": contract_id, "source_type": "MANUAL",
        "source_reference": f"FIXK-{tag}", "description": f"FIXK費用 {tag}",
        "amount": amount, "tax_amount": 0})
    assert status == 201, (status, body)
    item_id = body["id"]
    status, body = finance.call("POST", f"{G103}/expenses/{item_id}/liabilities",
                                {"liabilities": [{"cost_bearer_type": bearer,
                                                  "amount": amount,
                                                  "tax_amount": 0}]})
    assert status == 201, (status, body)
    liability_id = body["liability_ids"][0]
    status, body = finance.call("POST", f"{G103}/expenses/{item_id}/confirm", {})
    assert status == 200, (status, body)
    return item_id, liability_id


def bank_out_ref(account_id, amount, date="2026-11-25"):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '{date}', 'OUT', {amount},
                    '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
    txn_id = int(sql("SELECT MAX(id) FROM bank_transactions "
                     f"WHERE fund_account_id={account_id} "
                     "AND direction='OUT'"))
    return f"banktxn:{txn_id}"


def bank_in_id(account_id, amount, date="2026-11-25"):
    sql(f"""INSERT INTO bank_transactions
            (tenant_id, fund_account_id, transaction_date, direction,
             amount, counterparty_name, dedup_status, status,
             created_by, updated_by)
            VALUES (1, {account_id}, '{date}', 'IN', {amount},
                    '返金', 'CLEAN', 'IMPORTED', 4, 4)""")
    return int(sql("SELECT MAX(id) FROM bank_transactions "
                   f"WHERE fund_account_id={account_id} "
                   "AND direction='IN'"))


def make_instruction(code, payer_source, account_id, lines, key):
    return finance.call("POST", f"{G103}/payment-instructions", {
        "instruction_code": code, "payee_party_id": PAYEE,
        "payer_fund_source": payer_source, "fund_account_id": account_id,
        "scheduled_date": "2026-11-25", "idempotency_key": key,
        "lines": lines})


def approve_and_execute(ins_id):
    finance.call("POST", f"{G103}/payment-instructions/{ins_id}/submit", {})
    status, body = exec1.call(
        "POST", f"{G103}/payment-instructions/{ins_id}/approve", {})
    assert status == 200, (status, body)
    account_of = int(sql(
        "SELECT fund_account_id FROM expense_payment_instructions "
        f"WHERE id={ins_id}"))
    results = []
    for line in body["lines"]:
        s, b = finance.call(
            "POST", f"{G103}/payment-instructions/{ins_id}/lines/{line['id']}/execute",
            {"amount": line["amount"], "paid_date": "2026-11-25",
             "bank_evidence_ref": bank_out_ref(account_of, line["amount"])})
        results.append((s, b))
    return results


def derived_balance(account_id):
    raw = sql1(f"""SELECT COALESCE(SUM(CASE WHEN direction='IN'
                   THEN amount ELSE -amount END),0)
                   FROM fund_ledger_entries
                   WHERE tenant_id=1 AND fund_account_id={account_id}""")
    return int(raw or 0)


k4_plan = make_plan("FIXK4P", 1, "0.050000")
k4 = clone_contract("WS4A")
sql(f"UPDATE management_contracts SET fee_plan_id={k4_plan}, "
    f"fee_plan_version=1 WHERE id={k4}")
set_terms(k4, normal_snapshot(k4_plan, "FIXK4P"))
seed_ledger(company_account, k4, "COMPANY_FUNDS", 100000, "WS4SEED")
item4, liab4 = make_expense(k4, "WS4", 12000)
s, b = make_instruction("FIXK-WS4-INS", "COMPANY_FUNDS", company_account,
                        [{"liability_id": liab4, "amount": 12000,
                          "fund_source_kind": "FRESH_FUNDS"}], "fixk-ws4-ins")
approve_and_execute(b["id"])
pay_rf = int(sql(f"""SELECT id FROM expense_payments
                    WHERE liability_id={liab4} AND entry_kind='ACTUAL'
                    ORDER BY id LIMIT 1"""))

# COST_REDUCTION refund WITH bank_txn: baseline leaves the binding NULL.
bal_before = derived_balance(company_account)
txn_cr = bank_in_id(company_account, 3000)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_rf, "refund_kind": "COST_REDUCTION",
    "amount": 3000, "idempotency_key": "fixk-ws4-cr",
    "bank_txn_id": txn_cr})
refund_cr = body.get("refund_payment_id") if isinstance(body, dict) else None
bind_cr = sql1("SELECT fund_ledger_entry_id FROM expense_payments "
               f"WHERE id={refund_cr or 0}")
entry_cr = sql1("SELECT CONCAT(entry_type, ':', direction, ':', amount, "
                "':', source_type, ':', source_id, ':', reason) "
                "FROM fund_ledger_entries "
                f"WHERE id={bind_cr or 0}")
check("FIXK4-01 COST_REDUCTION refund with bank_txn binds a ledger "
      "entry in the same transaction (baseline: NULL binding)",
      status == 201 and bind_cr not in ("", "NULL", None)
      and entry_cr.startswith("EXPENSE_REFUND:IN:3000:EXPENSE_REFUND:"),
      f"{status} bind={bind_cr} entry={entry_cr}")
check("FIXK4-02 the bound entry carries the banktxn:{id} carrier and "
      "the derived account balance rises by the refund amount",
      entry_cr.endswith(f"banktxn:{txn_cr}")
      and derived_balance(company_account) == bal_before + 3000,
      f"entry={entry_cr} bal {bal_before} -> {derived_balance(company_account)}")
# Single-count: the same bank fact can no longer be converted/isolated.
s_iso, b_iso = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_cr}/isolate", {})
s_cvt, b_cvt = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_cr}/convert", {})
check("FIXK4-03 single-count: after the refund, isolate/convert of "
      "the same bank_txn are refused as already consumed",
      s_iso not in (200, 201) and s_cvt not in (200, 201),
      f"isolate={s_iso} convert={s_cvt}")
# Double refund on the same bank fact is refused by the M-40 conflict.
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_rf, "refund_kind": "COST_REDUCTION",
    "amount": 3000, "idempotency_key": "fixk-ws4-cr2",
    "bank_txn_id": txn_cr})
check("FIXK4-04 double refund on the same bank_txn is refused "
      "(existing M-40 conflict check)",
      status == 409, f"{status} {str(body)[:200]}")

# PAYMENT_WITHDRAWAL refund WITH bank_txn: same binding obligation.
bal_before = derived_balance(company_account)
txn_wd = bank_in_id(company_account, 2000)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_rf, "refund_kind": "PAYMENT_WITHDRAWAL",
    "amount": 2000, "idempotency_key": "fixk-ws4-wd",
    "bank_txn_id": txn_wd})
refund_wd = body.get("refund_payment_id") if isinstance(body, dict) else None
bind_wd = sql1("SELECT fund_ledger_entry_id FROM expense_payments "
               f"WHERE id={refund_wd or 0}")
check("FIXK4-05 PAYMENT_WITHDRAWAL refund with bank_txn also binds "
      "its ledger entry (both refund kinds, ruling K-7)",
      status == 201 and bind_wd not in ("", "NULL", None)
      and derived_balance(company_account) == bal_before + 2000,
      f"{status} bind={bind_wd}")

# DIRECT_PARTY original: refund keeps the no-ledger regular form.
item4d, liab4d = make_expense(k4, "WS4D", 5000)
status, body = finance.call("POST", f"{G103}/expenses/direct-payments", {
    "liability_id": liab4d, "amount": 5000, "paid_date": "2026-11-25",
    "payee_party_id": PAYEE, "evidence_ref": "direct:fixk-ws4d",
    "idempotency_key": "fixk-ws4d-pay"})
pay_dp = body.get("payment_id") if isinstance(body, dict) else None
ledger_count_before = int(sql1("SELECT COUNT(*) FROM fund_ledger_entries") or 0)
status, body = finance.call("POST", f"{G103}/expense-refunds", {
    "payment_id": pay_dp, "refund_kind": "COST_REDUCTION",
    "amount": 1000, "idempotency_key": "fixk-ws4d-refund"})
refund_dp = body.get("refund_payment_id") if isinstance(body, dict) else None
check("FIXK4-06 DIRECT_PARTY refund creates NO ledger entry "
      "(regular form preserved)",
      status == 201
      and sql1("SELECT fund_ledger_entry_id FROM expense_payments "
               f"WHERE id={refund_dp or 0}") in ("", "NULL")
      and int(sql1("SELECT COUNT(*) FROM fund_ledger_entries") or 0)
      == ledger_count_before,
      f"{status} {str(body)[:200]} pay_dp={pay_dp}")

# Correction path: a legacy NULL-binding refund row (fixture form,
# cloned from the real refund row) is corrected through the API only.
txn_corr = bank_in_id(company_account, 1500)
legacy_id = clone_row("expense_payments", int(refund_cr or 0), {
    "fund_ledger_entry_id": "NULL",
    "idempotency_key": "'fixk-ws4-legacy'",
    "paid_amount": "1500",
    "bank_evidence_ref": f"'banktxn:{txn_corr}'",
    "accounting_month": "'2026-11-01'"},
    "idempotency_key='fixk-ws4-legacy'")
bal_before = derived_balance(company_account)
status, body = finance.call("POST", EP4, {})
check("FIXK4-07 correction endpoint binds the legacy NULL-binding "
      "refund with a regular EXPENSE_REFUND correction entry "
      "(baseline: endpoint does not exist)",
      status == 200
      and legacy_id in (body.get("corrected_payment_ids") or [])
      and sql1("SELECT fund_ledger_entry_id FROM expense_payments "
               f"WHERE id={legacy_id}") not in ("", "NULL")
      and derived_balance(company_account) == bal_before + 1500,
      f"{status} {body}")
corr_entry = sql1(
    "SELECT CONCAT(source_type, ':', source_id, ':', direction, ':', "
    "amount, ':', accounting_month, ':', reason) FROM fund_ledger_entries "
    f"WHERE source_type='EXPENSE_REFUND' AND source_id={legacy_id}")
check("FIXK4-08 correction entry: source is the payment itself, "
      "accounting_month is the original refund month (unlocked), and "
      "the reason carries the banktxn carrier",
      corr_entry.startswith(f"EXPENSE_REFUND:{legacy_id}:IN:1500:2026-11-01")
      and f"banktxn:{txn_corr}" in corr_entry,
      f"{corr_entry}")
status, body = finance.call("POST", EP4, {})
check("FIXK4-09 correction re-run is a no-op for the corrected row",
      status == 200
      and legacy_id not in (body.get("corrected_payment_ids") or []),
      f"{status} {body}")

# Carry-forward: a legacy row whose original month is LOCKED is
# carried to the next open month with the reason recorded.
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at)
       VALUES (UUID(), '2026-10', 1, 'CLOSED', '{}',
               'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
               4, NOW())""")
txn_carry = bank_in_id(company_account, 1200)
carry_id = clone_row("expense_payments", int(refund_cr or 0), {
    "fund_ledger_entry_id": "NULL",
    "idempotency_key": "'fixk-ws4-carry'",
    "paid_amount": "1200",
    "bank_evidence_ref": f"'banktxn:{txn_carry}'",
    "accounting_month": "'2026-10-01'"},
    "idempotency_key='fixk-ws4-carry'")
status, body = finance.call("POST", EP4, {})
carry_entry = sql1(
    "SELECT CONCAT(accounting_month, ':', reason) FROM fund_ledger_entries "
    f"WHERE source_type='EXPENSE_REFUND' AND source_id={carry_id}")
check("FIXK4-10 locked original month is carried forward per "
      "_next_open_month semantics (to 2026-11) with the carry reason "
      "recorded in the entry reason / audit",
      status == 200
      and carry_id in (body.get("corrected_payment_ids") or [])
      and carry_id in (body.get("carried_payment_ids") or [])
      and carry_entry.startswith("2026-11-01")
      and "carried_from:2026-10" in carry_entry,
      f"{status} {body} entry={carry_entry}")
# Full-set closure scan over the suite data set (contract 7.3 literal
# predicate: payer_fund_source='COMPANY_FUNDS' AND entry_kind='ACTUAL'
# AND fund_ledger_entry_id IS NULL; DIRECT_PARTY is structurally
# excluded by the fund-source condition. No refund-row refinement.)
null_bindings = sql1(
    "SELECT GROUP_CONCAT(id) FROM expense_payments WHERE tenant_id=1 "
    "AND payer_fund_source='COMPANY_FUNDS' AND entry_kind='ACTUAL' "
    "AND fund_ledger_entry_id IS NULL")
check("FIXK4-11 closure scan: the contract 7.3 literal predicate "
      "over the whole suite data set returns 0 rows after the "
      "corrections",
      null_bindings in ("", "NULL", None), f"{null_bindings}")

# ===========================================================================
# WS-5 (F-R5-06 product side): destination kana intake + obligation
# destination_snapshot kana recomposition (form beta)
# ===========================================================================
EP5 = "/api/rental/g103/maintenance/recompose-obligation-destination-kana"
KANA = {"bank_name_kana": "ﾐﾂｲｽﾐﾄﾓ", "branch_name_kana": "ﾅｺﾞﾔ"}


def obligation_of(settlement_id):
    raw = sql1("SELECT CONCAT(id, ':', fund_account_id) FROM "
               "remittance_obligations "
               f"WHERE settlement_id={settlement_id}")
    oid, acct = raw.split(":")
    return int(oid), int(acct)


def obligation_snapshot(oid):
    raw = sql1("SELECT destination_snapshot FROM remittance_obligations "
               f"WHERE id={oid}")
    return json.loads(raw) if raw else {}


_AMOUNTS = {"A": 40000, "B": 41000, "C": 42000, "D": 43000, "E": 44000}


def settled_obligation(tag, payee, month="2026-11-01", amount=None):
    amount = amount or _AMOUNTS[tag]
    plan = make_plan(f"FIXK5{tag}", 1, "0.050000")
    contract = clone_contract(f"WS5{tag}", {"payee_party_id": str(payee)})
    sql(f"UPDATE management_contracts SET fee_plan_id={plan}, "
        f"fee_plan_version=1 WHERE id={contract}")
    set_terms(contract, normal_snapshot(plan, f"FIXK5{tag}"))
    charge = clone_charge(contract, amount, month, f"WS5{tag}")
    pay, _ = make_payment(owner_account, profile_id, f"TXN-FIXK5-{tag}",
                          "2026/11/16", amount, TENANT_NAME + tag)
    attribute(pay, contract)
    allocate(pay, charge, amount)
    stl = settle_finalize(contract, month)
    return obligation_of(stl)


# A.1: kana given at creation is persisted (baseline: silently dropped).
p51 = mk_party("FIXK-P51")
dest51 = make_destination(p51, kana=KANA, number="7655111")
saved51 = sql1("SELECT CONCAT(COALESCE(bank_name_kana,'NULL'), ':', "
               "COALESCE(branch_name_kana,'NULL')) "
               f"FROM remittance_destinations WHERE id={dest51}")
check("FIXK5-01 destination created WITH kana fields persists them "
      "(baseline: the create endpoint does not accept the fields)",
      saved51 == "ﾐﾂｲｽﾐﾄﾓ:ﾅｺﾞﾔ", f"{saved51}")
oid51, _ = settled_obligation("A", p51)
snap51 = obligation_snapshot(oid51)
check("FIXK5-02 an obligation generated afterwards carries the kana "
      "values in its frozen destination_snapshot",
      snap51.get("bank_name_kana") == "ﾐﾂｲｽﾐﾄﾓ"
      and snap51.get("branch_name_kana") == "ﾅｺﾞﾔ",
      f"{snap51}")

# A.1 legacy form: no kana at creation stays NULL.
p52 = mk_party("FIXK-P52")
dest52 = make_destination(p52, kana=None, number="7655222")
saved52 = sql1("SELECT CONCAT(COALESCE(bank_name_kana,'NULL'), ':', "
               "COALESCE(branch_name_kana,'NULL')) "
               f"FROM remittance_destinations WHERE id={dest52}")
check("FIXK5-03 kana-less creation keeps the legacy NULL behaviour",
      saved52 == "NULL:NULL", f"{saved52}")

# A.2 target: obligation frozen without kana; the payee's current
# ACTIVE version later gains kana (new version + confirm).
oid52, _ = settled_obligation("B", p52)
snap52_before = obligation_snapshot(oid52)
dest52v2 = make_destination(p52, kana=KANA, number="7655222",
                            effective_from="2026-11-02")
# Identity-guard fixture: snapshot account number differs from the
# current ACTIVE version.
p53 = mk_party("FIXK-P53")
make_destination(p53, kana=None, number="7655333")
oid53, _ = settled_obligation("C", p53)
snap53_before = obligation_snapshot(oid53)
make_destination(p53, kana=KANA, number="7655999",
                 effective_from="2026-11-02")
# Still-missing fixture: ACTIVE version has no kana either.
p54 = mk_party("FIXK-P54")
make_destination(p54, kana=None, number="7655444")
oid54, _ = settled_obligation("D", p54)
# Executed fixture: an attempt with a recorded result + generated file.
p55 = mk_party("FIXK-P55")
make_destination(p55, kana=None, number="7655555")
oid55, _ = settled_obligation("E", p55)
make_destination(p55, kana=KANA, number="7655555",
                 effective_from="2026-11-02")
file55 = clone_row("stored_files", int(sql(
    "SELECT id FROM stored_files ORDER BY id LIMIT 1")), {
        "storage_key": "'fixk5-executed-fixture.txt'",
        "original_name": "'fixk5.txt'"}, "storage_key='fixk5-executed-fixture.txt'")
acct55 = int(sql1("SELECT fund_account_id FROM remittance_obligations "
                  f"WHERE id={oid55}"))
sql(f"""INSERT INTO remittance_batches (tenant_id, batch_code,
        fund_account_id, file_hash, total_amount, row_count,
        generated_at, file_id, batch_status, transfer_date,
        created_by, updated_by, created_actor_type)
        VALUES (1, 'RB-FIXK5-EXEC', {acct55},
                'fixk5execfilehash00000000000000000000000000000000000000000000',
                44000, 1, NOW(), {file55}, 'GENERATED', '2026-11-30',
                4, 4, 'USER')""")
batch55 = int(sql("SELECT id FROM remittance_batches "
                  "WHERE batch_code='RB-FIXK5-EXEC'"))
sql(f"""INSERT INTO remittance_attempts (tenant_id, obligation_id,
        attempt_seq, batch_id, attempt_amount, row_no, result,
        created_by, updated_by)
        VALUES (1, {oid55}, 1, {batch55}, 44000, 1, 'SUCCESS', 4, 4)""")

status, body = finance.call("POST", EP5, {})
check("FIXK5-04 recomposition endpoint exists and recomposes exactly "
      "the kana-missing unexecuted obligation whose ACTIVE version "
      "now holds kana (baseline: endpoint does not exist)",
      status == 200
      and oid52 in (body.get("recomposed_obligation_ids") or []),
      f"{status} {body}")
snap52 = obligation_snapshot(oid52)
check("FIXK5-05 recomposed snapshot: kana equals the current ACTIVE "
      "version and every other snapshot element is unchanged",
      snap52.get("bank_name_kana") == "ﾐﾂｲｽﾐﾄﾓ"
      and snap52.get("branch_name_kana") == "ﾅｺﾞﾔ"
      and {k: v for k, v in snap52.items()
           if k not in ("bank_name_kana", "branch_name_kana")}
      == {k: v for k, v in snap52_before.items()
          if k not in ("bank_name_kana", "branch_name_kana")},
      f"{snap52}")
skips = body.get("skipped_obligation_ids") or {} if isinstance(body, dict) else {}
check("FIXK5-06 identity guard: the obligation whose snapshot account "
      "number differs from the ACTIVE version is skipped as a "
      "destination change and its snapshot is unchanged",
      oid53 in (skips.get("DESTINATION_IDENTITY_MISMATCH") or [])
      and obligation_snapshot(oid53) == snap53_before,
      f"{body}")
check("FIXK5-07 still-missing kana on the ACTIVE version is a "
      "fail-closed counted skip; the executed obligation is out of "
      "scope",
      oid54 in (skips.get("KANA_STILL_MISSING") or [])
      and oid55 in (skips.get("ALREADY_EXECUTED") or []),
      f"{body}")
status, body = finance.call("POST", EP5, {})
check("FIXK5-08 idempotent re-run: recomposed set is empty for the "
      "already-recomposed obligation",
      status == 200
      and oid52 not in (body.get("recomposed_obligation_ids") or [])
      and obligation_snapshot(oid52) == snap52,
      f"{status} {body}")

# Zengin closure: with the remitter account's kana established through
# the regular identity-correction path, a batch over the recomposed
# obligation generates its file (the kana blocker is resolved).
acct52 = int(sql1("SELECT fund_account_id FROM remittance_obligations "
                  f"WHERE id={oid52}"))
status, body = exec1.call(
    "POST", f"{G103}/fund-accounts/{acct52}/identity-correction", {
        "fields": {"bank_name_kana": "ｱｵｿﾞﾗｷﾞﾝｺｳ",
                   "branch_name_kana": "ﾅｺﾞﾔ",
                   "remitter_name_kana": "ｽﾏｲﾀﾛｳ",
                   "remitter_code": "1234567890"},
        "reason": "FIXK WS-5 zengin closure fixture",
        "evidence_ref": "fixk5-evidence", "approval_ref": "fixk5-approval"})
check("FIXK5-09 remitter account kana established via the regular "
      "identity-correction path", status == 200, f"{status} {body}")
status, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": acct52, "transfer_date": "2026-11-30",
    "obligation_ids": [oid52]})
batch_id = batch.get("id") if isinstance(batch, dict) else None
if batch_id:
    exec1.call("POST", f"{G103}/remittance-batches/{batch_id}/approve", {})
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_id or 0}/generate-file", {})
check("FIXK5-10 zengin blocker resolved: the file for the batch "
      "containing the recomposed obligation is generated",
      status == 200 and bool(body.get("file_hash")),
      f"{status} {str(body)[:240]} batch={batch_id}")

print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
sys.exit(len(FAILURES))
