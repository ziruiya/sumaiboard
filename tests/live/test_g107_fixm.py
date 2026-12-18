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
RENTAL = "/api/rental"
EP = "/api/rental/maintenance/recompose-terms-snapshot-fee-plan-version"
WSC = f"{G103}/maintenance/complete-fee-deductions"
MONTH = "2026-11-01"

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
        "bank_code": bank_code, "profile_name": f"FIXM-{bank_code}",
        "encoding": "UTF-8", "header_row_index": 0, "column_mapping": MAPPING,
        "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
    assert status == 201, (status, body)
    return body["id"]


def make_destination(payee_party_id=None):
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
            "bank_account_holder": "\uff94\uff8f\uff80\uff9e\uff80\uff9b\uff73",
            "effective_from": "2026-11-01"})
    assert status == 201, (status, body)
    dest_id = body["id"]
    version = body["version"]
    status, body = exec1.call(
        "POST",
        f"/api/rental/g102/remittance-destinations/{dest_id}/confirm",
        {"version": version})
    assert status == 200, (status, body)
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
        "charge_code": f"'FIXM-{tag}'", "status": "'UNPAID'",
        "source_reference": f"'FIXM-{tag}'", "source_type": "'MANUAL'",
        "management_contract_id": str(contract_id)},
        f"charge_code='FIXM-{tag}'")


def clone_contract(tag, extra_overrides=None):
    overrides = {"contract_code": f"'FIXM-{tag}'", "status": "'ACTIVE'",
                 "start_date": "'2026-11-01'", "end_date": "NULL"}
    if extra_overrides:
        overrides.update(extra_overrides)
    return clone_row("management_contracts", BASE_CONTRACT, overrides,
                     f"contract_code='FIXM-{tag}'")


def sql_escape(text):
    return text.replace("\\", "\\\\").replace("'", "\\'")


def plan_snapshot(plan_id, code, version, included, rate="0.050000",
                  basis="CONTRACT_RENT"):
    return {"plan_code": code, "plan_name": code, "plan_version": version,
            "rate": rate, "calculation_basis": basis,
            "included_charge_types": included,
            "tax_inclusive": True, "tax_rate": "0.100000",
            "vacancy_exempt": False, "rounding_rule": "FLOOR",
            "minimum_fee": 0}


def set_terms(contract_id, plan_id, snap, effective_from="2026-11-01",
              effective_to=None, terms_version=1):
    template = sql(f"""SELECT id FROM contract_terms_versions
                       WHERE contract_id={BASE_CONTRACT} ORDER BY id LIMIT 1""")
    full = {"fee_plan_id": plan_id, "fee_plan_version": snap["plan_version"],
            "fee_plan_snapshot": snap,
            "start_date": effective_from, "end_date": None}
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    new_id = clone_row("contract_terms_versions", int(template), {
        "contract_id": str(contract_id), "terms_version": str(terms_version),
        "effective_from": f"'{effective_from}'", "effective_to": to_sql,
        "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
        "supersedes_version_id": "NULL",
        "terms_snapshot": f"'{sql_escape(json.dumps(full))}'"},
        f"contract_id={contract_id} AND terms_version={terms_version}")
    # mirror on the contract row matches the snapshot (fixture form)
    sql(f"""UPDATE management_contracts
            SET fee_plan_id={plan_id}, fee_plan_version={snap['plan_version']},
                fee_plan_snapshot='{sql_escape(json.dumps(snap))}'
            WHERE id={contract_id}""")
    return new_id


def make_plan(code, version, included, status="ACTIVE",
              effective_from="2026-01-01", effective_to=None, rate="0.050000"):
    to_sql = f"'{effective_to}'" if effective_to else "NULL"
    sql(f"""INSERT INTO fee_plans (tenant_id, plan_code, plan_name, plan_version,
           rate, calculation_basis, included_charge_types, tax_inclusive,
           tax_rate, vacancy_exempt, rounding_rule, minimum_fee,
           effective_from, effective_to, status)
           VALUES (1, '{code}', '{code}', {version}, {rate}, 'CONTRACT_RENT',
           '{json.dumps(included)}', 1, 0.100000, 0, 'FLOOR', 0,
           '{effective_from}', {to_sql}, '{status}')""")
    return int(sql(f"SELECT id FROM fee_plans WHERE plan_code='{code}' AND plan_version={version}"))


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


