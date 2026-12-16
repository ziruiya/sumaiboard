"""G1-06 B4 live suite: opening-balance import (spec section 7).

Coverage, per the B4 build brief section 8 check list:
- F1 OPENING_BALANCE: posting (entry + balance + per-account cutoff),
  zero-balance confirmation (no fictional cash), evidence missing
  HELD, duplicate root (idempotent re-post / changed payload
  E-DUP-ROOT);
- INV-A (IM-E04): the g103 bank-import route against an account the
  F1 posting bound -- pre-cutoff arrivals are historical evidence
  only (isolate refused, no cash fact), post-cutoff arrivals book
  normally, and an account with no opening posting behaves exactly
  as before;
- F2-F11 landings (7.3 matrix), the 7.4 segment / allocation layer
  (IM-E07: one segment per basis, no double occupation, partial
  occupation leaves the residual on the same segment,
  sum(segments) == root amount), IM-E05 (no topping-up: a 160,000
  obligation against a 120,000 root is HELD, never supplemented);
- section 7.6: declaration missing refuses posting, UNKNOWN
  contracts' items are HELD, posting-time revalidation sends back
  disqualified accounts / destinations;
- INV-D atomicity: a posting-time failure lands nothing at all;
- track mixing is refused at parse time.
"""
import base64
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
G103 = "/api/rental/g103"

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
exec_c = h.demo(4)           # user 4, executive (demo login; FIX-D stack runs non-public demo mode)
finance = h.demo(3)          # user 3, finance

TAG = uuid.uuid4().hex[:8]
SYSTEM = f"B4-{TAG}"
TEMPLATE_CODE = f"STD-{TAG}"
BASELINE = "2026-04-01"
CUTOFF = "2026-11-30"
FIRST_OPEN = "2026-12-01"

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


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def detail_of(body):
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("error") or "")
    return str(body)


# -- shared fixtures ------------------------------------------------------
def mk_plan(code, cutoff, first_open):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "B4 Fixture KK",
        "cutoff_date": cutoff, "first_open_month": first_open,
        "required_scopes": {
            "BUILDING": {"status": "REQUIRED",
                         "identity_keys": ["BLD-1"]},
            "OPENING_ACCOUNTS": {"status": "NOT_APPLICABLE",
                                 "reason": "no opening balances"}}})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


MASTER_PLAN = mk_plan(f"PLM-{TAG}", "2026-03-31", "2026-04-01")
OPENING_PLAN = mk_plan(f"PLO-{TAG}", CUTOFF, FIRST_OPEN)

NS = f"NS-{TAG}"
exec_c.call("POST", f"{G106}/source-namespaces", {
    "source_system": SYSTEM, "name": NS,
    "description": "b4 fixture namespace"})

JOB_CODES = {}


def mk_job(track, plan_id, **extra):
    code = f"B4-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id, "track": track,
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "b4 fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
    }
    if track == "OPENING":
        payload["cutoff_date"] = CUTOFF
        payload["first_open_month"] = FIRST_OPEN
    payload.update(extra)
    status, body = manager.call("POST", f"{G106}/jobs", payload)
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def transition(job_id, to_status, client=None, **extra):
    payload = {"to_status": to_status}
    payload.update(extra)
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/transition", payload)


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


def declare(job_id, contracts):
    return manager.call(
        "POST", f"{G106}/jobs/{job_id}/completeness-declaration",
        {"declarations": [
            {"contract_key": key, "status": status}
            for key, status in contracts]})


def register_template(code=TEMPLATE_CODE, version="1"):
    return manager.call("POST", f"{G106}/templates", {
        "template_code": code, "template_version": version,
        "sheet_kinds": SHEET_KINDS, "dictionary": DICTIONARY,
        "description": "b4 fixture template"})


