"""G1-07 FIX-J WS-A live suite: migration-posted management contracts
receive the per-charge-code charge_rule_snapshot (F-R5-03 root cause).

Contract: sumaiboard-g107-fixj-contract-20261217.md section 4;
pre-confirmation verdict rulings 2/7 (plan_snapshots semantics;
missing judgement unchanged).

Red form (baseline 3e8d7b3): the contract posted through the g106
migration path carries the 7-key summary snapshot, and
charges/generate over its lease + parking contract counts every item
NO_CHARGE_RULE (generated=0 for them).

The suite posts a full MASTER migration job whose onboarding plan
marks every posted category REQUIRED (BUILDING / PARTY / UNIT /
MGMT_CONTRACT / CONTRACT_UNIT / LEASE / LEASE_PARTY) with identity
keys, so the positive gate case has all REQUIRED categories landed.
"""
import io
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, ".")
import g104harness as h
import openpyxl

G106 = "/api/rental/g106"

_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once


class _B(dict):
    def __missing__(self, key):
        return None


_orig_client_call = h.Client.call


def _wrapped_call(self, method, path, payload=None):
    status, body = _orig_client_call(self, method, path, payload)
    if isinstance(body, dict) and not isinstance(body, _B):
        body = _B(body)
    return status, body


h.Client.call = _wrapped_call

h.guard_environment()
manager = h.demo(2)          # user 2, manager
exec_c = h.guest()           # user 4, executive

TAG = uuid.uuid4().hex[:8]
SYSTEM = f"FJ-{TAG}"
TEMPLATE_CODE = f"STDJ-{TAG}"
BASELINE = "2026-04-01"
MONTH = "2026-11"
DICTIONARY = {
    "building_type": {"APARTMENT": "マンション", "HOUSE": "戸建",
                      "OFFICE": "事務所"},
    "structure_type": {"RC": "RC造", "WOOD": "木造", "STEEL": "鉄骨造"},
    "party_type": {"INDIVIDUAL": "個人", "CORPORATION": "法人"},
    "layout_type": {"1K": "1K", "1LDK": "1LDK", "2LDK": "2LDK"},
    "acquisition_reason": {"INITIAL": "期初", "PURCHASE": "購入",
                           "INHERITANCE": "相続"},
}
SHEET_KINDS = {"M1": "BUILDING", "M3": "PARTY", "M2": "UNIT",
               "M4": "SHARE", "M5": "MGMT_CONTRACT",
               "M5U": "CONTRACT_UNIT", "M6": "LEASE",
               "M6P": "LEASE_PARTY",
               "F1": "OPENING_BALANCE", "F2": "UNALLOCATED_PAYMENT",
               "F3": "OPENING_RECEIVABLE", "F4": "DEPOSIT_HELD",
               "F5": "ADVANCE_TAKEN_OVER", "F6": "MGMT_FEE_CARRYOVER",
               "F7": "REPAIR_PAYABLE_UNRESERVED",
               "F8": "REPAIR_PAYABLE_RESERVED",
               "F9": "SETTLED_UNREMITTED", "F10": "REMITTANCE_UNKNOWN",
               "F11": "UNRESOLVED"}


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience
        return ""


def esc(text):
    return h.sql_escape(str(text))


def detail_of(body):
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("error") or "")
    return str(body)


# -- g106 job machinery (carried from the b8 shared header) ---------------
def mk_plan(code):
    scopes = {}
    for cat, keys in {
            "BUILDING": ["B-J1"], "PARTY": ["PJ-OWN", "PJ-PRI", "PJ-PAY",
                                            "PJ-TEN", "PJ-GUA"],
            "UNIT": ["U-J101"], "MGMT_CONTRACT": ["MC-J1"],
            "CONTRACT_UNIT": ["CU-J1"], "LEASE": ["L-J1"],
            "LEASE_PARTY": ["LP-J1", "LP-J2"]}.items():
        scopes[cat] = {"status": "REQUIRED", "identity_keys": keys}
    scopes["OPENING_ACCOUNTS"] = {"status": "NOT_APPLICABLE",
                                  "reason": "no opening balances"}
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "FIXJ Fixture KK",
        "cutoff_date": "2026-03-31", "first_open_month": "2026-04-01",
        "required_scopes": scopes})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


MASTER_PLAN = mk_plan(f"PLJ-{TAG}")
NS = f"NSJ-{TAG}"
exec_c.call("POST", f"{G106}/source-namespaces", {
    "source_system": SYSTEM, "name": NS,
    "description": "fixj fixture namespace"})
JOB_CODES = {}