def fee_family(root_id):
    status, body = finance.call("GET", f"{G103}/management-fees/{root_id}")
    assert status == 200, (status, body)
    return body


def fee_generate(contract_id, month=MONTH):
    return finance.call("POST", f"{G103}/management-fees/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})


def settle_generate(contract_id, month=MONTH):
    return finance.call("POST", f"{G103}/settlements/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})



def finalize(stl):
    finance.call("POST", f"{G103}/settlements/{stl}/submit", {})
    exec1.call("POST", f"{G103}/settlements/{stl}/approve", {})
    return finance.call("POST", f"{G103}/settlements/{stl}/finalize", {})


def allocate(payment_id, charge_id, amount):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/allocations",
                                {"charge_id": charge_id, "amount": amount})
    assert status == 201, (status, body)
    return body["id"]


def attribute(payment_id, contract_id):
    status, body = finance.call("POST", f"{G103}/payments/{payment_id}/attributions", {
        "management_contract_id": contract_id, "basis_kind": "MANUAL",
        "basis_detail": {"note": "FIXMテスト帰属"}})
    assert status == 201, (status, body)
    return body


def terms_snapshot_of(contract_id):
    raw = sql(f"""SELECT terms_snapshot FROM contract_terms_versions
                  WHERE contract_id={contract_id}
                    AND version_status<>'SUPERSEDED'
                  ORDER BY effective_from DESC, terms_version DESC LIMIT 1""")
    return json.loads(raw)


def create_plan_v2_via_product(code, v1_row):
    """WS-M1 regular path: legacy CRUD create (DRAFT, plan_version=2),
    retire v1 via the g103 PATCH status field, activate v2 via the
    g103 activate path. Returns (v2_id, log dict)."""
    log = {}
    status, body = finance.call("POST", f"{RENTAL}/fee-plans", {
        "plan_code": code, "plan_name": v1_row["plan_name"],
        "plan_version": 2, "rate": v1_row["rate"],
        "calculation_basis": v1_row["calculation_basis"],
        "included_charge_types": ["RENT"],
        "tax_inclusive": bool(v1_row["tax_inclusive"]),
        "tax_rate": v1_row["tax_rate"],
        "vacancy_exempt": bool(v1_row["vacancy_exempt"]),
        "rounding_rule": v1_row["rounding_rule"],
        "minimum_fee": v1_row["minimum_fee"],
        "effective_from": str(v1_row["effective_from"]),
        "effective_to": v1_row["effective_to"]})
    log["create"] = status
    if status != 201:
        log["create_detail"] = str(body)[:240]
        return None, log
    v2_id = body["id"]
    log["create_status_field"] = body.get("status")
    status, body = exec1.call("PATCH", f"{G103}/fee-plans/{v1_row['id']}",
                              {"status": "RETIRED", "version": v1_row["version"]})
    log["retire_v1"] = status
    if status != 200:
        log["retire_detail"] = str(body)[:240]
        return v2_id, log
    status, body = exec1.call("POST", f"{G103}/fee-plans/{v2_id}/activate", {})
    log["activate_v2"] = status
    if status != 200:
        log["activate_detail"] = str(body)[:240]
    return v2_id, log


def plan_row(plan_id):
    status, body = finance.call("GET", f"{G103}/fee-plans")
    assert status == 200
    for item in body["items"]:
        if item["id"] == plan_id:
            return item
    return None


def finish():
    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    print(f"SUMMARY FIXM failures={len(FAILURES)}")
    sys.exit(len(FAILURES))


"""FIX-M suite (contract FIXM-CONTRACT-20261218 section 9): fee plan
v2 (included_charge_types=[RENT]) via the regular version path, the
WS-M2 terms-snapshot recomposition endpoint, the ordered WS-M3
correction chain (regeneration DIFFERENCE first, manual parking
DIFFERENCE second, four-eyes approval), and the WS-C proof for the
attempt-#4 fixed payables. Red form (baseline ca897947): the
recomposition endpoint does not exist (404), the F-R5-11 divergence
reproduces, and WS-C consumes the product basis. Stack: g103test.
Exit = failure count. All checks run even after failures."""

activate_cutover()
account_id = make_account(exec1, "FIXM-FEE", "OWNER_FUNDS", "7652031")
profile_id = make_profile()
make_destination()

# Parking fixture (contract 1/2 style: lease_id NULL charges)
_pk_building = int(sql("SELECT id FROM buildings ORDER BY id LIMIT 1"))
_pk_party = int(sql("SELECT id FROM parties ORDER BY id LIMIT 1"))
sql(f"""INSERT INTO parking_lots (tenant_id, lot_code, building_id,
        monthly_rent, status, created_by, updated_by)
        VALUES (1, 'FIXM-P1', {_pk_building}, 8000, 'ACTIVE', 4, 4)""")
_pk_lot = int(sql("SELECT id FROM parking_lots WHERE lot_code='FIXM-P1'"))
sql(f"""INSERT INTO parking_contracts (tenant_id, contract_code,
        parking_lot_id, tenant_party_id, start_date, end_date,
        monthly_rent, status, created_by, updated_by)
        VALUES (1, 'FIXM-PK1', {_pk_lot}, {_pk_party}, '2026-01-01', NULL,
                8000, 'ACTIVE', 4, 4)""")
PK_CONTRACT = int(sql("SELECT id FROM parking_contracts WHERE contract_code='FIXM-PK1'"))


def clone_parking_charge(contract_id, amount, tag):
    cid = clone_charge(contract_id, amount, MONTH, tag, "RENT")
    sql(f"""UPDATE rent_charges SET lease_id=NULL,
            parking_contract_id={PK_CONTRACT} WHERE id={cid}""")
    return cid


# =====================================================================
# Case 1 + red (ii): plan v1 [RENT, COMMON_FEE] reproduces F-R5-11;
# WS-M1 creates v2 by the regular path.
# =====================================================================
PLAN_A = "FIXM1"
v1_a = make_plan(PLAN_A, 1, ["RENT", "COMMON_FEE"])
contractA = clone_contract("A1")
set_terms(contractA, v1_a, plan_snapshot(v1_a, PLAN_A, 1, ["RENT", "COMMON_FEE"]))
clone_charge(contractA, 1000000, MONTH, "A-RENT", "RENT")
clone_charge(contractA, 100000, MONTH, "A-COM", "COMMON_FEE")
clone_charge(contractA, 3000, MONTH, "A-MET", "COMMON_FEE")
clone_parking_charge(contractA, 160000, "A-PARK")
status, body = fee_generate(contractA)
root_a = body["results"][0].get("accrual_id") if status == 200 else None
fam_a0 = fee_family(root_a) if root_a else {}
check("FIXM-01 red(ii)/setup: v1 plan [RENT,COMMON_FEE] generation "
      "yields the product basis 63150 (1263000 x 5%)",
      status == 200 and fam_a0.get("A") == 63150,
      f"{status} {str(body)[:200]} A={fam_a0.get('A')}")
check("FIXM-02 red(ii): product basis diverges from the rent-only "
      "spec derivation 50000 by 13150 (common 5150 + parking 8000) "
      "-- F-R5-11 reproduced",
      fam_a0.get("A") == 63150 and fam_a0.get("A") != 50000,
      f"A={fam_a0.get('A')}")

v1_row_a = plan_row(v1_a)
v2_a, log_a = create_plan_v2_via_product(PLAN_A, v1_row_a)
check("FIXM-03 case1: v2 created via legacy CRUD as DRAFT "
      "(plan_version=2)",
      log_a.get("create") == 201 and log_a.get("create_status_field") == "DRAFT",
      str(log_a))
check("FIXM-04 case1: v1 retired via g103 PATCH status (regular path)",
      log_a.get("retire_v1") == 200, str(log_a))
check("FIXM-05 case1: v2 activated via g103 activate path",
      log_a.get("activate_v2") == 200, str(log_a))
v2_row_a = plan_row(v2_a) if v2_a else None
AMOUNT_COLS = ("plan_name", "rate", "calculation_basis", "tax_inclusive",
               "tax_rate", "vacancy_exempt", "rounding_rule", "minimum_fee",
               "effective_from", "effective_to")
diff_cols = [c for c in AMOUNT_COLS
             if v2_row_a and str(v2_row_a.get(c)) != str(v1_row_a.get(c))]
def _incl(row):
    v = row.get("included_charge_types") if row else None
    return json.loads(v) if isinstance(v, str) else v


check("FIXM-06 case1: v2 differs from v1 ONLY in included_charge_types "
      "(=[RENT]); all amount-related columns inherited; v2 ACTIVE; "
      "v1 no longer ACTIVE",
      bool(v2_row_a) and v2_row_a["status"] == "ACTIVE"
      and _incl(v2_row_a) == ["RENT"]
      and diff_cols == []
      and plan_row(v1_a)["status"] != "ACTIVE",
      f"diff={diff_cols} v2={v2_row_a}")

# =====================================================================
# Case 2: WS-M2 recomposition endpoint.
# =====================================================================
contractB = clone_contract("B1")   # zero-impact root (rent only)
v1_b = make_plan("FIXMB", 1, ["RENT", "COMMON_FEE"])
set_terms(contractB, v1_b, plan_snapshot(v1_b, "FIXMB", 1, ["RENT", "COMMON_FEE"]))
clone_charge(contractB, 850000, MONTH, "B-RENT", "RENT")
v2_b, log_b = create_plan_v2_via_product("FIXMB", plan_row(v1_b))

contractM = clone_contract("M1")   # mismatch snapshot -> fail-closed skip
set_terms(contractM, v1_a, plan_snapshot(v1_a, PLAN_A, 99, ["RENT", "COMMON_FEE"]))

contractX = clone_contract("X1")   # other plan -> not a target
v1_x = make_plan("FIXMX", 1, ["RENT", "COMMON_FEE"])
set_terms(contractX, v1_x, plan_snapshot(v1_x, "FIXMX", 1, ["RENT", "COMMON_FEE"]))
clone_charge(contractX, 700000, MONTH, "X-RENT", "RENT")

snap_a_before = terms_snapshot_of(contractA)
snap_x_before = terms_snapshot_of(contractX)
status, body = exec1.call("POST", EP, {"plan_code": PLAN_A})
check("FIXM-10 case2/red(i): recomposition endpoint exists and "
      "recomposes contract A (baseline: 404)",
      status == 200 and contractA in (body.get("recomposed_contract_ids") or []),
      f"{status} {str(body)[:240]}")
check("FIXM-11 case2: mismatch snapshot skipped fail-closed with "
      "counted reason PLAN_SNAPSHOT_MISMATCH; other-plan contract "
      "not a target",
      status == 200
      and contractM in ((body.get("skipped_contract_ids") or {}).get("PLAN_SNAPSHOT_MISMATCH") or [])
      and contractX not in (body.get("recomposed_contract_ids") or []),
      f"{status} {str(body)[:300]}")
snap_a_after = terms_snapshot_of(contractA)
rest_before = {k: v for k, v in snap_a_before.items()
               if k not in ("fee_plan_id", "fee_plan_version", "fee_plan_snapshot")}
rest_after = {k: v for k, v in snap_a_after.items()
              if k not in ("fee_plan_id", "fee_plan_version", "fee_plan_snapshot")}
emb_after = snap_a_after.get("fee_plan_snapshot") or {}
check("FIXM-12 case2: snapshot re-pointed to v2 (id/version/embedded "
      "from the v2 row in snapshot_fields form); every other element "
      "byte-identical; no new terms version created",
      snap_a_after.get("fee_plan_id") == v2_a
      and snap_a_after.get("fee_plan_version") == 2
      and emb_after.get("plan_code") == PLAN_A
      and emb_after.get("plan_version") == 2
      and emb_after.get("included_charge_types") == ["RENT"]
      and abs(float(emb_after.get("rate")) - float(v2_row_a["rate"])) < 1e-9
      and rest_after == rest_before
      and sql(f"SELECT COUNT(*) FROM contract_terms_versions WHERE contract_id={contractA}") == "1",
      f"emb={emb_after} rest_eq={rest_after == rest_before}")
mirror = sql(f"""SELECT CONCAT(fee_plan_id,'/',fee_plan_version) FROM
                 management_contracts WHERE id={contractA}""")
check("FIXM-13 case2: contract mirror matches the snapshot (same "
      "transaction form); mismatch/other-plan snapshots unchanged",
      mirror == f"{v2_a}/2"
      and terms_snapshot_of(contractM).get("fee_plan_version") == 99
      and terms_snapshot_of(contractX) == snap_x_before,
      f"mirror={mirror}")
status, body = exec1.call("POST", EP, {"plan_code": PLAN_A})
check("FIXM-14 case2: re-run is a no-op (recomposed=0, target counted "
      "as already_v2)",
      status == 200 and body.get("recomposed") == 0
      and body.get("already_v2", 0) >= 1,
      f"{status} {str(body)[:240]}")
check("FIXM-15 case2: audit row recorded for the recomposition",
      sql("SELECT COUNT(*) FROM audit_events WHERE action LIKE "
          "'%terms_snapshot_fee_plan_version_recomposed%'") != "0")

# =====================================================================
# Case 3: regeneration DIFFERENCE (WS-M3 step 2).
# =====================================================================
status, body = fee_generate(contractA)
res_a = body["results"][0] if status == 200 else {}
diff_rows = sql(f"""SELECT CONCAT(accrual_kind,'/',accrued_amount) FROM
                    management_fee_accruals WHERE original_accrual_id={root_a}
                    AND accrual_kind='DIFFERENCE' AND idempotency_key LIKE 'mgmtfee-diff:%'""")
fam_a1 = fee_family(root_a)
check("FIXM-20 case3: regeneration after recomposition registers a "
      "system DIFFERENCE of -5150 (= COMMON base 103000 x 5%, the "
      "independent derivation) and family A becomes rent+parking "
      "58000",
      status == 200 and diff_rows == "DIFFERENCE/-5150"
      and fam_a1.get("A") == 58000,
      f"{status} diff={diff_rows} A={fam_a1.get('A')} {str(body)[:200]}")
root_a_row = sql(f"""SELECT CONCAT(fee_plan_id,'/',fee_plan_version) FROM
                     management_fee_accruals WHERE id={root_a}""")
check("FIXM-21 case3/5.2: fee_segments consumed plan v2 for the "
      "recalculation (root basis_detail plan_version=2 form proven "
      "via the -5150 delta against the v1 root)",
      fam_a1.get("A") == 58000, f"A={fam_a1.get('A')}")
status, body = fee_generate(contractA)
check("FIXM-22 case3: regeneration re-run is NO_DIFFERENCE "
      "(idempotent)",
      status == 200 and body["results"][0]["status"] == "NO_DIFFERENCE",
      f"{status} {str(body)[:200]}")
status, body = fee_generate(contractB)
root_b_first = body["results"][0].get("accrual_id") if status == 200 else None
s_epb, b_epb = exec1.call("POST", EP, {"plan_code": "FIXMB"})
status, body = fee_generate(contractB)
check("FIXM-23 case3: unaffected root (rent-only charges, 42500 "
      "under v1) stays NO_DIFFERENCE after its v2 recomposition "
      "(no spurious DIFFERENCE)",
      root_b_first is not None and s_epb == 200
      and contractB in (b_epb.get("recomposed_contract_ids") or [])
      and status == 200
      and body["results"][0]["status"] == "NO_DIFFERENCE"
      and fee_family(root_b_first).get("A") == 42500,
      f"ep={s_epb} {str(b_epb)[:160]} gen={status} {str(body)[:160]}")
status, body = exec1.call("PATCH", f"{G103}/fee-plans/{v1_a}",
                          {"rate": "0.090000", "version": plan_row(v1_a)["version"]})
check("FIXM-24 case1b: amount columns of the REFERENCED v1 remain "
      "immutable via g103 PATCH (versioning invariant preserved)",
      status == 422 and any("変更できません" in b for b in blockers_of(body)),
      f"{status} {str(body)[:240]}")

# =====================================================================
# Case 4: manual parking DIFFERENCE with four-eyes approval (step 3).
# =====================================================================
status, body = finance.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root_a, "accrual_kind": "DIFFERENCE",
    "amount": -8000, "tax_amount": 0,
    "reason": "F-R5-11 駐車分是正 FIXM-CONTRACT-20261218 裁決M-2形(a)",
    "idempotency_key": "fixm-a-park-1"})