def upload(client, job_id, filename, content, manifest=None):
    boundary = "----b4" + uuid.uuid4().hex
    chunks = []
    if manifest is not None:
        chunks.append(
            f"--{boundary}\r\n".encode()
            + b'Content-Disposition: form-data; name="manifest"\r\n\r\n'
            + json.dumps(manifest).encode() + b"\r\n")
    chunks.append(
        f"--{boundary}\r\n".encode()
        + f'Content-Disposition: form-data; name="file"; '
          f'filename="{filename}"\r\n'.encode()
        + b"Content-Type: application/octet-stream\r\n\r\n"
        + content + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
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
        except Exception as exc:  # noqa: BLE001 - red-run counting
            return 0, _B({"error": str(exc)})
    return 429, _B({"error": "rate limited"})


def make_xlsx(sheets, meta=(TEMPLATE_CODE, "1")):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "__meta"
    if meta is not None:
        ws.append(["template_code", meta[0]])
        ws.append(["template_version", meta[1]])
    for kind, rows in sheets.items():
        sheet = wb.create_sheet(kind)
        for row in rows:
            sheet.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def run_job(sheets, track="MASTER", plan_id=None):
    job_id = mk_job(track, plan_id or MASTER_PLAN)
    status, body = upload(manager, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id, status, body


def opening_job(sheets, declarations=(("MC-1", "ITEMS_DECLARED"),),
                walk=True, do_execute=True):
    job_id = mk_job("OPENING", OPENING_PLAN)
    upload(manager, job_id, "import.xlsx", make_xlsx(sheets))
    if declarations:
        declare(job_id, declarations)
    if walk:
        walk_to_approved(job_id)
    result = execute(job_id) if do_execute else None
    return job_id, result


def row_of(job_id, sheet_kind, key):
    return sql1(
        "SELECT CONCAT(row_status, ':', candidate_flag) "
        "FROM import_staging_rows WHERE job_id={} "
        "AND sheet_kind='{}' AND source_record_key='{}'".format(
            job_id, sheet_kind, esc(key)))


def errors_of(job_id, key=None):
    where = f" AND staging_row_id IN (SELECT id FROM import_staging_rows WHERE job_id={job_id} AND source_record_key='{esc(key)}')" if key else ""
    return sql1(
        "SELECT GROUP_CONCAT(error_code) FROM import_errors "
        f"WHERE job_id={job_id}{where}")


def party_id(code):
    return sql1("SELECT id FROM parties WHERE tenant_id=1 "
                f"AND party_code='{esc(code)}'")


def contract_id(code):
    return sql1("SELECT id FROM management_contracts WHERE tenant_id=1 "
                f"AND contract_code='{esc(code)}'")


def batch_of(job_id):
    return sql1("SELECT id FROM migration_batches WHERE tenant_id=1 "
                f"AND batch_code='OPN-{JOB_CODES.get(job_id, '')}'")


def root_by_key(fragment):
    return sql1(
        "SELECT CONCAT(result, '|', COALESCE(posted_amount, 'NULL'), '|', "
        "COALESCE(target_entity_type, ''), '|', source_amount) "
        "FROM migration_batch_items WHERE tenant_id=1 "
        f"AND source_identity_key LIKE '%{esc(fragment)}%'")


# -- sheet row builders ----------------------------------------------------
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

F1_H = ["口座キー", "証明額", "未識別額", "証拠ファイルID", "備考"]
F2_H = ["入金キー", "入金日", "支払人名義", "金額", "保管口座キー",
        "銀行明細参照", "帰属契约キー", "証拠ファイルID", "備考"]
F3_H = ["請求キー", "賃貸契約キー", "所属月", "費目コード", "未収額",
        "支払期限", "賃料スナップショット額", "入金済注記",
        "証拠ファイルID", "備考"]
F4_H = ["敷金キー", "賃貸契約キー", "保管主体", "保管口座キー", "約定額",
        "受入累計", "返還累計", "振替累計", "証拠ファイルID", "備考"]
F5_H = ["立替キー", "業者キー", "費用発生月", "費用内容", "歴史的支払額",
        "期初債権額", "証拠参照", "費用請求キー", "契约キー", "備考"]
F6_H = ["結転キー", "契约キー", "対象月", "費目コード", "結転額",
        "精算参照", "証拠ファイルID", "備考"]
F7_H = ["修繕キー", "業者キー", "費用確定日", "金額", "費用キー", "内容",
        "契约キー", "備考"]
F8_H = ["修繕キー", "業者キー", "費用キー", "精算キー", "控除確定額",
        "既払額", "手続中額", "未払残額", "対象口座キー", "帰属根拠キー",
        "内容", "契约キー", "備考"]
F9_H = ["精算キー", "義務連番", "帰属根拠キー", "精算月", "未清償残額",
        "送金先当事者キー", "対象口座キー", "目的地バージョン",
        "契约キー", "証拠ファイルID", "備考"]
F10_H = ["精算キー", "義務連番", "帰属根拠キー", "未清償残額",
         "保管口座キー", "実行主体", "試行日", "銀行証拠参照",
         "出金証拠状態", "送金先当事者キー", "目的地バージョン",
         "契约キー", "試行金額", "備考"]
F11_H = ["事項キー", "事項種別", "内容", "処置期限", "処置状態",
         "責任者キー", "金額", "関聯参照", "備考"]


def f1(acct, proven, unidentified=None, evidence=1):
    values = {"口座キー": acct, "証明額": proven}
    if unidentified is not None:
        values["未識別額"] = unidentified
    if evidence is not None:
        values["証拠ファイルID"] = evidence
    return row(F1_H, **values)


def m5_row(key, code, **over):
    base = {
        "契約キー": key, "契約コード": code, "所有者キー": "PA-OWN",
        "精算主体キー": "PA-PRI", "送金先当事者キー": "PA-PAY",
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


def m5u_row(key, contract_key, unit_key, **over):
    base = {"被覆キー": key, "契約キー": contract_key, "部屋キー": unit_key,
            "効力開始日": "2026-04-01", "効力終了日": "2027-03-31"}
    base.update(over)
    return row(M5U_H, **base)


def m6_row(key, code, **over):
    base = {
        "賃貸契約キー": key, "契約コード": code, "部屋キー": "U-101",
        "借主キー": "PA-TEN", "保証人キー": "PA-GUA",
        "契約種別": "STANDARD", "署名日": "2026-03-20",
        "開始日": "2026-04-01", "予定終了日": "2028-03-31",
        "入居日": "2026-04-01", "賃料": 80000, "共益費": 5000,
        "敷金": 160000, "礼金": 80000, "支払日": 27,
        "日割規則": "ACTUAL_DAYS_FLOOR", "外部署名状態": "SIGNED_EXTERNAL",
        "状態": "OCCUPIED", "迁移基準日": BASELINE,
        "証拠参照": f"LEDGER-{code}",
    }
    base.update(over)
    return row(M6_H, **base)


def m6p_row(key, lease_key, party_key, role, **over):
    base = {"契約当事者キー": key, "賃貸契約キー": lease_key,
            "当事者キー": party_key, "役割": role, "主担当": 1,
            "効力開始日": "2026-04-01"}
    base.update(over)
    return row(M6P_H, **base)


# The demo seed closes 2026-11 and prepares 2026-12; the B4 books
# are the November opening books, so the seed close rows are removed
# for this suite (the g103 import suite applies the same cleanup).
sql1("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")

# ==========================================================================
register_template()

base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "B4 Building",
        "住所": "Nagoya 1-1", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-TEN2",
                  "PA-GUA", "PA-VEN", "PA-OWN2")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-1", "部屋番号": u,
                     "所有者キー": o, "募集賃料": 80000})
        for u, o in (("U-101", "PA-OWN"), ("U-102", "PA-OWN2"))],
})
walk_to_approved(base_job)
st, body = execute(base_job)
check("base: master data job posts", st == 200
      and job_status(base_job) == "POSTED", f"{st} {detail_of(body)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B4 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER'),
  (1, {party_id('PA-PAY')}, 2, '0001', '001', 'ORDINARY',
   '7654321', 'Payee', 'PENDING_CONFIRMATION', '2026-01-01', 'USER'),
  (1, {party_id('PA-PRI')}, 7, '0002', '002', 'ORDINARY',
   '2222222', 'Principal', 'ACTIVE', '2026-01-01', 'USER')""")
DEST1_ID = sql1(f"SELECT id FROM remittance_destinations "
                f"WHERE tenant_id=1 AND payee_party_id="
                f"{party_id('PA-PAY')} AND destination_version=1")

contract_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1", "MC-1"),
           m5_row("MC-2", "MC-2", **{"所有者キー": "PA-OWN2",
                                     "敷金保管者": "OWNER"})],
    "M5U": [M5U_H, m5u_row("CU-1", "MC-1", "U-101"),
            m5u_row("CU-2", "MC-2", "U-102")],
    "M6": [M6_H, m6_row("L-1", "L-1"),
           m6_row("L-2", "L-2", **{"部屋キー": "U-102",
                                   "借主キー": "PA-TEN2"})],
    "M6P": [M6P_H, m6p_row("LP-1", "L-1", "PA-TEN", "LESSEE"),
            m6p_row("LP-2", "L-2", "PA-TEN2", "LESSEE"),
            m6p_row("LP-G1", "L-1", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0}),
            m6p_row("LP-G2", "L-2", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(contract_job)
st, body = execute(contract_job)
check("base: contract/lease job posts", st == 200
      and job_status(contract_job) == "POSTED",
      f"{st} {detail_of(body)}")
MC1_ID = contract_id("MC-1")

# ==========================================================================
# FIX-D (F-X2-5): charge-type dictionary -- creation path (POST) +
# spec dictionary seeding.  The B4 header above provides the opening
# fixture (master data + covering contract MC-1 + lease L-1 posted).
# ==========================================================================
import subprocess as _sp

RENTAL = "/api/rental"
SPEC_CODES = ["RENT", "COMMON_FEE", "KEY_MONEY", "DEPOSIT", "RENEWAL",
              "RENEWAL_ADMIN", "BROKERAGE", "MANAGEMENT", "REPAIR",
              "USAGE_DAMAGES", "GUARANTEE_FEE"]


def _restart_app():
    _sp.run(["docker", "restart", "sumaiboard-g107fixd-app"],
            check=True, capture_output=True, timeout=120)
    assert h.wait_health(19599, 240), "app did not come back after restart"


def _codes(tenant):
    raw = sql1("SELECT GROUP_CONCAT(charge_code ORDER BY charge_code) "
               f"FROM charge_types WHERE tenant_id={tenant}")
    return sorted(raw.split(",")) if raw else []


def _attrs(tenant, code):
    return sql1(
        "SELECT CONCAT(beneficiary_type, \x27:\x27, tax_category, \x27:\x27, "
        "refundable, \x27:\x27, recurring, \x27:\x27, settlement_eligible, "
        "\x27:\x27, status) FROM charge_types WHERE tenant_id="
        f"{tenant} AND charge_code=\x27{code}\x27")



# --- seed form ------------------------------------------------------------
# SC-04 makes this deployment strictly single-tenant (a second
# tenants row, or any tenant_id != 1 row, fails the startup
# invariant), so the dictionary seed cannot be observed on a foreign
# tenant inside the live stack.  It is therefore verified at the
# level of the seeding function itself, in a scratch database inside
# the app container: a fresh tenants/charge_types pair (structure
# copied from the live tables) receives exactly what
# ensure_g105_b4_charge_types installs -- the same function the
# migration v23 path and the every-boot startup gate call.
PROBE_SCRIPT = """
import json
import os
import pymysql
from pymysql.cursors import DictCursor

root_pw = os.environ["PROBE_ROOT_PW"]
src_db = os.environ.get("DB_NAME", "sb_g104fd")
conn = pymysql.connect(host="127.0.0.1", port=int(os.environ["PROBE_DB_PORT"]),
                       user="root", password=root_pw,
                       cursorclass=DictCursor, autocommit=True)
cur = conn.cursor()
cur.execute("DROP DATABASE IF EXISTS fixd_probe")
cur.execute("CREATE DATABASE fixd_probe")
cur.execute(f"CREATE TABLE fixd_probe.tenants LIKE {src_db}.tenants")
cur.execute(f"CREATE TABLE fixd_probe.charge_types LIKE {src_db}.charge_types")
cur.execute("INSERT INTO fixd_probe.tenants(id, name, created_at) "
            "VALUES(1, %s, UTC_TIMESTAMP(6))", ("probe",))
PRE_SQL
conn.select_db("fixd_probe")


class _Cur:
    def __init__(self, c):
        self._c = c

    def fetchall(self):
        return self._c.fetchall()

    def fetchone(self):
        return self._c.fetchone()


class _DB:
    def execute(self, sql, params=()):
        c = conn.cursor()
        c.execute(sql.replace("?", "%s"), params)
        return _Cur(c)


import backend.rental as rental
rental.ensure_g105_b4_charge_types(_DB())
rental.ensure_g105_b4_charge_types(_DB())
cur.execute("SELECT charge_code, charge_name, beneficiary_type, "
            "tax_category, refundable, recurring, settlement_eligible, "
            "status FROM fixd_probe.charge_types ORDER BY charge_code")
rows = [{k: (int(v) if isinstance(v, bool) else v) for k, v in r.items()}
        for r in cur.fetchall()]
print("PROBE-JSON:" + json.dumps(rows))
cur.execute("DROP DATABASE fixd_probe")
"""

import os as _os


def _seed_probe(pre_sql=""):
    pw = _sp.run(["docker", "exec", "sumaiboard-g107fixd-mysql",
                  "printenv", "MYSQL_ROOT_PASSWORD"],
                 capture_output=True, timeout=60).stdout.decode().strip()
    script = PROBE_SCRIPT.replace("PRE_SQL", pre_sql)
    proc = _sp.run(["docker", "exec", "-i", "-e",
                    "PROBE_ROOT_PW=" + pw, "-e", "PROBE_DB_PORT=15016",
                    "sumaiboard-g107fixd-app", "python3", "-"],
                   input=script.encode(), capture_output=True,
                   timeout=600)
    out = proc.stdout.decode()
    for line in out.splitlines():
        if line.startswith("PROBE-JSON:"):
            return json.loads(line[len("PROBE-JSON:"):])
    raise AssertionError("seed probe failed: " + out[-500:] +
                         proc.stderr.decode()[-500:])


probe_rows = _seed_probe()
probe_by_code = {r["charge_code"]: r for r in probe_rows}
check("FIXD-01 seed: the boot/migration seeding function installs "
      "the full 11-code spec dictionary on a fresh tenant (E09 nine "
      "+ USAGE_DAMAGES + GUARANTEE_FEE), idempotently (run twice)",
      sorted(probe_by_code) == sorted(SPEC_CODES),
      ",".join(sorted(probe_by_code)))


def _pattrs(code):
    r = probe_by_code.get(code, {})
    return "%s:%s:%s:%s:%s:%s" % (
        r.get("beneficiary_type"), r.get("tax_category"),
        r.get("refundable"), r.get("recurring"),
        r.get("settlement_eligible"), r.get("status"))


check("FIXD-02 seed: attributes match the spec defaults "
      "(RENT/COMMON_FEE/DEPOSIT/REPAIR)",
      _pattrs("RENT") == "OWNER:EXEMPT:0:1:1:ACTIVE"
      and _pattrs("COMMON_FEE") == "OWNER:EXEMPT:0:1:1:ACTIVE"
      and _pattrs("DEPOSIT") == "CUSTODY:OUT_OF_SCOPE:1:0:0:ACTIVE"
      and _pattrs("REPAIR") == "COST_BEARER:TAXABLE:0:0:1:ACTIVE",
      _pattrs("RENT") + " " + _pattrs("DEPOSIT"))
_restart_app()  # every-boot gate: dictionary completed on the acting tenant

check("FIXD-03 dictionary: acting tenant carries all 11 spec codes "
      "ACTIVE", all(c in _codes(1) for c in SPEC_CODES)
      and _int(sql1("SELECT COUNT(*) FROM charge_types WHERE "
                    "tenant_id=1 AND status=\x27ACTIVE\x27")) >= 11,
      ",".join(_codes(1)))

# --- creation path (POST /api/rental/charge-types)
NEW_CODE = f"PKFEE-{TAG}".replace("-", "_")[:40]
st, body = manager.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "PARKING_FEE", "charge_name": "駐車場費",
    "beneficiary_type": "OWNER", "tax_category": "EXEMPT",
    "refundable": False, "recurring": True, "settlement_eligible": True})
check("FIXD-04 POST: staff creates a new charge type (201, ACTIVE, "
      "fields echoed)", st == 201 and body.get("charge_code") == "PARKING_FEE"
      and body.get("status") == "ACTIVE"
      and body.get("beneficiary_type") == "OWNER",
      f"{st} {detail_of(body)}")
check("FIXD-05 POST: creation is written to the audit chain "
      "(rental.charge_types.created)",
      _int(sql1("SELECT COUNT(*) FROM audit_events WHERE "
                "action=\x27rental.charge_types.created\x27")) >= 1)
st, body = manager.call("GET", f"{RENTAL}/charge-types?limit=100")
listed = {r.get("charge_code") for r in body} if isinstance(body, list) else set()
check("FIXD-06 POST: created code is visible via GET /charge-types",
      "PARKING_FEE" in listed, ",".join(sorted(listed)))
st, body = manager.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "PARKING_FEE", "charge_name": "駐車場費",
    "beneficiary_type": "OWNER", "tax_category": "EXEMPT",
    "refundable": False, "recurring": True, "settlement_eligible": True})
check("FIXD-07 POST duplicate: same code again is refused 409",
      st == 409, f"{st} {detail_of(body)}")
st, body = manager.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "RENT", "charge_name": "家賃",
    "beneficiary_type": "OWNER", "tax_category": "EXEMPT",
    "refundable": False, "recurring": True, "settlement_eligible": True})
check("FIXD-08 POST duplicate: an existing spec code (RENT) is "
      "refused 409, never overwritten", st == 409,
      f"{st} {detail_of(body)}")
st, body = manager.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "BAD_BEN", "charge_name": "不正受益",
    "beneficiary_type": "TENANT", "tax_category": "EXEMPT",
    "refundable": False, "recurring": False, "settlement_eligible": False})
check("FIXD-09 POST validation: unknown beneficiary_type is 422",
      st == 422, f"{st} {detail_of(body)}")
st, body = manager.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "BAD_TAX", "charge_name": "不正税区分",
    "beneficiary_type": "OWNER", "tax_category": "REDUCED",
    "refundable": False, "recurring": False, "settlement_eligible": False})
check("FIXD-10 POST validation: unknown tax_category is 422",
      st == 422, f"{st} {detail_of(body)}")
st, body = manager.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "lower_case", "charge_name": "小文字",
    "beneficiary_type": "OWNER", "tax_category": "EXEMPT",
    "refundable": False, "recurring": False, "settlement_eligible": False})
check("FIXD-11 POST validation: non-conforming charge_code is 422",
      st == 422, f"{st} {detail_of(body)}")
anon = h.Client()
st, body = anon.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "ANON_CODE", "charge_name": "匿名",
    "beneficiary_type": "OWNER", "tax_category": "EXEMPT",
    "refundable": False, "recurring": False, "settlement_eligible": False})
check("FIXD-12 POST gate: unauthenticated creation is refused "
      "(401/403)", st in (401, 403), f"{st}")
owner_id = _int(sql1("SELECT id FROM users WHERE "
                     "employee_code=\x27OW-A\x27"))
owner_c = h.demo(owner_id) if owner_id > 0 else None
st, body = (owner_c.call("POST", f"{RENTAL}/charge-types", {
    "charge_code": "OWNER_CODE", "charge_name": "オーナー",
    "beneficiary_type": "OWNER", "tax_category": "EXEMPT",
    "refundable": False, "recurring": False, "settlement_eligible": False})
    if owner_c else (0, {}))
check("FIXD-13 POST gate: non-staff (owner) creation is refused 403",
      st == 403, f"{st} {detail_of(body)}")

# --- downstream: fee plan may include the created code, and an F3
# opening receivable in the created code lands (no HELD).
st, body = manager.call("POST", f"{RENTAL}/fee-plans", {
    "plan_code": f"FP-FIXD-{TAG}", "plan_name": "FIXD plan",
    "rate": "0.050000", "calculation_basis": "CASH_COLLECTED",
    "included_charge_types": ["RENT", "COMMON_FEE", "PARKING_FEE"],
    "tax_inclusive": True, "tax_rate": "0.100000",
    "vacancy_exempt": False, "rounding_rule": "FLOOR",
    "minimum_fee": 0, "effective_from": "2026-01-01"})
check("FIXD-14 fee plan: a plan including the POST-created code is "
      "accepted (dictionary feeds fee_plans validation)",
      st == 201, f"{st} {detail_of(body)}")
job_f3, res = opening_job({
    "F3": [F3_H,
           row(F3_H, **{"請求キー": "CHG-FIXD-1", "賃貸契約キー": "L-1",
                        "所属月": "2026-11-01", "費目コード": "RENT",
                        "未収額": 85000, "支払期限": "2026-12-10",
                        "賃料スナップショット額": 80000}),
           row(F3_H, **{"請求キー": "CHG-FIXD-2", "賃貸契約キー": "L-1",
                        "所属月": "2026-11-01",
                        "費目コード": "PARKING_FEE", "未収額": 8000,
                        "支払期限": "2026-12-10",
                        "賃料スナップショット額": 80000})],
})
check("FIXD-15 F3: opening receivables in RENT and in the POST-created "
      "code both land UNPAID (no HELD)",
      job_status(job_f3) == "POSTED"
      and sql1("SELECT CONCAT(status, \x27:\x27, amount) FROM "
               "rent_charges WHERE tenant_id=1 AND "
               "source_reference=\x27CHG-FIXD-1\x27") == "UNPAID:85000"
      and sql1("SELECT CONCAT(status, \x27:\x27, amount) FROM "
               "rent_charges WHERE tenant_id=1 AND "
               "source_reference=\x27CHG-FIXD-2\x27") == "UNPAID:8000",
      f"{job_status(job_f3)} "
      "errors=" + errors_of(job_f3))


# --- seed non-rewrite: a pre-existing row is never overwritten.
pre = 'cur.execute("INSERT INTO fixd_probe.charge_types (tenant_id, charge_code, charge_name, beneficiary_type, tax_category, refundable, recurring, settlement_eligible, status, created_at, updated_at) VALUES(1, \\"RENT\\", \\"CUSTOM-RENT\\", \\"COMPANY\\", \\"TAXABLE\\", 1, 0, 0, \\"ACTIVE\\", UTC_TIMESTAMP(6), UTC_TIMESTAMP(6))")'

probe2_rows = _seed_probe(pre)
probe2_by_code = {r["charge_code"]: r for r in probe2_rows}
check("FIXD-16 seed: pre-existing rows are never rewritten by the "
      "seed (custom RENT row survives verbatim, dictionary completed "
      "around it)",
      len(probe2_rows) == 11
      and probe2_by_code.get("RENT", {}).get("charge_name")
      == "CUSTOM-RENT"
      and probe2_by_code.get("RENT", {}).get("beneficiary_type")
      == "COMPANY",
      "n=%d rent=%s" % (len(probe2_rows), probe2_by_code.get("RENT")))


h.finish()