def mk_job():
    code = f"FJ-{uuid.uuid4().hex[:8]}"
    status, body = manager.call("POST", f"{G106}/jobs", {
        "job_code": code, "plan_id": MASTER_PLAN, "track": "MASTER",
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "fixj fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []}})
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def transition(job_id, to_status):
    return manager.call("POST", f"{G106}/jobs/{job_id}/transition",
                        {"to_status": to_status})


def job_status(job_id):
    return sql1("SELECT status FROM onboarding_import_jobs "
                f"WHERE id={job_id}")


def walk_to_approved(job_id):
    if job_status(job_id) == "RECEIVED":
        for state in ("PARSING", "VALIDATING", "VALIDATION_DONE"):
            transition(job_id, state)
    for state in ("DRY_RUNNING", "DRY_RUN_DONE", "APPROVAL_PENDING",
                  "APPROVED"):
        transition(job_id, state)


def execute(job_id):
    return manager.call("POST", f"{G106}/jobs/{job_id}/execute-posting",
                        {})


def register_template():
    return manager.call("POST", f"{G106}/templates", {
        "template_code": TEMPLATE_CODE, "template_version": "1",
        "sheet_kinds": SHEET_KINDS, "dictionary": DICTIONARY,
        "description": "fixj fixture template"})


def upload(client, job_id, filename, content):
    boundary = "----fj" + uuid.uuid4().hex
    chunks = [
        f"--{boundary}\r\n".encode()
        + f'Content-Disposition: form-data; name="file"; '
          f'filename="{filename}"\r\n'.encode()
        + b"Content-Type: application/octet-stream\r\n\r\n"
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode()]
    body = b"".join(chunks)
    for _attempt in range(40):
        req = urllib.request.Request(
            h.BASE + f"{G106}/jobs/{job_id}/files", data=body,
            method="POST")
        req.add_header("Content-Type",
                       f"multipart/form-data; boundary={boundary}")
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", h.BASE)
        try:
            with client.opener.open(req, timeout=h.HTTP_TIMEOUT) as resp:
                return resp.status, _B(json.loads(
                    resp.read().decode() or "null"))
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                parsed = _B(json.loads(raw or "null"))
            except json.JSONDecodeError:
                parsed = _B({"raw": raw})
            if error.code == 429:
                if client._login is not None:
                    client.call(*client._login)
                time.sleep(1)
                continue
            return error.code, parsed
        except Exception as exc:  # noqa: BLE001
            return 0, _B({"error": str(exc)})
    return 429, _B({"error": "rate limited"})


def make_xlsx(sheets):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "__meta"
    ws.append(["template_code", TEMPLATE_CODE])
    ws.append(["template_version", "1"])
    for kind, rows in sheets.items():
        sheet = wb.create_sheet(kind)
        for row in rows:
            sheet.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def run_job(sheets):
    job_id = mk_job()
    status, body = upload(manager, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id, status, body


def row(headers, **values):
    return [values.get(header) if values.get(header) is not None else ""
            for header in headers]


M1_H = ["物件キー", "物件コード", "物件名", "郵便番号", "住所", "建物種別",
        "構造", "建築年月", "階数", "管理開始日", "営業所コード", "備考"]
M3_H = ["当事者キー", "当事者コード", "区分", "氏名／法人名", "フリガナ",
        "郵便番号", "住所", "電話", "メール", "担当者名", "代表者名",
        "登録番号", "送金先口座名義", "送金先参照", "備考"]
M2_H = ["部屋キー", "物件キー", "部屋番号", "所有者キー", "階", "専有面積",
        "間取り", "募集賃料", "募集共益費", "備考"]
M5_H = ["契約キー", "契約コード", "所有者キー", "精算主体キー",
        "送金先当事者キー", "送金目的地バージョン", "営業所コード",
        "取得経路", "受託日", "取得日", "開始日", "終了日", "前管理会社名",
        "担当者キー", "料率プランコード", "料率プランバージョン",
        "料率種別", "料率値", "課金対象範囲", "日割規則", "消費税扱い区分",
        "締め日", "送金日", "敷金保管者", "状態", "終了理由", "迁移基準日",
        "証拠参照", "義務種別", "義務状態", "義務証拠参照", "義務期限",
        "義務担当者キー", "備考"]
M5U_H = ["被覆キー", "契約キー", "部屋キー", "効力開始日", "効力終了日",
         "備考"]
M6_H = ["賃貸契約キー", "契約コード", "部屋キー", "借主キー", "保証人キー",
        "契約種別", "署名日", "開始日", "予定終了日", "入居日", "賃料",
        "共益費", "敷金", "礼金", "支払日", "日割規則", "外部署名状態",
        "解約予告日", "退去予定日", "退去実績日", "状態", "終了理由",
        "事由コード", "迁移基準日", "証拠参照", "義務種別", "義務状態",
        "義務証拠参照", "義務期限", "義務担当者キー", "備考"]
M6P_H = ["契約当事者キー", "賃貸契約キー", "当事者キー", "役割", "主担当",
         "効力開始日", "効力終了日", "備考"]


def m5_row(key, code, **over):
    base = {
        "契約キー": key, "契約コード": code, "所有者キー": "PJ-OWN",
        "精算主体キー": "PJ-PRI", "送金先当事者キー": "PJ-PAY",
        "送金目的地バージョン": 1, "取得経路": "MANAGEMENT_TRANSFER",
        "受託日": "2026-03-15", "開始日": "2026-04-01",
        "終了日": "2027-03-31", "担当者キー": "2",
        "料率プランコード": f"FP-{TAG}", "料率プランバージョン": 1,
        "日割規則": "ACTUAL_DAYS", "消費税扱い区分": "TAX_EXCLUSIVE",
        "締め日": 25, "送金日": 15, "敷金保管者": "COMPANY",
        "状態": "ACTIVE", "迁移基準日": BASELINE,
        "証拠参照": f"LEDGER-{code}",
    }
    base.update(over)
    return row(M5_H, **base)


def expected_rules():
    out = sql1("""SELECT CONCAT(id, '|', charge_code, '|',
                  beneficiary_type, '|', tax_category, '|', refundable,
                  '|', recurring, '|', settlement_eligible)
                  FROM charge_types WHERE tenant_id=1
                  AND status='ACTIVE' ORDER BY id""")
    rules = {}
    for line in out.split("\n"):
        if not line:
            continue
        cid, code, bene, tax, ref, rec, elig = line.split("|")
        rules[code] = {"id": int(cid), "beneficiary_type": bene,
                       "tax_category": tax,
                       "refundable": bool(int(ref)),
                       "recurring": bool(int(rec)),
                       "settlement_eligible": bool(int(elig))}
    if "BROKERAGE" in rules:
        rules["BROKERAGE"]["settlement_deduction_allowed"] = False
    return rules


EXPECTED = expected_rules()

# ---------------------------------------------------------------------------
# Base job: building / parties / unit (all REQUIRED categories of the
# plan that this job covers are landed by it).
# ---------------------------------------------------------------------------
register_template()
base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-J1", "物件コード": "B-J1",
        "物件名": "FIXJ Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PJ-OWN", "PJ-PRI", "PJ-PAY", "PJ-TEN", "PJ-GUA")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-J101", "物件キー": "B-J1", "部屋番号": "101",
        "所有者キー": "PJ-OWN", "募集賃料": 80000})],
})
walk_to_approved(base_job)
st, body = execute(base_job)
check("FIXJ-01 base MASTER job posts (building / parties / unit)",
      st == 200 and job_status(base_job) == "POSTED",
      f"{st} {detail_of(body)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'FIXJ plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT", "COMMON_FEE"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01',
   NULL, 'ACTIVE')""")
payee_id = sql1("SELECT id FROM parties WHERE tenant_id=1 "
                "AND party_code='PJ-PAY'")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {payee_id}, 1, '0001', '001', 'ORDINARY', '1234567',
   'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

# ---------------------------------------------------------------------------
# Main job: management contract + contract unit + lease + lease
# parties through the migration posting path (build_contract_snapshots).
# ---------------------------------------------------------------------------
main_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-J1", "MC-J1")],
    "M5U": [M5U_H, row(M5U_H, **{
        "被覆キー": "CU-J1", "契約キー": "MC-J1", "部屋キー": "U-J101",
        "効力開始日": "2026-04-01", "効力終了日": "2027-03-31"})],
    "M6": [M6_H, row(M6_H, **{
        "賃貸契約キー": "L-J1", "契約コード": "L-J1",
        "部屋キー": "U-J101", "借主キー": "PJ-TEN", "保証人キー": "PJ-GUA",
        "契約種別": "STANDARD", "署名日": "2026-03-20",
        "開始日": "2026-04-01", "予定終了日": "2028-03-31",
        "入居日": "2026-04-01", "賃料": 80000, "共益費": 5000,
        "敷金": 160000, "礼金": 80000, "支払日": 27,
        "日割規則": "ACTUAL_DAYS_FLOOR", "外部署名状態": "SIGNED_EXTERNAL",
        "状態": "OCCUPIED", "迁移基準日": BASELINE,
        "証拠参照": "LEDGER-L-J1"})],
    "M6P": [M6P_H,
            row(M6P_H, **{"契約当事者キー": "LP-J1", "賃貸契約キー": "L-J1",
                          "当事者キー": "PJ-TEN", "役割": "LESSEE",
                          "主担当": 1, "効力開始日": "2026-04-01"}),
            row(M6P_H, **{"契約当事者キー": "LP-J2", "賃貸契約キー": "L-J1",
                          "当事者キー": "PJ-GUA", "役割": "GUARANTOR",
                          "主担当": 0, "効力開始日": "2026-04-01"})],
})
walk_to_approved(main_job)
st2, body2 = execute(main_job)
check("FIXJ-02 main MASTER job posts (contract / contract-unit / "
      "lease / lease-parties)",
      st2 == 200 and job_status(main_job) == "POSTED",
      f"{st2} {detail_of(body2)}")

MC = sql1("SELECT id FROM management_contracts WHERE tenant_id=1 "
          "AND contract_code='MC-J1'")
LEASE = sql1("SELECT id FROM leases WHERE tenant_id=1 "
             "AND lease_code='L-J1'")

# Gate positive case: every REQUIRED category of the plan is landed.
landed = {
    "BUILDING": sql1("SELECT COUNT(*) FROM buildings WHERE "
                     "building_code='B-J1'"),
    "PARTY": sql1("SELECT COUNT(*) FROM parties WHERE party_code "
                  "IN ('PJ-OWN','PJ-PRI','PJ-PAY','PJ-TEN','PJ-GUA')"),
    "UNIT": sql1("SELECT COUNT(*) FROM units u JOIN buildings b "
                 "ON b.id=u.building_id WHERE b.building_code='B-J1'"),
    "MGMT_CONTRACT": "1" if MC else "0",
    "CONTRACT_UNIT": sql1("SELECT COUNT(*) FROM "
                          "management_contract_units WHERE "
                          f"management_contract_id={MC or 0}"),
    "LEASE": "1" if LEASE else "0",
    "LEASE_PARTY": sql1("SELECT COUNT(*) FROM lease_parties WHERE "
                        f"lease_id={LEASE or 0}"),
}
check("FIXJ-03 gate positive case: all REQUIRED categories of the "
      "onboarding plan (BUILDING / PARTY / UNIT / MGMT_CONTRACT / "
      "CONTRACT_UNIT / LEASE / LEASE_PARTY) are landed",
      landed["BUILDING"] == "1" and landed["PARTY"] == "5"
      and landed["UNIT"] == "1" and landed["MGMT_CONTRACT"] == "1"
      and landed["CONTRACT_UNIT"] == "1" and landed["LEASE"] == "1"
      and landed["LEASE_PARTY"] == "2",
      f"{landed}")

# Parking fixture on the posted building (SQL fixture, as in FIX-I).
BLD = sql1("SELECT id FROM buildings WHERE building_code='B-J1'")
TEN = sql1("SELECT id FROM parties WHERE party_code='PJ-TEN'")
sql1(f"""INSERT INTO parking_lots (tenant_id, lot_code, building_id,
         monthly_rent, status, created_by, updated_by)
         VALUES (1, 'PKJ-{TAG}', {BLD}, 8000, 'ACTIVE', 4, 4)""")
LOT = sql1(f"SELECT id FROM parking_lots WHERE lot_code='PKJ-{TAG}'")
sql1(f"""INSERT INTO parking_contracts (tenant_id, contract_code,
         parking_lot_id, tenant_party_id, start_date, end_date,
         monthly_rent, status, created_by, updated_by)
         VALUES (1, 'PKJ-C-{TAG}', {LOT}, {TEN}, '2026-01-15', NULL,
                 8000, 'ACTIVE', 4, 4)""")
PK = sql1("SELECT id FROM parking_contracts WHERE "
          f"contract_code='PKJ-C-{TAG}'")

# ---------------------------------------------------------------------------
# Snapshot shape (the WS-A subject)
# ---------------------------------------------------------------------------
raw_snap = sql1("SELECT charge_rule_snapshot FROM management_contracts "
                f"WHERE id={MC}")
snap = json.loads(raw_snap) if raw_snap else {}
check("FIXJ-04 migration-posted contract's charge_rule_snapshot is "
      "the per-charge-code rule form: keys are exactly the tenant's "
      "ACTIVE charge codes and every entry matches the charge_types "
      "dictionary (id / beneficiary_type / tax_category / refundable / "
      "recurring / settlement_eligible), BROKERAGE carrying "
      "settlement_deduction_allowed=False",
      snap == EXPECTED,
      f"{snap}")
raw_terms = sql1("SELECT terms_snapshot FROM contract_terms_versions "
                 f"WHERE contract_id={MC} AND terms_version=1")
terms = json.loads(raw_terms) if raw_terms else {}
check("FIXJ-05 the v1 terms version embeds the same corrected "
      "charge_rule_snapshot, and its other embedded elements "
      "(fee_plan_snapshot / source / migration note) are intact",
      terms.get("charge_rule_snapshot") == EXPECTED
      and terms.get("source") == "MIGRATION"
      and isinstance(terms.get("migration"), dict)
      and terms.get("fee_plan_snapshot") is not None,
      f"{terms.get('charge_rule_snapshot')}")

fee_snap_raw = sql1("SELECT fee_plan_snapshot FROM management_contracts "
                    f"WHERE id={MC}")
fee_snap = json.loads(fee_snap_raw) if fee_snap_raw else {}
check("FIXJ-06 fee_plan_snapshot is unchanged (the 14-key fee-plan "
      "summary, identical to the pre-fix composition)",
      set(fee_snap) == {"plan_code", "plan_version", "rate_type",
                        "rate_value", "charge_scope",
                        "settlement_cutoff_day", "remittance_day",
                        "proration_rule", "tax_treatment", "tax_inclusive",
                        "tax_rate", "rounding_rule", "minimum_fee",
                        "vacancy_exempt"}
      and fee_snap.get("plan_code") == f"FP-{TAG}"
      and fee_snap.get("plan_version") == 1
      and fee_snap.get("settlement_cutoff_day") == 25
      and fee_snap.get("remittance_day") == 15
      and fee_snap.get("charge_scope") == ["RENT", "COMMON_FEE"],
      f"{fee_snap}")

# ---------------------------------------------------------------------------
# Generation over the migration-posted contract
# ---------------------------------------------------------------------------
status_e, body_e = manager.call(
    "POST", "/api/rental/maintenance/establish-lease-terms-v1", {})
check("FIXJ-07 the migrated lease's v1 terms are established via "
      "the regular FIX-I maintenance endpoint (the generation "
      "prerequisite in the real restart flow)",
      status_e == 200 and (body_e.get("established") or 0) >= 1,
      f"{status_e} {body_e}")
status_g, body_g = manager.call(
    "POST", "/api/rental/charges/generate", {"service_month": MONTH})
lease_rows = int(sql1(f"SELECT COUNT(*) FROM rent_charges WHERE "
                      f"lease_id={LEASE} AND "
                      f"service_month='{MONTH}-01'") or 0)
park_rows = int(sql1(f"SELECT COUNT(*) FROM rent_charges WHERE "
                     f"parking_contract_id={PK} AND "
                     f"service_month='{MONTH}-01'") or 0)
reasons = body_g.get("skip_reasons") or {}
check("FIXJ-08 generation succeeds for the migration-posted "
      "contract: lease charges (RENT + COMMON_FEE) and the parking "
      "charge are generated (no NO_CHARGE_RULE for this contract)",
      status_g == 200 and lease_rows == 2 and park_rows == 1,
      f"{status_g} {body_g} lease={lease_rows} parking={park_rows}")

# Contrast: the normal creation path (plan_snapshots) produces the
# identical derivation in the same dictionary state.
plan_id = sql1(f"SELECT id FROM fee_plans WHERE plan_code='FP-{TAG}'")
own_id = sql1("SELECT id FROM parties WHERE party_code='PJ-OWN'")
status_n, body_n = manager.call("POST", "/api/rental/management-contracts", {
    "contract_code": f"FJ-N-{TAG}", "owner_party_id": int(own_id or 0),
    "principal_party_id": int(own_id or 0),
    "payee_party_id": int(own_id or 0),
    "start_date": "2026-04-01", "fee_plan_id": int(plan_id or 0),
    "acquisition_channel": "OWN_SALE",
    "accepted_date": "2026-03-15", "settlement_cutoff_day": 31,
    "remittance_day": 15, "deposit_custodian": "COMPANY"})
norm_raw = sql1("SELECT charge_rule_snapshot FROM management_contracts "
                f"WHERE contract_code='FJ-N-{TAG}'")
norm_snap = json.loads(norm_raw) if norm_raw else {}
check("FIXJ-09 contrast: a normally created contract (plan_snapshots "
      "path) carries the identical charge_rule_snapshot derivation "
      "as the migration-posted contract (shared derivation)",
      norm_snap == EXPECTED and norm_snap == snap,
      f"normal={norm_snap} migrated={snap}")

h.finish()