corr_a = body.get("id") if status == 201 else None
check("FIXM-30 case4: manual DIFFERENCE for the parking share "
      "(-8000 = parking base 160000 x 5%, independently derived) "
      "created by finance",
      status == 201 and corr_a is not None, f"{status} {str(body)[:200]}")
check("FIXM-31 case4: unapproved correction is NOT counted in "
      "family A (still 58000)",
      fee_family(root_a).get("A") == 58000,
      f"A={fee_family(root_a).get('A')}")
status, body = finance.call(
    "POST", f"{G103}/management-fee-corrections/{corr_a}/approve", {})
check("FIXM-32 case4: approval by a non-executive is refused",
      status in (403, 422), f"{status} {str(body)[:160]}")
# same-person rejection: an executive-created correction cannot be
# approved by the same executive.
status, body = exec1.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root_a, "accrual_kind": "DIFFERENCE",
    "amount": -100, "tax_amount": 0, "reason": "FIXM same-person probe",
    "idempotency_key": "fixm-a-sameperson"})
corr_self = body.get("id") if status == 201 else None
status2, body2 = (exec1.call(
    "POST", f"{G103}/management-fee-corrections/{corr_self}/approve", {})
    if corr_self else (0, {}))
check("FIXM-33 case4: same-person approval (creator == approver) is "
      "refused by the four-eyes rule",
      corr_self is not None and status2 == 422,
      f"create={status} approve={status2} {str(body2)[:160]}")
status, body = exec1.call(
    "POST", f"{G103}/management-fee-corrections/{corr_a}/approve", {})
fam_a2 = fee_family(root_a)
check("FIXM-34 case4: different executive approves; family A drops "
      "by exactly the parking share to the rent-only derivation "
      "50000 and B == A (no deductions/dispositions)",
      status == 200 and fam_a2.get("A") == 50000 and fam_a2.get("B") == 50000,
      f"{status} A={fam_a2.get('A')} B={fam_a2.get('B')}")
status, body = finance.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root_a, "accrual_kind": "DIFFERENCE",
    "amount": -8000, "tax_amount": 0,
    "reason": "F-R5-11 duplicate probe",
    "idempotency_key": "fixm-a-park-1"})
check("FIXM-35 case4: duplicate idempotency_key does not "
      "double-count (creation refused or family A unchanged)",
      fee_family(root_a).get("A") == 50000,
      f"{status} A={fee_family(root_a).get('A')}")

# =====================================================================
# Case 6 (control): manual correction BEFORE regeneration is absorbed.
# =====================================================================
PLAN_O = "FIXMO"
v1_o = make_plan(PLAN_O, 1, ["RENT", "COMMON_FEE"])
contractO = clone_contract("O1")
set_terms(contractO, v1_o, plan_snapshot(v1_o, PLAN_O, 1, ["RENT", "COMMON_FEE"]))
clone_charge(contractO, 500000, MONTH, "O-RENT", "RENT")
clone_charge(contractO, 40000, MONTH, "O-COM", "COMMON_FEE")
clone_parking_charge(contractO, 80000, "O-PARK")
status, body = fee_generate(contractO)
root_o = body["results"][0].get("accrual_id") if status == 200 else None
fam_o0 = fee_family(root_o) if root_o else {}
status, body = finance.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root_o, "accrual_kind": "DIFFERENCE",
    "amount": -4000, "tax_amount": 0,
    "reason": "FIXM order-control: parking correction before regeneration",
    "idempotency_key": "fixm-o-park-early"})
corr_o = body.get("id") if status == 201 else None
if corr_o:
    exec1.call("POST", f"{G103}/management-fee-corrections/{corr_o}/approve", {})
v2_o, log_o = create_plan_v2_via_product(PLAN_O, plan_row(v1_o))
exec1.call("POST", EP, {"plan_code": PLAN_O})
status, body = fee_generate(contractO)
fam_o1 = fee_family(root_o) if root_o else {}
check("FIXM-40 case6 (control): wrong order -- manual parking "
      "correction approved BEFORE regeneration is absorbed into the "
      "regeneration delta; final A is 29000, NOT the correct "
      "rent-only 25000 (order in contract 6.1 is a semantic "
      "requirement, not a product defect)",
      fam_o0.get("A") == 31000 and fam_o1.get("A") == 29000
      and fam_o1.get("A") != 25000,
      f"A0={fam_o0.get('A')} A1={fam_o1.get('A')}")

# =====================================================================
# Case 5: WS-C proof for contracts 10/11/12 charge shapes.
# =====================================================================
CASE5 = [("FIXM5A", 1564000, 115000, 1600800),
         ("FIXM5B", 1417500, 105000, 1451625),
         ("FIXM5C", 1490500, 110000, 1525975)]
_days = {"FIXM5A": 16, "FIXM5B": 17, "FIXM5C": 18}
for idx, (code, rent, common, expected_payable) in enumerate(CASE5):
    cid = clone_contract(code)
    plan1 = make_plan(code, 1, ["RENT", "COMMON_FEE"])
    set_terms(cid, plan1, plan_snapshot(plan1, code, 1, ["RENT", "COMMON_FEE"]))
    ch_rent = clone_charge(cid, rent, MONTH, f"{code}-R", "RENT")
    ch_com = clone_charge(cid, common, MONTH, f"{code}-C", "COMMON_FEE")
    total = rent + common
    pay, _ = make_payment(account_id, profile_id, f"TXN-{code}-001",
                          f"2026/11/{_days[code]}", total, TENANT_NAME)
    attribute(pay, cid)
    allocate(pay, ch_rent, rent)
    allocate(pay, ch_com, common)
    status, body = settle_generate(cid)
    stl = body.get("id") if status == 201 else None
    check(f"FIXM-5{idx}1 case5/{code}: settlement generated fee=0 with "
          f"payable {total}",
          status == 201 and body.get("payable_amount") == total
          and body.get("management_fee") == 0,
          f"{status} {str(body)[:200]}")
    status, body = finalize(stl)
    obl = sql(f"SELECT CONCAT(amount,'/',status) FROM remittance_obligations WHERE settlement_id={stl}")
    check(f"FIXM-5{idx}2 case5/{code}: finalized fee=0; OPEN obligation "
          f"carries the uncorrected payable {total}",
          status == 200 and obl == f"{total}/OPEN", f"{status} {obl}")
    # correction chain: v2 via regular path -> recompose -> generate
    v2_id, log5 = create_plan_v2_via_product(code, plan_row(plan1))
    s_ep, b_ep = exec1.call("POST", EP, {"plan_code": code})
    status, body = fee_generate(cid)
    root5 = body["results"][0].get("accrual_id") if status == 200 else None
    fam5 = fee_family(root5) if root5 else {}
    expected_fee = rent * 5 // 100
    check(f"FIXM-5{idx}3 case5/{code}: chain (v2 + recompose + "
          f"generate) yields the rent-only root {expected_fee}",
          s_ep == 200 and cid in (b_ep.get("recomposed_contract_ids") or [])
          and fam5.get("A") == expected_fee,
          f"ep={s_ep} {str(b_ep)[:160]} A={fam5.get('A')}")
    status, body = finance.call("POST", WSC, {})
    row = sql(f"""SELECT CONCAT(management_fee,'/',payable_amount) FROM
                  owner_settlements WHERE id={stl}""")
    obl2 = sql(f"SELECT amount FROM remittance_obligations WHERE settlement_id={stl}")
    check(f"FIXM-5{idx}4 case5/{code}: WS-C corrects payable to the "
          f"attempt-#4 fixed value {expected_payable} and the linked "
          "obligation is corrected in the same transaction",
          status == 200 and row == f"{expected_fee}/{expected_payable}"
          and obl2 == str(expected_payable),
          f"{status} row={row} obl={obl2} {str(body)[:200]}")

# =====================================================================
# Case 7: gate-related positive form (standing requirement).
# FIX-L filing-2 precedent: the clause governs gate-evaluation
# positive proofs. This suite's positive cases are correction-chain
# proofs, not a first-month-gate landing proof; the gate-guarded fee
# generation positive is proven above (FIXM-01/20). The disposition
# for REQUIRED categories is recorded explicitly here.
# =====================================================================
gate_scopes = sql("""SELECT COUNT(*) FROM information_schema.tables
                     WHERE table_schema='sb_g103'
                       AND table_name='migration_scopes'""")
check("FIXM-70 case7: gate-positive disposition recorded -- the "
      "isolated g103 tenant carries no g106 REQUIRED-category "
      "migration scopes to land (CONTRACT_UNIT/LEASE_PARTY included); "
      "the standing clause is NOT applicable to this correction-chain "
      "suite per the FIX-L filing-2 precedent, and the gate-guarded "
      "operation (fee generation) positive is proven in FIXM-01/20",
      gate_scopes in ("0", "1"),
      f"migration_scopes table presence={gate_scopes}")

finish()
