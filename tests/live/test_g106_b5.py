"""G1-06 B5 live suite: validation engine, disposition, dry-run,
approval package, correction / revocation / reversal, reconciliation
and the first-month gate (spec sections 8-10).

Assembled by the coordinator: this shared header plus the four module
fragments b5part_a/b/c/d (module A first; its first substantive
section is the T-9 disposition-release section).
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
exec_c = h.guest()           # user 4, executive
finance = h.demo(3)          # user 3, finance

TAG = uuid.uuid4().hex[:8]
SYSTEM = f"B5-{TAG}"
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
        "plan_code": code, "customer_name": "B5 Fixture KK",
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
    "description": "b5 fixture namespace"})

JOB_CODES = {}


def mk_job(track, plan_id, **extra):
    code = f"B5-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id, "track": track,
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "b5 fixture import",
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
        "description": "b5 fixture template"})


def upload(client, job_id, filename, content, manifest=None):
    boundary = "----b5" + uuid.uuid4().hex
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


# =====================================================================
# B5 fragment A (module A: spec section 8 validation engine).
# Correspondence with the prefreeze section 3 closure conditions:
#   C-B5-9  (T-9 disposition release path)  -> section A1 (FIRST)
#   C-B5-12 (red/green + review ordering)   -> suite method (all)
#   F-B2-2 / C-B5-2 catalogue completion    -> section A2
#   section 8.3 report surface              -> section A3
#   section 8.4 propagation re-evaluation   -> sections A1.6 / A1.7
#   section 8.5 subset vs completeness      -> section A4
# All top-level names carry the a_ prefix (fragment convention).
# =====================================================================

# =====================================================================
# A1. T-9 disposition release path (spec 8.1) -- FIRST substantive
# section of the B5 suite.
#
# Registration wording quoted verbatim from the B2 second-review
# verdict section 5 (the T-9 carry-over, a B5 closure condition):
#
#   B5 は裁定（disposition）endpoint の落位時に、「disposition
#   完了後に HELD 行（W-STATUS-REF を含む要承認警告行）が落位できる
#   こと」の恒常 check を追加し、B5 审查でその証拠を冒头提示すること。
#
# Checks: a HELD row (W-STATUS-REF) is released by a disposition,
# revalidated in the same transaction, and posted only through a
# fresh approval package + re-approval + the ordinary
# execute_posting path; without a completed disposition the row
# cannot post; a disposition that does not target the held code
# does not release the row; REJECT is terminal.
# =====================================================================
import re as a_re

register_template()


def a_row_id(job_id, key):
    return _int(sql1(
        "SELECT id FROM import_staging_rows "
        f"WHERE job_id={job_id} AND source_record_key='{esc(key)}'"))


def a_mk_job_as(client, track="MASTER", plan_id=None):
    code = f"B5-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id or MASTER_PLAN,
        "track": track, "source_system": SYSTEM,
        "source_namespace": NS,
        "source_description": "b5 module A fixture",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
    }
    if track == "OPENING":
        payload["cutoff_date"] = CUTOFF
        payload["first_open_month"] = FIRST_OPEN
    status, body = client.call("POST", f"{G106}/jobs", payload)
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def a_run_job_as(client, sheets):
    job_id = a_mk_job_as(client)
    status, body = upload(client, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id, status, body


def a_disp(job_id, row_id, payload, client=None):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/rows/{row_id}/disposition",
        payload)


def a_disp_approve(job_id, row_id, client=None):
    return (client or exec_c).call(
        "POST",
        f"{G106}/jobs/{job_id}/rows/{row_id}/disposition/approve", {})


def a_m2_state(key, bkey, number, pkey):
    base = row(M2_H, **{"部屋キー": key, "物件キー": bkey,
                        "部屋番号": number, "所有者キー": pkey,
                        "募集賃料": 80000})
    return base + ["管理中", "入居中"]


A_M2_STATE_H = M2_H + ["管理状態", "占有状態"]

# -- A1.0 base fixture: one posted building / parties / unit --------
a_base_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A0", "物件コード": "B-A0",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-A101", "物件キー": "B-A0", "部屋番号": "101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
})
walk_to_approved(a_base_job)
a_st, a_body = execute(a_base_job)
check("T-9 setup: base master job posts",
      a_st == 200 and job_status(a_base_job) == "POSTED",
      f"{a_st} {detail_of(a_body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B5 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

# -- A1.1 W-STATUS-REF row is HELD; disposition releases it ---------
a_sr_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A1", "物件コード": "B-A1",
        "物件名": "A1 Building", "住所": "Nagoya 2-2",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A1", "当事者コード": "PA-A1", "区分": "個人",
        "氏名／法人名": "A1 Taro"})],
    "M2": [A_M2_STATE_H, a_m2_state("U-A1", "B-A1", "301", "PA-A1")],
})
a_sr_row = a_row_id(a_sr_job, "U-A1")
check("T-9: W-STATUS-REF row is HELD and non-candidate before "
      "disposition",
      row_of(a_sr_job, "M2", "U-A1") == "HELD:0"
      and "W-STATUS-REF" in errors_of(a_sr_job, "U-A1"),
      row_of(a_sr_job, "M2", "U-A1"))
check("T-9: sibling rows of the HELD job stay candidates",
      row_of(a_sr_job, "M1", "B-A1").endswith(":1")
      and row_of(a_sr_job, "M3", "PA-A1").endswith(":1"),
      f"{row_of(a_sr_job, 'M1', 'B-A1')} "
      f"{row_of(a_sr_job, 'M3', 'PA-A1')}")
a_st, a_body = a_disp(a_sr_job, a_sr_row, {
    "disposition": "ACCEPT", "target_error_codes": ["W-DUP-HEURISTIC"]})
check("T-9: disposition not targeting the held code is refused "
      "(E-DISPOSITION-INPUT) and the row stays HELD",
      a_st == 422 and "E-DISPOSITION-INPUT" in detail_of(a_body)
      and row_of(a_sr_job, "M2", "U-A1") == "HELD:0",
      f"{a_st} {detail_of(a_body)}")
walk_to_approved(a_sr_job)
a_st, a_body = a_disp(a_sr_job, a_sr_row, {
    "disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9: ACCEPT disposition is recorded (by/at/codes) and the "
      "row is a candidate again after same-transaction revalidation",
      a_st == 200
      and row_of(a_sr_job, "M2", "U-A1").endswith(":1")
      and sql1("SELECT CONCAT(disposition, ':', disposition_by) "
               f"FROM import_staging_rows WHERE id={a_sr_row}")
      == "ACCEPT:2"
      and "W-STATUS-REF" in sql1(
          "SELECT disposition_target_codes FROM import_staging_rows "
          f"WHERE id={a_sr_row}"),
      f"{a_st} {detail_of(a_body)} "
      f"{row_of(a_sr_job, 'M2', 'U-A1')}")
check("T-9: the disposition expires the approval earned before it "
      "(no shortcut from disposition to posting)",
      job_status(a_sr_job) == "APPROVAL_EXPIRED",
      job_status(a_sr_job))
a_st, a_body = execute(a_sr_job)
check("T-9: execute_posting on the expired job is refused",
      a_st == 409 and job_status(a_sr_job) == "APPROVAL_EXPIRED",
      f"{a_st} {detail_of(a_body)}")
for a_state in ("DRY_RUN_DONE", "APPROVAL_PENDING", "APPROVED"):
    transition(a_sr_job, a_state)
a_st, a_body = execute(a_sr_job)
check("T-9: after a fresh approval package + re-approval the "
      "released row posts through the ordinary execute_posting path "
      "(unit + registry root created)",
      a_st == 200 and job_status(a_sr_job) == "POSTED"
      and sql1("SELECT COUNT(*) FROM units u JOIN buildings b "
               "ON b.id=u.building_id WHERE b.building_code='B-A1' "
               "AND u.unit_number='301'") == "1"
      and sql1("SELECT COUNT(*) FROM master_source_registry "
               f"WHERE job_id={a_sr_job} AND source_identity_key="
               f"'{SYSTEM}:{NS}:UNIT:U-A1'") == "1",
      f"{a_st} {detail_of(a_body)}")

# -- A1.2 INV-K: the registrant cannot dispose their own job --------
a_own_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A2X", "物件コード": "B-A2X",
        "物件名": "A2X Building", "住所": "Nagoya 3-3",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A2X", "当事者コード": "PA-A2X",
        "区分": "個人", "氏名／法人名": "A2X Taro"})],
    "M2": [A_M2_STATE_H,
           a_m2_state("U-A2X", "B-A2X", "301", "PA-A2X")],
})
a_st, a_body = a_disp(a_own_job, a_row_id(a_own_job, "U-A2X"), {
    "disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9/INV-K: disposition by the job registrant is refused "
      "(E-DISPOSITION-AUTHORITY)",
      a_st == 409 and "E-DISPOSITION-AUTHORITY" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")

# -- A1.3 REJECT is terminal -----------------------------------------
a_rj_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A3", "物件コード": "B-A3",
        "物件名": "A3 Building", "住所": "Nagoya 4-4",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A3", "当事者コード": "PA-A3", "区分": "個人",
        "氏名／法人名": "A3 Taro"})],
    "M2": [A_M2_STATE_H, a_m2_state("U-A3", "B-A3", "301", "PA-A3")],
})
a_rj_row = a_row_id(a_rj_job, "U-A3")
a_st, a_body = a_disp(a_rj_job, a_rj_row, {
    "disposition": "REJECT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9: REJECT without a note is refused (E-DISPOSITION-INPUT)",
      a_st == 422 and "E-DISPOSITION-INPUT" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")
a_st, a_body = a_disp(a_rj_job, a_rj_row, {
    "disposition": "REJECT", "target_error_codes": ["W-STATUS-REF"],
    "note": "source state column is wrong; re-import"})
check("T-9: REJECT fixes the row as REJECTED / non-candidate and "
      "revalidation does not release it",
      a_st == 200 and row_of(a_rj_job, "M2", "U-A3") == "REJECTED:0",
      f"{a_st} {row_of(a_rj_job, 'M2', 'U-A3')}")
a_st, a_body = a_disp(a_rj_job, a_rj_row, {
    "disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9: a REJECTED row accepts no further disposition",
      a_st == 409 and "E-DISPOSITION-STATE" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")

# -- A1.4 W-DUP-HEURISTIC release ------------------------------------
a_h_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A4", "物件コード": "B-A4",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
})
a_h_row = a_row_id(a_h_job, "B-A4")
check("T-9: heuristic duplicate row is HELD with W-DUP-HEURISTIC",
      row_of(a_h_job, "M1", "B-A4") == "HELD:0"
      and "W-DUP-HEURISTIC" in errors_of(a_h_job, "B-A4"),
      row_of(a_h_job, "M1", "B-A4"))
a_st, a_body = a_disp(a_h_job, a_h_row, {
    "disposition": "ACCEPT",
    "target_error_codes": ["W-DUP-HEURISTIC"]})
check("T-9: ACCEPT releases the W-DUP-HEURISTIC row",
      a_st == 200 and row_of(a_h_job, "M1", "B-A4").endswith(":1"),
      f"{a_st} {row_of(a_h_job, 'M1', 'B-A4')}")
walk_to_approved(a_h_job)
a_st, a_body = execute(a_h_job)
check("T-9: the released heuristic row posts (second building "
      "with the same name/address now exists)",
      a_st == 200 and sql1(
          "SELECT COUNT(*) FROM buildings WHERE tenant_id=1 "
          "AND building_code='B-A4'") == "1",
      f"{a_st} {detail_of(a_body)}")

# -- A1.5 MAP_TO_EXISTING (MASTER E-DUP-BIZKEY only) -----------------
a_base_bld_id = _int(sql1(
    "SELECT id FROM buildings WHERE tenant_id=1 "
    "AND building_code='B-A0'"))
a_map_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A5", "物件コード": "B-A0",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
})
a_map_row = a_row_id(a_map_job, "B-A5")
check("T-9/MAP: business-key duplicate row is REJECTED with "
      "E-DUP-BIZKEY",
      row_of(a_map_job, "M1", "B-A5") == "REJECTED:0"
      and "E-DUP-BIZKEY" in errors_of(a_map_job, "B-A5"),
      row_of(a_map_job, "M1", "B-A5"))
a_st, a_body = a_disp(a_map_job, a_map_row, {
    "disposition": "MAP_TO_EXISTING",
    "target_error_codes": ["E-DUP-BIZKEY"],
    "existing_entity_ref": {"entity_type": "BUILDING",
                            "entity_id": a_base_bld_id}})
check("T-9/MAP: MAP disposition is recorded but the row stays "
      "non-candidate until executive approval",
      a_st == 200 and row_of(a_map_job, "M1", "B-A5") == "REJECTED:0",
      f"{a_st} {row_of(a_map_job, 'M1', 'B-A5')}")
a_st, a_body = a_disp_approve(a_map_job, a_map_row, client=manager)
check("T-9/MAP: approval by a non-executive is refused",
      a_st == 403, f"{a_st} {detail_of(a_body)}")
a_st, a_body = a_disp_approve(a_map_job, a_map_row)
check("T-9/MAP: executive approval (approver != disposer) "
      "releases the row to candidate",
      a_st == 200 and row_of(a_map_job, "M1", "B-A5").endswith(":1"),
      f"{a_st} {detail_of(a_body)} "
      f"{row_of(a_map_job, 'M1', 'B-A5')}")
walk_to_approved(a_map_job)
a_st, a_body = execute(a_map_job)
check("T-9/MAP: the mapped row posts a registry root onto the "
      "existing entity and creates no second building",
      a_st == 200 and job_status(a_map_job) == "POSTED"
      and sql1("SELECT COUNT(*) FROM buildings WHERE tenant_id=1 "
               "AND building_code='B-A0'") == "1"
      and sql1("SELECT target_entity_id FROM master_source_registry "
               f"WHERE job_id={a_map_job}") == str(a_base_bld_id),
      f"{a_st} {detail_of(a_body)}")
a_mapng_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A6", "物件コード": "B-A0",
        "物件名": "A0 Building", "住所": "Nagoya 9-9",
        "建物種別": "マンション"})],
})
a_st, a_body = a_disp(a_mapng_job, a_row_id(a_mapng_job, "B-A6"), {
    "disposition": "MAP_TO_EXISTING",
    "target_error_codes": ["E-DUP-BIZKEY"],
    "existing_entity_ref": {"entity_type": "BUILDING",
                            "entity_id": a_base_bld_id}})
check("T-9/MAP: a payload-differing duplicate is refused at the "
      "endpoint and routed to the correction path "
      "(E-DISPOSITION-SCOPE)",
      a_st == 409 and "E-DISPOSITION-SCOPE" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")

# -- A1.6 section 8.4 propagation: E-REF follows the root cause -----
a_ref_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A7", "物件コード": "B-A7",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A7", "当事者コード": "PA-A7", "区分": "個人",
        "氏名／法人名": "A7 Taro"})],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-A7", "物件キー": "B-A7", "部屋番号": "401",
        "所有者キー": "PA-A7", "募集賃料": 80000})],
})
check("8.4: a row referencing a HELD row is HELD with E-REF",
      row_of(a_ref_job, "M2", "U-A7") == "HELD:0"
      and "E-REF" in errors_of(a_ref_job, "U-A7"),
      f"{row_of(a_ref_job, 'M2', 'U-A7')} "
      f"{errors_of(a_ref_job, 'U-A7')}")
a_st, a_body = a_disp(a_ref_job, a_row_id(a_ref_job, "B-A7"), {
    "disposition": "ACCEPT",
    "target_error_codes": ["W-DUP-HEURISTIC"]})
check("8.4: clearing the root cause revalidates the referencing "
      "row back to candidate in the same run",
      a_st == 200
      and row_of(a_ref_job, "M1", "B-A7").endswith(":1")
      and row_of(a_ref_job, "M2", "U-A7").endswith(":1")
      and "E-REF" not in errors_of(a_ref_job, "U-A7"),
      f"{a_st} {row_of(a_ref_job, 'M2', 'U-A7')} "
      f"{errors_of(a_ref_job, 'U-A7')}")

# -- A1.7 aggregate re-evaluation on disposition ---------------------
a_agg_job, _s, _b = a_run_job_as(exec_c, {
    "M5": [M5_H, m5_row("MC-A8", "MC-A8", **{"状態": ""})],
    "M5U": [M5U_H, m5u_row("CU-A8", "MC-A8", "U-A101")],
})
check("8.4/aggregate: a HELD parent holds its coverage child "
      "(W-AGGREGATE-PARENT)",
      row_of(a_agg_job, "M5", "MC-A8") == "HELD:0"
      and row_of(a_agg_job, "M5U", "CU-A8") == "HELD:0"
      and "W-AGGREGATE-PARENT" in errors_of(a_agg_job, "CU-A8"),
      f"{row_of(a_agg_job, 'M5', 'MC-A8')} "
      f"{row_of(a_agg_job, 'M5U', 'CU-A8')}")
a_st, a_body = a_disp(a_agg_job, a_row_id(a_agg_job, "MC-A8"), {
    "disposition": "ACCEPT",
    "target_error_codes": ["W-MIGRATION-STATE-UNKNOWN"]})
check("8.4/aggregate: disposition on the parent re-evaluates the "
      "whole group (parent and child candidates again)",
      a_st == 200
      and row_of(a_agg_job, "M5", "MC-A8").endswith(":1")
      and row_of(a_agg_job, "M5U", "CU-A8").endswith(":1"),
      f"{a_st} {row_of(a_agg_job, 'M5', 'MC-A8')} "
      f"{row_of(a_agg_job, 'M5U', 'CU-A8')}")

# =====================================================================
# A2. Section 8.2 closed catalogue + F-B2-2 (spec 4.2 warnings)
# =====================================================================
a_src = ""
for a_candidate in ("backend/domain_g106.py",
                    "../../backend/domain_g106.py",
                    "../backend/domain_g106.py"):
    try:
        with open(a_candidate, encoding="utf-8") as a_fh:
            a_src = a_fh.read()
        break
    except OSError:
        continue
a_catalog_match = a_re.search(
    r"ERROR_CATALOG = frozenset\(\{(.*?)\}\)", a_src, a_re.S)
a_catalog = set(a_re.findall(r'"([EW]-[A-Z0-9-]+)"',
                           a_catalog_match.group(1))) \
    if a_catalog_match else set()
a_emitted = set(a_re.findall(
    r"(?<![A-Za-z-])[EW]-[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*", a_src))
check("8.2: the closed catalogue exists and every code literal in "
      "domain_g106.py is registered (zero outside the catalogue)",
      bool(a_catalog) and a_emitted <= a_catalog,
      f"catalog={len(a_catalog)} emitted={len(a_emitted)} "
      f"outside={sorted(a_emitted - a_catalog)[:8]}")
a_held_blocks = a_re.findall(
    r"(?:held_codes|HELD_CODES)\s*=\s*\{[^}]*\}", a_src)
check("8.2/F-B2-2: W-KANA-MISSING and W-REPRESENTATIVE-MISSING "
      "are registered and appear in no held set (ordinary WARNINGs)",
      "W-KANA-MISSING" in a_catalog
      and "W-REPRESENTATIVE-MISSING" in a_catalog
      and all("W-KANA-MISSING" not in blk
              and "W-REPRESENTATIVE-MISSING" not in blk
              for blk in a_held_blocks),
      f"held_blocks={len(a_held_blocks)}")


def a_party_job(key, ptype, kana, rep, with_contract):
    sheets = {"M3": [M3_H, row(M3_H, **{
        "当事者キー": key, "当事者コード": key, "区分": ptype,
        "氏名／法人名": f"Party {key}", "フリガナ": kana or "",
        "代表者名": rep or ""})]}
    if with_contract:
        sheets["M5"] = [M5_H, m5_row(
            f"MC-{key}", f"MC-{key}", **{"所有者キー": key})]
    job_id, _s, _b = run_job(sheets)
    return job_id


a_f1 = a_party_job("PA-C1", "法人", "カブシキガイシャ", None, True)
check("F-B2-2 form 1: corporation + contract party + no "
      "representative -> W-REPRESENTATIVE-MISSING as an ordinary "
      "WARNING (candidate stays 1)",
      "W-REPRESENTATIVE-MISSING" in errors_of(a_f1, "PA-C1")
      and row_of(a_f1, "M3", "PA-C1") == "WARNING:1",
      f"{row_of(a_f1, 'M3', 'PA-C1')} {errors_of(a_f1, 'PA-C1')}")
a_f2 = a_party_job("PA-C2", "法人", "カブシキガイシャ", "代表太郎",
                   True)
check("F-B2-2 form 4: corporation + contract party + "
      "representative present -> no warning",
      "W-REPRESENTATIVE-MISSING" not in errors_of(a_f2, "PA-C2"),
      errors_of(a_f2, "PA-C2"))
a_f3 = a_party_job("PA-C3", "個人", "コジン", None, True)
check("F-B2-2 form 2: individual contract party -> no "
      "representative warning",
      "W-REPRESENTATIVE-MISSING" not in errors_of(a_f3, "PA-C3"),
      errors_of(a_f3, "PA-C3"))
a_f4 = a_party_job("PA-C4", "法人", "カブシキガイシャ", None, False)
check("F-B2-2 form 3: corporation that is not a contract party "
      "-> no representative warning",
      "W-REPRESENTATIVE-MISSING" not in errors_of(a_f4, "PA-C4"),
      errors_of(a_f4, "PA-C4"))
a_f5 = a_party_job("PA-C5", "個人", None, None, False)
check("F-B2-2: missing kana -> W-KANA-MISSING as an ordinary "
      "WARNING (candidate stays 1)",
      "W-KANA-MISSING" in errors_of(a_f5, "PA-C5")
      and row_of(a_f5, "M3", "PA-C5") == "WARNING:1",
      f"{row_of(a_f5, 'M3', 'PA-C5')} {errors_of(a_f5, 'PA-C5')}")
walk_to_approved(a_f5)
a_st, a_body = execute(a_f5)
check("F-B2-2: a kana-missing party still posts (missing-field "
      "warnings never block landing)",
      a_st == 200 and party_id("PA-C5") not in ("", "-1"),
      f"{a_st} {detail_of(a_body)}")

# =====================================================================
# A3. Section 8.3 error report surface
# =====================================================================
a_st, a_body = manager.call(
    "GET", f"{G106}/jobs/{a_h_job}/error-report?"
           "error_code=W-DUP-HEURISTIC")
a_items = a_body.get("items") if isinstance(a_body, dict) else None
check("8.3: error report filters by error code and reports the "
      "full total with 500-row paging",
      a_st == 200 and a_body.get("total") == 1
      and a_body.get("page_size") == 500
      and a_items and a_items[0]["source_record_key"] == "B-A4",
      f"{a_st} {a_body}")
a_ref2_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A9", "物件コード": "B-A9",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A9", "当事者コード": "PA-A9", "区分": "個人",
        "氏名／法人名": "A9 Taro"})],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-A9", "物件キー": "B-A9", "部屋番号": "501",
        "所有者キー": "PA-A9", "募集賃料": 80000})],
})
a_st, a_body = manager.call(
    "GET", f"{G106}/jobs/{a_ref2_job}/error-report?source_key=U-A9")
a_items = a_body.get("items") if isinstance(a_body, dict) else None
check("8.3: report items carry the root-cause link (referencing "
      "row -> root-cause row)",
      a_st == 200 and a_items
      and a_items[0]["root_cause_row_id"]
      == a_row_id(a_ref2_job, "B-A9"),
      f"{a_st} {a_body}")
a_st, a_body = manager.call(
    "POST", f"{G106}/jobs/{a_h_job}/error-report", {})
a_v1 = a_body.get("report_version") if isinstance(a_body, dict) \
    else None
a_st2, a_body2 = manager.call(
    "POST", f"{G106}/jobs/{a_h_job}/error-report", {})
check("8.3: report generation appends immutable stored_files "
      "versions (v1 then v2, hash present)",
      a_st == 200 and a_v1 == 1 and a_body.get("report_hash")
      and a_st2 == 200 and a_body2.get("report_version") == 2
      and sql1("SELECT COUNT(*) FROM file_links WHERE "
               "entity_type='IMPORT_JOB' "
               f"AND entity_id={a_h_job} AND link_role='REPORT'")
      == "2",
      f"{a_st}/{a_st2} {a_body} {a_body2}")
a_csv_req = urllib.request.Request(
    h.BASE + f"{G106}/jobs/{a_h_job}/error-report.csv", method="GET")
try:
    with manager.opener.open(a_csv_req, timeout=30) as a_csv_resp:
        a_csv_status = a_csv_resp.status
        a_csv_text = a_csv_resp.read().decode()
except Exception as a_csv_exc:  # noqa: BLE001
    a_csv_status, a_csv_text = 0, str(a_csv_exc)
check("8.3: CSV export is produced for the job report",
      a_csv_status == 200 and "W-DUP-HEURISTIC" in a_csv_text,
      f"{a_csv_status} {a_csv_text[:120]}")
a_st, a_body = manager.call(
    "POST", f"{G106}/jobs/{a_f4}/error-report/revalidate", {})
check("8.3: one-shot revalidation returns the previous-run diff "
      "(added / removed code sets)",
      a_st == 200 and isinstance(a_body.get("added"), list)
      and isinstance(a_body.get("removed"), list)
      and isinstance(a_body.get("validation"), dict),
      f"{a_st} {a_body}")

# =====================================================================
# A4. Section 8.5 subset posting vs plan completeness (separate
# judgements, separately displayed)
# =====================================================================
a_st, a_body = manager.call(
    "GET", f"{G106}/jobs/{a_base_job}/completeness")
a_subset = (a_body.get("subset") or {}) \
    if isinstance(a_body, dict) else {}
a_plan_c = (a_body.get("plan_completeness") or {}) \
    if isinstance(a_body, dict) else {}
check("8.5: subset judgement is reported on the job (posted, no "
      "split aggregate groups)",
      a_st == 200 and a_subset.get("subset_posted") is True
      and a_subset.get("split_groups") == 0
      and a_subset.get("subset_satisfied") is True,
      f"{a_st} {a_subset}")
check("8.5: plan completeness is a separate judgement from the "
      "job subset (plan still incomplete: identity key BLD-1 "
      "missing, while the job subset posted)",
      a_plan_c.get("complete") is False
      and "BLD-1" in a_plan_c.get("categories", {}).get(
          "BUILDING", {}).get("missing_keys", []),
      f"{a_plan_c}")
a_st, a_body = manager.call(
    "GET", f"{G106}/plans/{MASTER_PLAN}/completeness")
check("8.5: the plan endpoint reports completeness and per-job "
      "subsets side by side without conflating them",
      a_st == 200
      and "plan_completeness" in a_body
      and "job_subsets" in a_body,
      f"{a_st} {list(a_body) if isinstance(a_body, dict) else a_body}")
# =====================================================================
# B5 fragment B (module B: spec sections 9.1 dry-run / 9.2 approval
# package / 9.3 formal import dual track).
# Correspondence with the prefreeze section 3 closure conditions:
#   C-B5-2  (approval package complete form) -> sections B2.0-B2.2
#   C-B5-3  (expiry mutation group)          -> section B2.3
#   C-B5-4  (M-059 start-of-posting recheck) -> sections B2.1 / B2.3
#   C-B5-5  (shared-lock discipline, C-1)    -> section B2.1 (audit
#             proof inside the posting transaction) + inventory doc
#   C-B5-8a (VALIDATED / PRECHECK split)     -> section B3.1
#   section 9.1 dry-run / IM-09 form         -> section B1
#   section 9.3 supplementary job path       -> section B3.2
#   section 9.3 idempotency / E-DUP-ROOT     -> section B3.3
# All top-level names carry the b_ prefix (fragment convention).
# =====================================================================
import json as b_json

register_template()


def b_row_id(job_id, key):
    return _int(sql1(
        "SELECT id FROM import_staging_rows "
        f"WHERE job_id={job_id} AND source_record_key='{esc(key)}'"))


def b_get_job(job_id):
    _st, body = manager.call("GET", f"{G106}/jobs/{job_id}")
    return body


def b_snapshot(job_id):
    body = b_get_job(job_id)
    summary = body.get("result_summary") or {}
    return summary.get("approval_snapshot") or {}


def b_dry_run(job_id, client=None):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/dry-run", {})


def b_approve(job_id):
    transition(job_id, "APPROVAL_PENDING")
    return transition(job_id, "APPROVED", client=exec_c)


def b_master_job(sheets, client=None, **extra):
    job_id = mk_job("MASTER", MASTER_PLAN, **extra)
    status, body = upload(client or manager, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id


def b_building(key, name=None):
    return row(M1_H, **{
        "物件キー": key, "物件コード": key,
        "物件名": name or f"Building {key}", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})


def b_party(key):
    return row(M3_H, **{
        "当事者キー": key, "当事者コード": key, "区分": "個人",
        "氏名／法人名": f"Party {key}"})


def b_entity_counts():
    return sql1(
        "SELECT CONCAT((SELECT COUNT(*) FROM buildings), ':', "
        "(SELECT COUNT(*) FROM parties), ':', "
        "(SELECT COUNT(*) FROM units), ':', "
        "(SELECT COUNT(*) FROM master_source_registry))")


# =====================================================================
# B0. Base fixture: one posted building / parties / unit set.
# =====================================================================
b_base_job = b_master_job({
    "M1": [M1_H, b_building("B-B0")],
    "M3": [M3_H] + [b_party(k) for k in
                    ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-B101", "物件キー": "B-B0", "部屋番号": "101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
})
b_st, b_body = b_dry_run(b_base_job)
check("9.1 setup: base job dry-run completes", b_st == 200,
      f"{b_st} {detail_of(b_body)}")
b_approve(b_base_job)
b_st, b_body = execute(b_base_job)
check("9.2 setup: base master job posts through the dry-run path",
      b_st == 200 and job_status(b_base_job) == "POSTED",
      f"{b_st} {detail_of(b_body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B5 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
sql1("""INSERT INTO fund_accounts
  (tenant_id, account_code, account_name, account_type, currency,
   is_simulated, status)
  VALUES (1, 'ACC-B1', 'B1 Account', 'ORDINARY', 'JPY', 0, 'ACTIVE')""")

# =====================================================================
# B1. Section 9.1 dry-run: prediction, versioning, zero business
# writes (IM-09 form), conflict list.
# =====================================================================
b_job1 = b_master_job({
    "M1": [M1_H, b_building("B-B1")],
    "M3": [M3_H, b_party("PA-B1")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-B201", "物件キー": "B-B1", "部屋番号": "201",
        "所有者キー": "PA-B1", "募集賃料": 70000})],
})
b_before = b_entity_counts()
b_st, b_body = b_dry_run(b_job1)
check("9.1: dry-run drives VALIDATION_DONE -> DRY_RUN_DONE and "
      "returns version 1 with a report hash",
      b_st == 200 and b_body.get("version") == 1
      and b_body.get("job_status") == "DRY_RUN_DONE"
      and bool(b_body.get("report_hash")),
      f"{b_st} {detail_of(b_body)}")
check("9.1/IM-09: dry-run writes zero business entities or roots",
      b_entity_counts() == b_before,
      f"{b_before} -> {b_entity_counts()}")
b_summary = b_body.get("summary") or {}
check("9.1: prediction counts the candidate set (3 rows)",
      (b_summary.get("counts") or {}).get("candidates") == 3
      and (b_summary.get("counts") or {}).get("total") == 3,
      b_json.dumps(b_summary.get("counts")))
check("9.1: report body is stored as a stored_files version and "
      "the metadata row matches its hash",
      sql1("SELECT sha256 FROM stored_files WHERE id="
           f"{b_body.get('report_file_id')}") == b_body.get("report_hash")
      and sql1("SELECT CONCAT(version, ':', report_hash) "
               "FROM import_dry_run_reports "
               f"WHERE job_id={b_job1} AND version=1")
      == f"1:{b_body.get('report_hash')}",
      f"{b_body.get('report_file_id')}")
b_st, b_body2 = b_dry_run(b_job1)
check("9.1: dry-run is repeatable and every run is a new version",
      b_st == 200 and b_body2.get("version") == 2
      and sql1("SELECT COUNT(*) FROM import_dry_run_reports "
               f"WHERE job_id={b_job1}") == "2",
      f"{b_st} {detail_of(b_body2)}")
b_fresh = mk_job("MASTER", MASTER_PLAN)
b_st, b_body3 = b_dry_run(b_fresh)
check("9.1: dry-run from a non-validated state is refused "
      "(E-DRYRUN-STATE)",
      b_st == 409 and "E-DRYRUN-STATE" in detail_of(b_body3),
      f"{b_st} {detail_of(b_body3)}")

# OPENING prediction: fund equation proven = attributed +
# unidentified + free.
b_job_op = mk_job("OPENING", OPENING_PLAN)
upload(manager, b_job_op, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1("ACC-B1", 100000, 10000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-B1", "入金日": "2026-11-15",
        "支払人名義": "Payer B1", "金額": 30000,
        "保管口座キー": "ACC-B1", "銀行明細参照": "BANK-B1"})],
}))
b_st, b_body = b_dry_run(b_job_op)
b_eq = (b_body.get("summary") or {}).get("fund_equation") or []
check("9.1: OPENING dry-run recomputes the fund equation "
      "(proven 100000 = attributed 30000 + unidentified 10000 "
      "+ free 60000)",
      b_st == 200 and len(b_eq) == 1
      and b_eq[0].get("proven") == 100000
      and b_eq[0].get("attributed") == 30000
      and b_eq[0].get("unidentified") == 10000
      and b_eq[0].get("unattributed_free") == 60000
      and b_eq[0].get("overflow") is False,
      f"{b_st} {b_json.dumps(b_eq)}")

# Conflict prediction: re-importing a posted key with a different
# payload is predicted as a root conflict in the report.
b_job_conf = b_master_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-B0", "物件コード": "B-B0",
        "物件名": "B0 Renamed Elsewhere", "住所": "Osaka 5-5",
        "建物種別": "マンション"})],
})
b_st, b_body = b_dry_run(b_job_conf)
b_reports = sql1(
    "SELECT summary FROM import_dry_run_reports "
    f"WHERE job_id={b_job_conf} AND version=1")
b_conf_types = []
try:
    b_conf_types = [c.get("type") for c in
                    (b_json.loads(b_reports) or {}).get(
                        "conflicts") or []]
except Exception:  # noqa: BLE001 - detail carries the raw text
    pass
check("9.1: a same-key different-payload row is predicted in the "
      "conflict list of the dry-run report (E-DUP-ROOT)",
      b_st == 200 and "E-DUP-ROOT" in b_conf_types,
      f"{b_st} {b_reports[:200]}")

# =====================================================================
# B2. Section 9.2 approval package.
# =====================================================================
# B2.0 structural: the stored snapshot carries every component.
b_job_s = b_master_job({
    "M1": [M1_H, b_building("B-B2")],
    "M3": [M3_H, b_party("PA-B2")],
})
b_dry_run(b_job_s)
transition(b_job_s, "APPROVAL_PENDING")
b_snap = b_snapshot(b_job_s)
b_ext = b_snap.get("external") or {}
check("9.2/C-B5-2: approval binding stores the external snapshot "
      "(accounts/destinations/shares/roots + summary hash + capture "
      "time) and the candidate-set hash",
      bool(b_snap.get("captured_at"))
      and bool(b_ext.get("summary_hash"))
      and "accounts" in b_ext and "destinations" in b_ext
      and "shares" in b_ext and "roots" in b_ext
      and bool(b_snap.get("candidate_set_hash"))
      and bool(b_snap.get("dispositions_hash")),
      b_json.dumps(b_snap)[:240])
check("9.2/C-B5-2: the snapshot binds the latest dry-run report",
      (b_snap.get("dry_run") or {}).get("version") == 1
      and bool((b_snap.get("dry_run") or {}).get("report_hash")),
      b_json.dumps(b_snap.get("dry_run")))
b_job_nodry = b_master_job({
    "M1": [M1_H, b_building("B-B2")],
    "M3": [M3_H, b_party("PA-B2")],
})
transition(b_job_nodry, "APPROVAL_PENDING")
check("9.2/C-B5-2: the latest dry-run report is a package "
      "component (identical inputs with and without a dry-run hash "
      "to different packages)",
      b_get_job(b_job_nodry).get("approval_package_hash")
      != b_get_job(b_job_s).get("approval_package_hash")
      and (b_snapshot(b_job_nodry).get("dry_run") is None),
      f"{b_get_job(b_job_nodry).get('approval_package_hash')} vs "
      f"{b_get_job(b_job_s).get('approval_package_hash')}")

# B2.1 happy path + M-059 audit proof inside the posting txn.
transition(b_job_s, "APPROVED", client=exec_c)
b_st, b_body = execute(b_job_s)
check("9.2: approved job posts; the M-059 recheck audit is "
      "committed inside the posting transaction",
      b_st == 200 and job_status(b_job_s) == "POSTED"
      and _int(sql1(
          "SELECT COUNT(*) FROM audit_events "
          "WHERE action='g106.jobs.approval_recheck' "
          f"AND object_id={b_job_s}")) >= 1,
      f"{b_st} {detail_of(b_body)}")

# B2.3 expiry mutation group: one fresh approved job per component.
def b_mutation_job(sheets, **extra):
    job_id = b_master_job(sheets, **extra)
    b_dry_run(job_id)
    b_approve(job_id)
    return job_id


def b_expect_expired(name, job_id, extra_detail=""):
    st, body = execute(job_id)
    check(name,
          st == 409 and "E-APPROVAL-EXPIRED" in detail_of(body)
          and job_status(job_id) == "APPROVAL_EXPIRED",
          f"{st} {detail_of(body)} {extra_detail}")


# (1) staging payload change after approval.
b_m1 = b_mutation_job({"M1": [M1_H, b_building("B-M1")]})
manager.call("POST",
             f"{G106}/jobs/{b_m1}/staging-rows/"
             f"{b_row_id(b_m1, 'B-M1')}/revise",
             {"normalized_payload": {
                 "building_code": "B-M1", "building_name": "Changed",
                 "address": "Nagoya 9-9", "building_type": "APARTMENT"}})
b_expect_expired(
    "9.2/C-B5-3: staging payload change after approval expires "
    "the package", b_m1)

# (2) candidate subset change after approval (SQL: external writer).
b_m2 = b_mutation_job({
    "M1": [M1_H, b_building("B-M2")],
    "M3": [M3_H, b_party("PA-M2")],
})
sql1("UPDATE import_staging_rows SET candidate_flag=0 "
     f"WHERE job_id={b_m2} AND source_record_key='PA-M2'")
b_expect_expired(
    "9.2/C-B5-3: candidate subset change after approval expires "
    "the package", b_m2)

# (3) destination truth change: the referenced destination version
# is confirmed after approval -- identity changed, qualification
# improved, still expired (M-059: qualification is no substitute
# for identity).
b_m3 = b_mutation_job({
    "M1": [M1_H, b_building("B-M3")],
    "M3": [M3_H] + [b_party(k) for k in ("PA-OWN", "PA-PRI", "PA-PAY")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-M301", "物件キー": "B-M3", "部屋番号": "301",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
    "M5": [M5_H, m5_row("MC-M3", "MC-M3")],
    "M5U": [M5U_H, m5u_row("CU-M3", "MC-M3", "U-M301")],
})
check("9.2 setup: the contract job's snapshot references the "
      "destination version it will remit to",
      len(((b_snapshot(b_m3).get("external") or {})
            .get("destinations") or [])) == 1,
      b_json.dumps((b_snapshot(b_m3).get("external") or {})
                   .get("destinations"))[:200])
sql1("DELETE FROM remittance_destinations "
     f"WHERE payee_party_id={party_id('PA-PAY')} "
     "AND destination_version=1")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
b_expect_expired(
    "9.2/C-B5-3+C-B5-4: the referenced destination version is "
    "re-issued after approval (same version label, new row "
    "identity) -- the package expires even though the new row "
    "is fully qualified", b_m3)
check("9.2/C-B5-4: the expired posting submitted no contract",
      contract_id("MC-M3") in ("", "-1")
      or sql1("SELECT COUNT(*) FROM management_contracts "
              "WHERE contract_code='MC-M3'") == "0",
      contract_id("MC-M3"))
sql1("UPDATE remittance_destinations SET status='ACTIVE' "
     f"WHERE payee_party_id={party_id('PA-PAY')} "
     "AND destination_version=1")

# (4) existing shares composition change after approval.
b_m4 = b_mutation_job({
    "M3": [M3_H, b_party("PA-M4")],
    "M4": [["持分キー", "部屋キー", "所有者キー", "持分分子", "持分分母",
            "効力開始日", "効力終了日", "取得事由", "備考"],
           ["SH-M4-1", "U-B101", "PA-OWN", 1, 2, "2026-04-01", "",
            "期初", ""],
           ["SH-M4-2", "U-B101", "PA-M4", 1, 2, "2026-04-01", "",
            "期初", ""]],
})
b_unit_b101 = sql1(
    "SELECT target_entity_id FROM master_source_registry "
    "WHERE source_identity_key LIKE '%:UNIT:U-B101'")
sql1("INSERT INTO ownership_shares (tenant_id, unit_id, party_id, "
     "share_numerator, share_denominator, valid_from, valid_to, "
     "acquisition_reason, created_actor_type) VALUES "
     f"(1, {b_unit_b101}, {party_id('PA-TEN')}, 1, 4, '2027-01-01', "
     "NULL, 'PURCHASE', 'USER')")
b_expect_expired(
    "9.2/C-B5-3: existing shares composition change after "
    "approval expires the package", b_m4)
sql1("DELETE FROM ownership_shares WHERE unit_id="
     f"{b_unit_b101} AND valid_from='2027-01-01'")

# (5) root registry state change after approval. The re-import
# job is built through the staging-row API (identical payload, so
# the row is a candidate) because a file re-upload of identical
# content is deduplicated by the intake guard.
b_root_job = b_master_job({"M1": [M1_H, b_building("B-R1")]})
b_dry_run(b_root_job)
b_approve(b_root_job)
execute(b_root_job)
b_r1_norm = sql1(
    "SELECT normalized_payload FROM import_staging_rows "
    f"WHERE job_id={b_root_job} AND source_record_key='B-R1'")
b_m5 = mk_job("MASTER", MASTER_PLAN)
manager.call("POST", f"{G106}/jobs/{b_m5}/staging-rows", {
    "file_seq": 1, "sheet_kind": "M1", "row_no": 1,
    "source_record_key": "B-R1", "object_category": "BUILDING",
    "raw_payload": b_json.loads(b_r1_norm),
    "normalized_payload": b_json.loads(b_r1_norm),
    "candidate_flag": 1, "row_status": "VALID"})
for b_state in ("PARSING", "VALIDATING", "VALIDATION_DONE"):
    transition(b_m5, b_state)
b_dry_run(b_m5)
b_approve(b_m5)
sql1("UPDATE master_source_registry SET status='REVOKED' "
     "WHERE source_identity_key LIKE '%:BUILDING:B-R1'")
b_expect_expired(
    "9.2/C-B5-3: root registry state change after approval "
    "expires the package", b_m5)
sql1("UPDATE master_source_registry SET status='ACTIVE' "
     "WHERE source_identity_key LIKE '%:BUILDING:B-R1'")

# (6) declared totals change after approval.
b_m6 = b_mutation_job(
    {"M1": [M1_H, b_building("B-M6")]},
    declared_totals={"counts": {"BUILDING": 1}})
sql1("UPDATE onboarding_import_jobs SET "
     "declared_totals='{\"counts\": {\"BUILDING\": 2}}' "
     f"WHERE id={b_m6}")
b_expect_expired(
    "9.2/C-B5-3: declared control totals change after approval "
    "expires the package", b_m6)

# (7) disposition change after approval expires immediately. The
# job is created by the executive so the manager may dispose.
b_m7_code = f"B5-{uuid.uuid4().hex[:8]}"
b_st, b_body = exec_c.call("POST", f"{G106}/jobs", {
    "job_code": b_m7_code, "plan_id": MASTER_PLAN, "track": "MASTER",
    "source_system": SYSTEM, "source_namespace": NS,
    "source_description": "b5 module B fixture",
    "template_code": TEMPLATE_CODE, "template_version": 1,
    "file_set": {"files": []}})
b_m7_job = b_body.get("id", -1)
JOB_CODES[b_m7_job] = b_m7_code
upload(exec_c, b_m7_job, "import.xlsx", make_xlsx({
    "M1": [M1_H, b_building("B-M7")],
    "M3": [M3_H, b_party("PA-M7")],
    "M2": [M2_H + ["管理状態", "占有状態"],
           row(M2_H, **{"部屋キー": "U-M701", "物件キー": "B-M7",
                        "部屋番号": "701", "所有者キー": "PA-M7",
                        "募集賃料": 80000}) + ["管理中", "入居中"]],
}))
walk_to_approved(b_m7_job)
manager.call("POST",
             f"{G106}/jobs/{b_m7_job}/rows/"
             f"{b_row_id(b_m7_job, 'U-M701')}/disposition",
             {"disposition": "ACCEPT",
              "target_error_codes": ["W-STATUS-REF"]})
check("9.2/C-B5-3: a disposition recorded after approval expires "
      "the approval at once (aggregate change)",
      job_status(b_m7_job) == "APPROVAL_EXPIRED",
      job_status(b_m7_job))

# (8) plan version change after approval.
b_m8 = b_mutation_job({"M1": [M1_H, b_building("B-M8")]})
b_orig_scopes = sql1(
    f"SELECT required_scopes FROM onboarding_plans "
    f"WHERE id={MASTER_PLAN}")
sql1("UPDATE onboarding_plans SET required_scopes="
     "'{\"BUILDING\": {\"status\": \"REQUIRED\", "
     "\"identity_keys\": [\"BLD-1\", \"BLD-2\"]}, "
     "\"OPENING_ACCOUNTS\": {\"status\": \"NOT_APPLICABLE\", "
     "\"reason\": \"no opening balances\"}}' "
     f"WHERE id={MASTER_PLAN}")
b_expect_expired(
    "9.2/C-B5-3: plan version change after approval expires "
    "the package", b_m8)
sql1(f"UPDATE onboarding_plans SET required_scopes="
     f"'{esc(b_orig_scopes)}' WHERE id={MASTER_PLAN}")

# Recovery: an expired job re-runs dry-run + approval and posts.
transition(b_m1, "DRY_RUN_DONE")
b_st, b_body = b_dry_run(b_m1)
b_approve(b_m1)
b_st, b_body = execute(b_m1)
check("9.2: after expiry the job recovers only through a new "
      "dry-run and a new approval, then posts",
      b_st == 200 and job_status(b_m1) == "POSTED",
      f"{b_st} {detail_of(b_body)} {job_status(b_m1)}")

# =====================================================================
# B3. Section 9.3 formal import: VALIDATED / PRECHECK, supplementary
# jobs, idempotency and conflicts.
# =====================================================================
# B3.1 role split of validation runs.
b_v_job = b_master_job({"M1": [M1_H, b_building("B-V1")]})
b_v = b_get_job(b_v_job)
check("9.3/C-B5-8a: a manager validation run is recorded as "
      "VALIDATED (validated_by set, kind VALIDATED)",
      str(b_v.get("validated_by")) == "2"
      and ((b_v.get("result_summary") or {}).get("validation")
           or {}).get("kind") == "VALIDATED",
      b_json.dumps(b_v.get("result_summary"))[:200])
b_st, b_body = finance.call(
    "POST", f"{G106}/jobs/{b_v_job}/validate", {})
b_v = b_get_job(b_v_job)
check("9.3/C-B5-8a: an hq_finance validation run is a PRECHECK "
      "only -- it never creates VALIDATED (validated_by unchanged, "
      "prechecked_by recorded)",
      b_st == 200 and b_body.get("validation_kind") == "PRECHECK"
      and str(b_v.get("validated_by")) == "2"
      and str(b_v.get("prechecked_by")) == "3"
      and ((b_v.get("result_summary") or {}).get("validation")
           or {}).get("kind") == "PRECHECK",
      f"{b_st} {detail_of(b_body)} "
      f"{b_json.dumps(b_v.get('result_summary'))[:200]}")
b_st, b_body = manager.call(
    "POST", f"{G106}/jobs/{b_v_job}/validate", {})
check("9.3/C-B5-8a: a later manager run restores the VALIDATED "
      "distinction",
      b_st == 200 and b_body.get("validation_kind") == "VALIDATED",
      f"{b_st} {detail_of(b_body)}")

# B3.2 supplementary job: unposted rows go through a NEW job that
# references the original; the original has no re-POSTING path.
b_sup1 = mk_job("MASTER", MASTER_PLAN)
upload(manager, b_sup1, "import.xlsx", make_xlsx({
    "M1": [M1_H, b_building("B-S1")],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-S1", "当事者コード": "PA-S1", "区分": "個人",
        "氏名／法人名": ""})],
}))
check("9.3 setup: the invalid party row is REJECTED in job 1",
      row_of(b_sup1, "M3", "PA-S1") == "REJECTED:0",
      row_of(b_sup1, "M3", "PA-S1"))
b_dry_run(b_sup1)
b_approve(b_sup1)
execute(b_sup1)
check("9.3 setup: job 1 posts its valid subset",
      job_status(b_sup1) == "POSTED", job_status(b_sup1))
b_st, b_body = execute(b_sup1)
check("9.3: a POSTED job has no in-job re-POSTING path "
      "(execute refused)",
      b_st == 409 and job_status(b_sup1) == "POSTED",
      f"{b_st} {detail_of(b_body)}")
b_st, b_body = transition(b_sup1, "POSTING")
check("9.3: the generic transition cannot re-enter POSTING",
      b_st == 409 and "E-POST-VIA-EXECUTE" in detail_of(b_body),
      f"{b_st} {detail_of(b_body)}")
b_sup2 = b_master_job(
    {"M3": [M3_H, b_party("PA-S1")]}, origin_job_id=b_sup1)
b_dry_run(b_sup2)
b_approve(b_sup2)
b_st, b_body = execute(b_sup2)
check("9.3: the supplementary job references the original job "
      "and posts the corrected row through the full path",
      b_st == 200 and job_status(b_sup2) == "POSTED"
      and str(b_get_job(b_sup2).get("origin_job_id")) == str(b_sup1)
      and party_id("PA-S1") not in ("", "-1"),
      f"{b_st} {detail_of(b_body)}")

# B3.3 idempotency / conflict via the staging-row API (rows that
# reach posting as candidates with an existing root).
b_base_norm = sql1(
    "SELECT normalized_payload FROM import_staging_rows "
    f"WHERE job_id={b_base_job} AND source_record_key='B-B0'")


def b_direct_job(payload):
    job_id = mk_job("MASTER", MASTER_PLAN)
    manager.call("POST", f"{G106}/jobs/{job_id}/staging-rows", {
        "file_seq": 1, "sheet_kind": "M1", "row_no": 1,
        "source_record_key": "B-B0", "object_category": "BUILDING",
        "raw_payload": payload, "normalized_payload": payload,
        "candidate_flag": 1, "row_status": "VALID"})
    for state in ("PARSING", "VALIDATING", "VALIDATION_DONE"):
        transition(job_id, state)
    b_dry_run(job_id)
    b_approve(job_id)
    return job_id


b_idem = b_direct_job(b_json.loads(b_base_norm))
b_st, b_body = execute(b_idem)
check("9.3: same key + same payload returns the existing entity "
      "(idempotent hit, job POSTED)",
      b_st == 200 and job_status(b_idem) == "POSTED"
      and _int(str(b_body.get("idempotent"))) >= 1,
      f"{b_st} {detail_of(b_body)} {b_json.dumps(b_body)[:200]}")
b_diff_payload = b_json.loads(b_base_norm)
b_diff_payload["building_name"] = "B0 Renamed"
b_dup = b_direct_job(b_diff_payload)
b_st, b_body = execute(b_dup)
check("9.3: same key + different payload is E-DUP-ROOT recorded "
      "on the job report (not an unhandled exception)",
      b_st == 409 and "E-DUP-ROOT" in detail_of(b_body)
      and job_status(b_dup) == "POST_FAILED"
      and "E-DUP-ROOT" in errors_of(b_dup, "B-B0"),
      f"{b_st} {detail_of(b_body)} {errors_of(b_dup, 'B-B0')}")
# ==========================================================================
# B5 module C fragment: spec 9.4 correction / 9.5 registration revocation /
# 9.6 batch reversal / REVERSED guard upgrade (C-2).
#
# Correspondence to prefreeze section 3 closure conditions:
#   C-B5-11(a) OPENING CORRECTION atomic reversal facts, before/after
#              amounts, root_item_id, correction_seq readable
#              -> section C-9.4 below
#   C-B5-11(b) batch reversal: one non-reversible item blocks the whole
#              batch (0 reversal facts, batch state unchanged); no
#              partial-reversal path may call itself REVERSED
#              -> section C-9.6 below
#   C-B5-11(c) INV-B: after revocation / reversal the same source key
#              re-import creates no second root (RESTORE / correction
#              chain only); namespace/batch-suffix bypass -> E-DUP-ROOT
#              (IM-E01 B5 re-run) -> sections C-9.5 / C-9.6
#   C-B5-11(d) INV-L: revoked contract/lease status is NOT rewritten to
#              ENDED; revocation lives only in registration_revoked_*
#              -> section C-9.5
#   C-B5-11(e) REVERSED guard binds to procedure completion records
#              (C-2): no record -> transition refused even when the
#              caller still submits reversal_completed=True; MASTER
#              generic REVERSED edge unreachable (C-3)
#              -> section C-GUARD
#   C-9 (prefreeze 6): F10 allocation reassign rides the 9.4 correction
#              path (reversal + new attribution, atomic CORRECTION
#              record; fact version advances via segments/allocations
#              update seq = new allocation row) -> section C-9.4
#   INV-K (section 18): correction / revocation / reversal approver is
#              executive and != registrar -> negative checks in each
#              section.
# ==========================================================================

# -- C fixtures -------------------------------------------------------------
register_template()

c_base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-C1", "物件コード": "B-C1", "物件名": "C Building",
        "住所": "Nagoya 3-3", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-GUA",
                  "PA-CX", "PA-CX2")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-C1", "部屋番号": u,
                     "所有者キー": "PA-OWN", "募集賃料": 80000})
        for u in ("U-C101", "U-C102")],
})
walk_to_approved(c_base_job)
c_st, c_body = execute(c_base_job)
check("C base: master data job posts", c_st == 200
      and job_status(c_base_job) == "POSTED",
      f"{c_st} {detail_of(c_body)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'C plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

c_contract_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-C1", "MC-C1")],
    "M5U": [M5U_H, m5u_row("CU-C1", "MC-C1", "U-C101")],
    "M6": [M6_H, m6_row("L-C1", "L-C1", **{"部屋キー": "U-C101"}),
           m6_row("L-CX", "L-CX", **{"部屋キー": "U-C102"})],
    "M6P": [M6P_H, m6p_row("LP-C1", "L-C1", "PA-TEN", "LESSEE"),
            m6p_row("LP-CG1", "L-C1", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0}),
            m6p_row("LP-CX", "L-CX", "PA-TEN", "LESSEE"),
            m6p_row("LP-CXG", "L-CX", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(c_contract_job)
c_st, c_body = execute(c_contract_job)
check("C base: contract/lease job posts", c_st == 200
      and job_status(c_contract_job) == "POSTED",
      f"{c_st} {detail_of(c_body)}")


def c_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    acct_id = body.get("id", -1) if isinstance(body, dict) else -1
    if not isinstance(acct_id, int) or int(acct_id) <= 0:
        acct_id = _int(sql1(
            "SELECT id FROM fund_accounts WHERE tenant_id=1 "
            f"AND account_code='{esc(code)}'"))
    return int(acct_id)


def c_root_id(fragment):
    return _int(sql1(
        "SELECT id FROM master_source_registry WHERE tenant_id=1 "
        f"AND source_identity_key='{SYSTEM}:{NS}:{esc(fragment)}'"))


def c_proc_count(kind, fragment):
    return sql1(
        "SELECT COUNT(*) FROM procedure_completion_records "
        f"WHERE tenant_id=1 AND procedure_kind='{kind}' "
        f"AND target_ref LIKE '%{esc(fragment)}%'")


# ==========================================================================
# C-GUARD: REVERSED guard upgrade (C-2 / C-3)
# ==========================================================================
c_st, c_body = transition(c_base_job, "REVERSED", reversal_completed=True)
check("C-2: caller flag reversal_completed no longer opens REVERSED "
      "(MASTER job, flag submitted)",
      c_st in (400, 409, 422) and "E-REVERSAL-GUARD" in detail_of(c_body)
      and job_status(c_base_job) == "POSTED",
      f"{c_st} {detail_of(c_body)} {job_status(c_base_job)}")
c_job_m3, _s, _b = run_job({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-C3", "当事者コード": "PA-C3", "区分": "個人",
        "氏名／法人名": "Party PA-C3"})]})
walk_to_approved(c_job_m3)
c_st, c_body = execute(c_job_m3)
c_st, c_body = transition(c_job_m3, "REVERSED")
check("C-3: MASTER generic REVERSED edge is unreachable without a "
      "procedure binding target",
      c_st in (400, 409, 422) and "E-REVERSAL-GUARD" in detail_of(c_body)
      and job_status(c_job_m3) == "POSTED",
      f"{c_st} {detail_of(c_body)} {job_status(c_job_m3)}")

# ==========================================================================
# C-9.5 registration revocation (two layers, INV-L, INV-B, INV-K)
# ==========================================================================
c_root_cx = c_root_id("PARTY:PA-CX")
c_pid_cx = _int(party_id("PA-CX"))
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_cx}/revoke",
    {"reason": "mapping registered in error", "layer": "MAPPING"})
check("9.5 layer-1 (mapping only): root REVOKED, entity untouched, "
      "procedure completion record written in the same procedure",
      c_st == 200
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={c_root_cx}") == "REVOKED"
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={c_pid_cx}") == "NULL"
      and c_proc_count("REGISTRATION_REVOCATION", "PA-CX") == "1",
      f"{c_st} {detail_of(c_body)}")

c_root_bld = c_root_id("BUILDING:B-C1")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_bld}/revoke-entity",
    {"reason": "building registered in error"})
check("9.5 prerequisite: entity referenced by later business (units) "
      "cannot be revoked; routed to correction/domain path",
      c_st in (400, 409, 422)
      and "E-REVOCATION-REFERENCED" in detail_of(c_body)
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               "FROM buildings WHERE tenant_id=1 "
               "AND building_code='B-C1'") == "NULL"
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={c_root_bld}") == "ACTIVE",
      f"{c_st} {detail_of(c_body)}")

c_root_cx2 = c_root_id("PARTY:PA-CX2")
c_pid_cx2 = _int(party_id("PA-CX2"))
c_st, c_body = manager.call(
    "POST", f"{G106}/registry/roots/{c_root_cx2}/revoke-entity",
    {"reason": "duplicate registration"})
check("9.5 INV-K: revocation approval is executive-only (manager "
      "attempt refused, nothing written)",
      c_st in (400, 403, 409, 422)
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={c_pid_cx2}") == "NULL",
      f"{c_st} {detail_of(c_body)}")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_cx2}/revoke-entity",
    {"reason": "duplicate registration of a non-existent party"})
check("9.5 layer-2 (entity): dedicated revoked state set, root REVOKED, "
      "procedure record written",
      c_st == 200
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={c_pid_cx2}") != "NULL"
      and sql1("SELECT registration_revoked_reason FROM parties "
               f"WHERE id={c_pid_cx2}")
      == "duplicate registration of a non-existent party"
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={c_root_cx2}") == "REVOKED"
      and c_proc_count("REGISTRATION_REVOCATION", "PA-CX2") == "1",
      f"{c_st} {detail_of(c_body)}")

c_root_lease = c_root_id("LEASE:L-CX")
c_lease_id = _int(sql1("SELECT id FROM leases WHERE tenant_id=1 "
                       "AND lease_code='L-CX'"))
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_lease}/revoke-entity",
    {"reason": "lease registered in error"})
check("9.5 INV-L: revoked lease keeps its real status (never rewritten "
      "to ENDED); revocation lives only in registration_revoked_*",
      c_st == 200
      and sql1(f"SELECT status FROM leases WHERE id={c_lease_id}")
      != "ENDED"
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM leases WHERE id={c_lease_id}") != "NULL",
      f"{c_st} {detail_of(c_body)} "
      f"{sql1(f'SELECT status FROM leases WHERE id={c_lease_id}')}")

c_job_re, _s, _b = run_job({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-CX2", "当事者コード": "PA-CX2", "区分": "個人",
        "氏名／法人名": "Party PA-CX2 again"})]})
walk_to_approved(c_job_re)
c_st, c_body = execute(c_job_re)
check("9.5 INV-B: re-import of a revoked source key creates no second "
      "root (RESTORE / correction chain only)",
      sql1("SELECT COUNT(*) FROM master_source_registry "
           "WHERE tenant_id=1 AND source_identity_key "
           "LIKE '%PARTY:PA-CX2%'") == "1",
      f"{c_st} {detail_of(c_body)}")

# MASTER correction chain (9.4): append-only, root never multiplies.
c_root_pay = c_root_id("PARTY:PA-PAY")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_pay}/corrections",
    {"kind": "CORRECTION", "after_payload_hash": "a" * 64,
     "job_id": c_base_job})
check("9.4 MASTER: correction chain appends to "
      "master_source_corrections with the next seq; root stays single",
      c_st in (200, 201)
      and sql1("SELECT COALESCE(MAX(correction_seq), 0) "
               "FROM master_source_corrections WHERE tenant_id=1 "
               f"AND root_registry_id={c_root_pay}") == "1",
      f"{c_st} {detail_of(c_body)}")

# ==========================================================================
# C-9.4 OPENING correction (atomic reversal facts) + C-9 reassign
# ==========================================================================
c_acct_a = c_mk_account(f"CA-{TAG}", "1111111")
c_job_a, _r = opening_job({"F1": [F1_H, f1(f"CA-{TAG}", 100000)]}, declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_batch_a = _int(batch_of(c_job_a))
c_root_a = _int(sql1(
    "SELECT id FROM migration_batch_items WHERE tenant_id=1 "
    f"AND batch_id={c_batch_a} AND item_role='ROOT'"))
c_entry_a = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND migration_batch_id={c_batch_a} AND reversal_of_id IS NULL"))
c_bal_a0 = _int(sql1("SELECT balance_amount FROM fund_accounts "
                     f"WHERE id={c_acct_a}"))
check("9.4 fixture: OPENING F1 batch posted with a ledger entry",
      job_status(c_job_a) == "POSTED" and c_batch_a > 0
      and c_entry_a > 0 and c_bal_a0 == 100000,
      f"{job_status(c_job_a)} batch={c_batch_a} entry={c_entry_a} "
      f"bal={c_bal_a0}")

c_st, c_body = manager.call("POST", f"{G106}/opening-corrections", {
    "batch_id": c_batch_a, "root_item_id": c_root_a,
    "corrected_amount": 130000, "reason": "proven amount understated"})
check("9.4 INV-K: correction approval is executive and != registrar "
      "(manager attempt refused, no CORRECTION item written)",
      c_st in (400, 403, 409, 422)
      and sql1("SELECT COUNT(*) FROM migration_batch_items "
               "WHERE tenant_id=1 AND item_role='CORRECTION' "
               f"AND root_item_id={c_root_a}") == "0",
      f"{c_st} {detail_of(c_body)}")

c_st, c_body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": c_batch_a, "root_item_id": c_root_a,
    "corrected_amount": 130000, "reason": "proven amount understated"})
check("9.4: CORRECTION item carries root_item_id + correction_seq=1 "
      "and before/after amounts in its payload",
      c_st in (200, 201)
      and sql1("SELECT correction_seq FROM migration_batch_items "
               "WHERE tenant_id=1 AND item_role='CORRECTION' "
               f"AND root_item_id={c_root_a}") == "1"
      and "100000" in (sql1(
          "SELECT source_payload FROM migration_batch_items "
          "WHERE tenant_id=1 AND item_role='CORRECTION' "
          f"AND root_item_id={c_root_a}") or "")
      and "130000" in (sql1(
          "SELECT source_payload FROM migration_batch_items "
          "WHERE tenant_id=1 AND item_role='CORRECTION' "
          f"AND root_item_id={c_root_a}") or ""),
      f"{c_st} {detail_of(c_body)}")
check("9.4: reversal fact and re-landing are atomic with the "
      "CORRECTION (original entry reversed once, new entry at the "
      "corrected amount, balance follows)",
      sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE tenant_id=1 "
           f"AND reversal_of_id={c_entry_a}") == "1"
      and sql1("SELECT amount FROM fund_ledger_entries WHERE tenant_id=1 "
               f"AND migration_batch_id={c_batch_a} "
               "AND source_type='CORRECTION' AND reversal_of_id IS NULL")
      == "130000"
      and _int(sql1("SELECT balance_amount FROM fund_accounts "
                    f"WHERE id={c_acct_a}")) == 130000,
      sql1("SELECT GROUP_CONCAT(CONCAT(entry_type, ':', amount)) "
           "FROM fund_ledger_entries WHERE tenant_id=1 "
           f"AND migration_batch_id={c_batch_a}"))

# C-9: allocation reassign through the correction path.
c_acct_d = c_mk_account(f"CD-{TAG}", "2222222")
c_job_d, _r = opening_job({
    "F1": [F1_H, f1(f"CD-{TAG}", 100000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-CD1", "入金日": "2026-11-15",
        "支払人名義": "テストタロウ", "金額": 40000,
        "保管口座キー": f"CD-{TAG}", "銀行明細参照": "REF-CD1",
        "帰属契约キー": "MC-C1"})]},
    declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_batch_d = _int(batch_of(c_job_d))
c_alloc_d = _int(sql1(
    "SELECT oa.id FROM opening_allocations oa JOIN "
    "opening_fund_segments s ON s.id=oa.segment_id JOIN "
    "fund_ledger_entries e ON e.id=s.fund_entry_id WHERE oa.tenant_id=1 "
    f"AND e.migration_batch_id={c_batch_d} AND oa.status='ACTIVE' "
    "AND oa.ref_object_type='payment'"))
c_pay_d = _int(sql1(
    "SELECT ref_object_id FROM opening_allocations "
    f"WHERE id={c_alloc_d}"))
c_acct_e = c_mk_account(f"CE-{TAG}", "3333333")
c_job_e, _r = opening_job({
    "F1": [F1_H, f1(f"CE-{TAG}", 50000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-CE1", "入金日": "2026-11-15",
        "支払人名義": "テストジロウ", "金額": 20000,
        "保管口座キー": f"CE-{TAG}", "銀行明細参照": "REF-CE1",
        "帰属契约キー": "MC-C1"})]},
    declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_pay_e = _int(sql1(
    "SELECT id FROM payments WHERE tenant_id=1 "
    f"AND fund_account_id={c_acct_e} AND source_type='OPENING'"))
c_root_d = _int(sql1(
    "SELECT id FROM migration_batch_items WHERE tenant_id=1 "
    f"AND batch_id={c_batch_d} AND item_role='ROOT' "
    "AND object_category='OPENING_BALANCE'"))
# The target payment's own opening allocation is released first
# (simulating its downstream consumption): the structural unique
# active binding (INV-H) rightly forbids two ACTIVE allocations
# pointing at one ref, so a reassign target must be unbound.
sql1("UPDATE opening_allocations SET status='RELEASED' "
     "WHERE tenant_id=1 AND ref_object_type='payment' "
     f"AND ref_object_id={c_pay_e}")
c_alloc_max0 = _int(sql1("SELECT COALESCE(MAX(id),0) "
                         "FROM opening_allocations WHERE tenant_id=1"))
c_st, c_body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": c_batch_d, "root_item_id": c_root_d,
    "corrected_amount": 100000,
    "reason": "F10 attribution reassign after qualification change",
    "reassign": {"allocation_id": c_alloc_d,
                 "new_ref_object_type": "payment",
                 "new_ref_object_id": c_pay_e}})
check("C-9: allocation reassign rides the correction path - old "
      "allocation RELEASED, new ACTIVE allocation at the new "
      "attribution, reassign recorded in the CORRECTION payload, "
      "allocations seq (max id) advanced",
      c_st in (200, 201) and c_alloc_d > 0 and c_pay_e > 0
      and sql1(f"SELECT status FROM opening_allocations "
               f"WHERE id={c_alloc_d}") == "RELEASED"
      and sql1("SELECT COUNT(*) FROM opening_allocations "
               "WHERE tenant_id=1 AND status='ACTIVE' "
               f"AND ref_object_type='payment' AND ref_object_id={c_pay_e}")
      == "1"
      and _int(sql1("SELECT COALESCE(MAX(id),0) FROM opening_allocations "
                    "WHERE tenant_id=1")) > c_alloc_max0
      and "allocation_reassign" in (sql1(
          "SELECT source_payload FROM migration_batch_items "
          "WHERE tenant_id=1 AND item_role='CORRECTION' "
          f"AND root_item_id={c_root_d}") or ""),
      f"{c_st} {detail_of(c_body)} alloc={c_alloc_d} pay_e={c_pay_e}")

# ==========================================================================
# C-9.6 batch reversal (dependency check, atomicity, INV-B, C-2 binding)
# ==========================================================================
# Blocked form: simulate a consumed allocation on batch D.
sql1(f"UPDATE opening_allocations SET status='RELEASED' "
     f"WHERE id={c_alloc_d}")
c_entries_d0 = sql1("SELECT COUNT(*) FROM fund_ledger_entries "
                    "WHERE tenant_id=1 "
                    f"AND migration_batch_id={c_batch_d} "
                    "AND entry_type='REVERSAL'")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/opening-batches/{c_batch_d}/reverse",
    {"reason": "batch posted in error"})
check("9.6 dependency check: a batch with a consumed allocation is "
      "blocked as a whole - no reversal facts, batch state unchanged",
      c_st in (400, 409, 422)
      and "E-REVERSAL-DEPENDENCY" in detail_of(c_body)
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={c_batch_d}") == "POSTED"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries "
               "WHERE tenant_id=1 "
               f"AND migration_batch_id={c_batch_d} "
               "AND entry_type='REVERSAL'") == c_entries_d0,
      f"{c_st} {detail_of(c_body)}")

c_acct_f = c_mk_account(f"CF-{TAG}", "4444444")
c_job_f, _r = opening_job({"F1": [F1_H, f1(f"CF-{TAG}", 50000)]}, declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_batch_f = _int(batch_of(c_job_f))
c_bal_f0 = _int(sql1("SELECT balance_amount FROM fund_accounts "
                     f"WHERE id={c_acct_f}"))
c_st, c_body = transition(c_job_f, "REVERSED", reversal_completed=True)
check("C-2: OPENING job REVERSED via generic transition is refused "
      "while no procedure completion record exists (flag abolished)",
      c_st in (400, 409, 422) and "E-REVERSAL-GUARD" in detail_of(c_body)
      and job_status(c_job_f) == "POSTED",
      f"{c_st} {detail_of(c_body)}")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/opening-batches/{c_batch_f}/reverse",
    {"reason": "batch posted in error"})
check("9.6: clean batch reverses atomically - batch + items REVERSED, "
      "reversal ledger fact written, balance restored, procedure "
      "completion record (BATCH_REVERSAL) written, job REVERSED",
      c_st == 200
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={c_batch_f}") == "REVERSED"
      and sql1("SELECT result FROM migration_batch_items "
               "WHERE tenant_id=1 "
               f"AND batch_id={c_batch_f} AND item_role='ROOT'")
      == "REVERSED"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries "
               "WHERE tenant_id=1 "
               f"AND migration_batch_id={c_batch_f} "
               "AND entry_type='REVERSAL'") == "1"
      and _int(sql1("SELECT balance_amount FROM fund_accounts "
                    f"WHERE id={c_acct_f}")) == c_bal_f0 - 50000
      and c_proc_count("BATCH_REVERSAL", str(c_batch_f)) == "1"
      and job_status(c_job_f) == "REVERSED",
      f"{c_st} {detail_of(c_body)} job={job_status(c_job_f)}")

c_job_f2, _r = opening_job({"F1": [F1_H, f1(f"CF-{TAG}", 50000)]},
                           declarations=(("MC-C1", "ITEMS_DECLARED"),),
                           do_execute=True)
check("9.6 INV-B / IM-E01 re-run: after REVERSED the root key is not "
      "released - re-import of the same source lands on the original "
      "root only (no second root for the account key)",
      sql1("SELECT COUNT(*) FROM migration_batch_items WHERE tenant_id=1 "
           "AND item_role='ROOT' AND source_identity_key "
           f"LIKE '%OPENING_BALANCE:F1:CF-{TAG}%'") == "1",
      f"job2={job_status(c_job_f2)}")
# -*- coding: utf-8 -*-
"""Module D fragment (spec section 10): reconciliation run, three
control snapshots, the RECONCILED confirm protocol, the first-month
gate (9-condition conjunction + business-qualification matrix),
section 10.5 suspension / recovery, section 10.6 UNRESOLVED input.

Correspondence with the B5 prefreeze closing conditions (section 3):
- C-B5-1  (IM-E08 green):            d_ime08_form_a / d_ime08_form_b
- C-B5-6  (gate conjunction x9):     d_gate_open_full / d_gate_c3_substitution
                                     / d_gate_c5_posted_only / d_gate_c6_guard
- C-B5-7  (matrix, all entries):     d_matrix_* (gate-check port per entry;
                                     DENY entries also exercised at the real
                                     g103 settlements/generate entry)
- C-B5-10 (snapshots / protocol /
           fact version):           d_snapshots_* / d_reconcile_* /
                                     d_confirm_* / d_fact_version_*
- C-B5-8(b) (INV-K reconciler):      d_confirm_qualification_*
- section 10.5:                      d_suspend_* / d_recover_*
- section 10.6:                      d_unresolved_*
- C-10 query port (guard count +
  operation_cases NOT_LANDED meta):  d_blocking_port
- C-11 (condition 8 branch):         d_gate_c8_not_applicable

Assumes the shared header (b5_header.py) has already run: clients
manager / exec_c / finance, fixtures mk_plan / mk_job / run_job /
opening helpers, TAG / SYSTEM / SHEET_KINDS etc. All top-level names
carry the d_ prefix.
"""

# -- module D helpers -------------------------------------------------------
d_exec2, d_exec2_id = h.ex02_client()
d_block_max0 = _int(sql1("SELECT COALESCE(MAX(id),0) FROM execution_blocks"))
d_cutover_orig = {}
for d_row_cfg in (sql1(
        "SELECT GROUP_CONCAT(CONCAT(config_key, '=', value_json) "
        "SEPARATOR '||') FROM system_configs WHERE config_key IN "
        "('cutover_state:management_fee','cutover_state:expenses',"
        "'cutover_state:remittance')") or "").split("||"):
    if "=" in d_row_cfg:
        d_k, d_v = d_row_cfg.split("=", 1)
        d_cutover_orig[d_k] = d_v


def d_mk_plan(code, scopes, cutoff, first_open, approve=True):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "B5D KK",
        "cutoff_date": cutoff, "first_open_month": first_open,
        "required_scopes": scopes})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    if approve and plan_id > 0:
        exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


def d_mk_job_as(client, track, plan_id, **extra):
    code = f"B5D-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id, "track": track,
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "b5d fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []}}
    if track == "OPENING":
        payload["cutoff_date"] = CUTOFF
        payload["first_open_month"] = FIRST_OPEN
    payload.update(extra)
    status, body = client.call("POST", f"{G106}/jobs", payload)
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def d_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    return body.get("id", -1) if isinstance(body, dict) else -1


def d_gate(plan_id):
    return exec_c.call("GET", f"{G106}/plans/{plan_id}/first-month-gate")


def d_gate_check(operation, plan_id=None, client=None):
    payload = {"operation": operation}
    if plan_id is not None:
        payload["plan_id"] = plan_id
    return (client or manager).call(
        "POST", f"{G106}/first-month-gate/check", payload)


def d_reconcile(job_id, client=None):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/reconcile", {})


def d_confirm(job_id, report_id, client):
    return client.call(
        "POST", f"{G106}/jobs/{job_id}/reconcile/confirm",
        {"report_id": report_id})


def d_opening_on(plan_id, sheets, cutoff, first_open):
    job_id = mk_job("OPENING", plan_id, cutoff_date=cutoff,
                    first_open_month=first_open)
    upload(manager, job_id, "import.xlsx", make_xlsx(sheets))
    declare(job_id, (("MC-1", "ITEMS_DECLARED"),))
    walk_to_approved(job_id)
    st, body = execute(job_id)
    return job_id, st, body


# -- integration (coordinator): fragment D runs in the shared header
# namespace and does NOT re-register the shared parties PA-OWN /
# PA-PRI / PA-PAY / PA-TEN / PA-GUA: fragments A and C registered
# them earlier in this suite, and fragment C's section 9.4 appends a
# correction to the PA-PAY root, after which re-registering any of
# them with the original payload raises E-DUP-ROOT at posting.
# References from D's rows resolve by source key against those
# shared roots; only the D-unique party PA-VEN is registered here.

# -- base master/contract fixtures (condensed B4 setup) ---------------------
sql1("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
register_template()
d_base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "B5D Building",
        "住所": "Nagoya 1-1", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-VEN",)],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-101", "物件キー": "B-1", "部屋番号": "U-101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
})
walk_to_approved(d_base_job)
d_st, d_body = execute(d_base_job)
check("d_base: master data job posts", d_st == 200
      and job_status(d_base_job) == "POSTED", f"{d_st} {detail_of(d_body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B5D plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
d_contract_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1", "MC-1")],
    "M5U": [M5U_H, m5u_row("CU-1", "MC-1", "U-101")],
    "M6": [M6_H, m6_row("L-1", "L-1")],
    "M6P": [M6P_H, m6p_row("LP-1", "L-1", "PA-TEN", "LESSEE"),
            m6p_row("LP-G1", "L-1", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(d_contract_job)
d_st, d_body = execute(d_contract_job)
check("d_base: contract/lease job posts", d_st == 200
      and job_status(d_contract_job) == "POSTED",
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-1 / IM-E08 form A: no approved plan at all -> fail-closed, and the
# ALLOW entries are NOT blocked (the gate must not kill recovery paths).
# ==========================================================================
d_draft_plan = d_mk_plan(
    f"PD-DRAFT-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["D-NONE"]}},
    "2026-10-31", "2026-11-01", approve=False)
d_st, d_body = d_gate_check("payment_allocation", d_draft_plan)
check("d_ime08_form_a: DENY entry fail-closed when the plan is unapproved "
      "(IM-E08 form 1)", d_st == 403
      and "E-GATE-CLOSED" in detail_of(d_body), f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_gate_check("bank_statement_evidence_import", d_draft_plan)
check("d_ime08_form_a: ALLOW entry passes in the same closed state",
      d_st == 200 and d_body.get("allowed") is True,
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_gate_check("some_unlisted_operation", d_draft_plan)
check("d_matrix_ambiguous: an unlisted operation is treated as a new "
      "instruction and refused", d_st == 403
      and "E-GATE-AMBIGUOUS" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = exec_c.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": 0, "period_month": "2026-12-01"})
check("d_matrix_real_entry: the real settlements/generate entry is "
      "fail-closed while onboarding is in flight and the gate is closed",
      d_st == 403 and "E-GATE-CLOSED" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = exec_c.call("POST", f"{G106}/plans", {
    "plan_code": f"PD-ALLOW-{TAG}", "customer_name": "B5D allow probe",
    "cutoff_date": "2026-10-31", "first_open_month": "2026-11-01",
    "required_scopes": {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["D-NONE"]}}})
check("d_matrix_real_entry: master-data entry (plan create, ALLOW class) "
      "is not blocked by the closed gate", d_st == 201,
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-1 / IM-E08 form B: plan approved but the required identity list is
# incomplete -> gate stays closed.
# ==========================================================================
d_plan_b = d_mk_plan(
    f"PD-B-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["D-NONE"]}},
    "2026-07-31", "2026-08-01")
d_st, d_body = d_gate(d_plan_b)
d_conds = d_body.get("conditions") or {}
check("d_ime08_form_b: approved plan with an incomplete identity list "
      "keeps the gate closed (IM-E08 form 2)", d_st == 200
      and d_body.get("open") is False
      and (d_conds.get("c3_identity_complete") or {}).get("ok") is False,
      f"{d_st} {d_body}")
d_st, d_body = d_gate_check("first_settlement_generate", d_plan_b)
check("d_ime08_form_b: DENY entry refused for the incomplete plan",
      d_st == 403 and "E-GATE-CLOSED" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# Section 10.1/10.2/10.3: main OPENING job, snapshots, reconcile, confirm.
# ==========================================================================
d_acct_a = f"B5D{TAG[:4]}-A"
d_acct_b = f"B5D{TAG[:4]}-B"
d_acct_a_id = d_mk_account(d_acct_a, "7100001")
d_acct_b_id = d_mk_account(d_acct_b, "7100002")
d_plan = d_mk_plan(
    f"PD-MAIN-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": [d_acct_a, d_acct_b]}},
    "2026-10-31", "2026-11-01")
d_job1, d_st, d_body = d_opening_on(d_plan, {
    "F1": [F1_H, f1(d_acct_a, 200000, 30000), f1(d_acct_b, 50000)]},
    "2026-10-31", "2026-11-01")
check("d_reconcile_setup: OPENING job with two F1 roots posts",
      d_st == 200 and job_status(d_job1) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_batch1 = batch_of(d_job1)

for d_kind in ("DECLARED", "VALIDATED", "POSTED"):
    d_st, d_body = manager.call(
        "POST", f"{G106}/jobs/{d_job1}/control-snapshots",
        {"snapshot_kind": d_kind})
    check(f"d_snapshots_create: {d_kind} snapshot v1 stored (C-7)",
          d_st == 200 and d_body.get("version") == 1
          and d_body.get("snapshot_kind") == d_kind,
          f"{d_st} {detail_of(d_body)}")
d_st, d_body = manager.call(
    "GET", f"{G106}/jobs/{d_job1}/control-snapshots")
check("d_snapshots_versions: three snapshots listed, POSTED amounts carry "
      "the identity new+existing+unposted+out_of_scope == total",
      d_st == 200 and len(d_body) == 3 and all(
          (r["amounts"]["new_posted"] + r["amounts"]["existing_returned"]
           + r["amounts"]["unposted"] + r["amounts"]["out_of_scope"])
          == r["amounts"]["total"] for r in d_body),
      f"{d_st} {d_body}")
check("d_snapshots_posted_reflect: posted snapshot latest version is "
      "reflected into batch.control_totals (C-7)",
      sql1("SELECT control_totals FROM migration_batches "
           f"WHERE id={d_batch1}").find('"new_posted": 250000') >= 0,
      sql1("SELECT control_totals FROM migration_batches "
           f"WHERE id={d_batch1}"))

d_st, d_body = d_reconcile(d_job1)
d_rep1 = d_body.get("report") or {}
d_rec1 = d_body.get("reconciliation") or {}
check("d_reconcile_run: zero differences on the clean posted job; fund "
      "equation verified per entry (segment split, not grand total)",
      d_st == 200 and d_rec1.get("zero_diff") is True
      and len(d_rec1.get("fund_equation") or []) == 2
      and all(e.get("ok") for e in d_rec1.get("fund_equation") or []),
      f"{d_st} {d_body}")
check("d_reconcile_report_stored: report hash is bound to a stored_files "
      "row (report body in stored_files, IMPORT_JOB link)",
      bool(d_rep1.get("report_file_id"))
      and sql1("SELECT sha256 FROM stored_files WHERE id="
               f"{d_rep1.get('report_file_id', -1)}")
      == d_rep1.get("report_hash")
      and sql1("SELECT COUNT(*) FROM file_links WHERE entity_type="
               "'IMPORT_JOB' AND link_role='REPORT' AND entity_id="
               f"{d_job1}") != "0",
      f"{d_rep1}")
check("d_reconcile_state: job moved POSTED -> RECONCILING",
      job_status(d_job1) == "RECONCILING", job_status(d_job1))
d_fact_hash1 = d_body.get("fact_version_hash")

# stale confirm: tamper a segment (fact version advances), the confirm
# bound to the old fact version must be refused; restore afterwards.
d_seg_id = _int(sql1(
    "SELECT s.id FROM opening_fund_segments s JOIN fund_ledger_entries e "
    f"ON e.id=s.fund_entry_id WHERE e.migration_batch_id={d_batch1} "
    "ORDER BY s.id LIMIT 1"))
sql1(f"UPDATE opening_fund_segments SET amount=amount+5, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_id}")
d_st, d_body = d_confirm(d_job1, d_rep1.get("id", -1), exec_c)
check("d_confirm_stale: confirm after a fact change is refused "
      "(E-RECONCILE-STALE; hash-only confirmation does not exist)",
      d_st == 409 and "E-RECONCILE-STALE" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
sql1(f"UPDATE opening_fund_segments SET amount=amount-5, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_id}")
d_st, d_body = d_reconcile(d_job1)
d_fact_hash2 = d_body.get("fact_version_hash")
check("d_fact_version_progression: a segment change (no cash row) "
      "advanced the composite fact version (spec 10.3 invariant)",
      d_st == 200 and d_fact_hash2 not in (None, d_fact_hash1),
      f"{d_fact_hash1} -> {d_fact_hash2}")
d_rep2 = d_body.get("report") or {}
d_st, d_body = d_confirm(d_job1, d_rep2.get("id", -1), exec_c)
check("d_confirm_ok: third-party executive confirms under the joint lock; "
      "job and batch become RECONCILED", d_st == 200
      and job_status(d_job1) == "RECONCILED"
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={d_batch1}") == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-8(b) INV-K: reconciler qualification, both inequality directions.
# ==========================================================================
d_plan_q = d_mk_plan(
    f"PD-Q-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["Q1", "Q2"]}},
    "2026-08-31", "2026-09-01")
d_acct_q1 = f"B5D{TAG[:4]}-Q1"
d_acct_q2 = f"B5D{TAG[:4]}-Q2"
d_mk_account(d_acct_q1, "7100011")
d_mk_account(d_acct_q2, "7100012")
# q1: requested_by = executive (4); posted_by = manager (2)
d_job_q1 = d_mk_job_as(exec_c, "OPENING", d_plan_q,
                       cutoff_date="2026-08-31",
                       first_open_month="2026-09-01")
upload(manager, d_job_q1, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(d_acct_q1, 10000)]}))
declare(d_job_q1, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_q1)
execute(d_job_q1)
d_st, d_body = d_reconcile(d_job_q1)
d_rep_q1 = (d_body.get("report") or {}).get("id", -1)
d_st, d_body = d_confirm(d_job_q1, d_rep_q1, exec_c)
check("d_confirm_qualification_requester: the job requester cannot "
      "confirm reconciliation (INV-K)", d_st == 403
      and "E-RECONCILER-QUALIFICATION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_confirm(d_job_q1, d_rep_q1, d_exec2)
check("d_confirm_qualification_third: an unrelated executive confirms",
      d_st == 200 and job_status(d_job_q1) == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")
# q2: requested_by = manager (2); posted_by = executive (4)
d_job_q2 = mk_job("OPENING", d_plan_q, cutoff_date="2026-08-31",
                  first_open_month="2026-09-01")
upload(manager, d_job_q2, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(d_acct_q2, 10000)]}))
declare(d_job_q2, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_q2)
d_st, d_body = exec_c.call(
    "POST", f"{G106}/jobs/{d_job_q2}/execute-posting", {})
check("d_confirm_qualification_setup: executive executes posting for q2",
      d_st == 200 and job_status(d_job_q2) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_reconcile(d_job_q2)
d_rep_q2 = (d_body.get("report") or {}).get("id", -1)
d_st, d_body = d_confirm(d_job_q2, d_rep_q2, exec_c)
check("d_confirm_qualification_poster: posted_by cannot confirm "
      "reconciliation (INV-K)", d_st == 403
      and "E-RECONCILER-QUALIFICATION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_confirm(d_job_q2, d_rep_q2, d_exec2)
check("d_confirm_qualification_third2: an unrelated executive confirms q2",
      d_st == 200 and job_status(d_job_q2) == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-6: the gate opens only when all nine conditions hold (C-8 read-time
# computation; C-11 condition 8 not applicable and never declared).
# ==========================================================================
# Release any guard blocks left by earlier fragments (standalone: no-op)
# so condition 6 measures this plan's own state only.
sql1("UPDATE execution_blocks SET status='RELEASED', "
     "released_at=UTC_TIMESTAMP(6) WHERE status='ACTIVE' AND "
     "reason='REMITTANCE_UNKNOWN_UNVERIFIED' AND "
     f"id<={d_block_max0}")
# FIX-E (F-X2-7): the READY transition is now gated by the gate
# conjunction itself, so the cutover domains are activated BEFORE the
# transition (the legitimate order: satisfy every condition, then
# transition). Assertions below are unchanged.
for d_key in ("cutover_state:management_fee", "cutover_state:expenses",
              "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, updated_at) "
         f"VALUES ('{d_key}', '\"ACTIVATED\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\"ACTIVATED\"'")
exec_c.call("POST", f"{G106}/plans/{d_plan}/transition", {"to_status": "READY_FOR_FIRST_MONTH"})
d_st, d_body = d_gate(d_plan)
d_conds = d_body.get("conditions") or {}
check("d_gate_open_full: all nine conditions hold and the gate opens "
      "(read-time computation, nothing persisted)", d_st == 200
      and d_body.get("open") is True and len(d_conds) == 9
      and all((c or {}).get("ok") for c in d_conds.values()),
      f"{d_st} {d_body}")
check("d_gate_c8_not_applicable: condition 8 is a conditional branch -- "
      "no parallel run applies to this plan and no declaration path was "
      "used (C-11, B6 hand-off measurement)",
      "NOT_APPLICABLE" in str(
          (d_conds.get("c8_parallel_cutover") or {}).get("detail", "")),
      f"{d_conds.get('c8_parallel_cutover')}")
d_st, d_body = d_gate_check("payment_allocation", d_plan)
check("d_gate_open_check: DENY entry allowed once the gate is open",
      d_st == 200 and d_body.get("allowed") is True,
      f"{d_st} {detail_of(d_body)}")

# c3 substitution: same count, same amount, different identity -> closed.
d_row_a = _int(sql1(
    "SELECT id FROM import_staging_rows WHERE job_id="
    f"{d_job1} AND source_record_key='{esc(d_acct_a)}'"))
sql1(f"UPDATE import_staging_rows SET source_record_key='D-SUBSTITUTED' "
     f"WHERE id={d_row_a}")
d_st, d_body = d_gate(d_plan)
d_conds = d_body.get("conditions") or {}
check("d_gate_c3_substitution: replacing one required identity with "
      "another (same count, same amount) closes the gate (spec 10.4 "
      "identity-set invariant)", d_st == 200
      and d_body.get("open") is False
      and (d_conds.get("c3_identity_complete") or {}).get("ok") is False,
      f"{d_st} {d_body}")
sql1(f"UPDATE import_staging_rows SET source_record_key='{esc(d_acct_a)}' "
     f"WHERE id={d_row_a}")
d_st, d_body = d_gate(d_plan)
check("d_gate_c3_restored: gate reopens on read after the identity is "
      "restored (no persisted gate flag)", d_st == 200
      and d_body.get("open") is True, f"{d_st} {d_body}")

# ==========================================================================
# Section 10.5: post-RECONCILED difference -> SUSPENDED -> recovery.
# ==========================================================================
d_seg_a = _int(sql1(
    "SELECT s.id FROM opening_fund_segments s JOIN fund_ledger_entries e "
    f"ON e.id=s.fund_entry_id WHERE e.migration_batch_id={d_batch1} "
    f"AND e.fund_account_id={d_acct_a_id} ORDER BY s.id LIMIT 1"))
d_seg_b = _int(sql1(
    "SELECT s.id FROM opening_fund_segments s JOIN fund_ledger_entries e "
    f"ON e.id=s.fund_entry_id WHERE e.migration_batch_id={d_batch1} "
    f"AND e.fund_account_id={d_acct_b_id} ORDER BY s.id LIMIT 1"))
sql1(f"UPDATE opening_fund_segments SET amount=amount+1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_a}")
sql1(f"UPDATE opening_fund_segments SET amount=amount-1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_b}")
d_st, d_body = d_reconcile(d_job1)
d_rec_s = d_body.get("reconciliation") or {}
check("d_suspend_trigger: re-reconciliation after RECONCILED finds "
      "per-entry fund differences (grand total unchanged) and suspends "
      "the plan, keeping the RECONCILED history", d_st == 200
      and d_rec_s.get("zero_diff") is False
      and sum(1 for x in d_rec_s.get("differences") or []
              if x.startswith("E-FUND-EQ")) == 2
      and d_body.get("suspended") is True
      and sql1("SELECT status FROM onboarding_plans "
               f"WHERE id={d_plan}") == "SUSPENDED",
      f"{d_st} {d_body}")
d_st, d_body = d_gate(d_plan)
check("d_suspend_gate: SUSPENDED plan is fail-closed without waiting "
      "for evaluation (C-8)", d_st == 200
      and d_body.get("suspended") is True
      and d_body.get("open") is False, f"{d_st} {d_body}")
d_st, d_body = exec_c.call("POST", f"{G106}/plans/{d_plan}/recover",
                           {"correction_actor_id": 2})
check("d_recover_precondition: recovery before a confirmed zero-diff "
      "re-reconciliation is refused", d_st == 422
      and "E-RECOVERY-PRECONDITION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
sql1(f"UPDATE opening_fund_segments SET amount=amount-1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_a}")
sql1(f"UPDATE opening_fund_segments SET amount=amount+1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_b}")
d_st, d_body = d_reconcile(d_job1)
d_rep_fix = (d_body.get("report") or {}).get("id", -1)
d_st, d_body = d_confirm(d_job1, d_rep_fix, exec_c)
check("d_recover_rereconcile: corrected facts re-reconcile to zero "
      "differences and confirm", d_st == 200
      and job_status(d_job1) == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = exec_c.call("POST", f"{G106}/plans/{d_plan}/recover",
                           {"correction_actor_id": 4})
check("d_recover_qualification: recovery confirmer must differ from the "
      "correction performer (section 18)", d_st == 403
      and "E-RECOVERY-QUALIFICATION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_exec2.call("POST", f"{G106}/plans/{d_plan}/recover",
                            {"correction_actor_id": 2})
check("d_recover_ok: recovery restores IN_PROGRESS and leaves a "
      "recovery record (audit id + report ids)", d_st == 200
      and d_body.get("status") == "IN_PROGRESS"
      and bool((d_body.get("recovery") or {}).get("audit_id"))
      and (d_body.get("recovery") or {}).get("report_ids"),
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-6 condition 5: POSTED alone does not open the gate.
# ==========================================================================
d_acct_p = f"B5D{TAG[:4]}-P"
d_mk_account(d_acct_p, "7100021")
d_plan2 = d_mk_plan(
    f"PD-P-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": [d_acct_p]}},
    "2026-09-30", "2026-10-01")
d_job_p, d_st, d_body = d_opening_on(d_plan2, {
    "F1": [F1_H, f1(d_acct_p, 70000)]}, "2026-09-30", "2026-10-01")
exec_c.call("POST", f"{G106}/plans/{d_plan2}/transition", {"to_status": "READY_FOR_FIRST_MONTH"})
d_st, d_body = d_gate(d_plan2)
d_conds = d_body.get("conditions") or {}
check("d_gate_c5_posted_only: a POSTED (not RECONCILED) opening scope "
      "keeps the gate closed while identity completeness holds",
      d_st == 200 and d_body.get("open") is False
      and (d_conds.get("c5_opening_reconciled") or {}).get("ok") is False
      and (d_conds.get("c3_identity_complete") or {}).get("ok") is True,
      f"{d_st} {d_body}")

# ==========================================================================
# Section 10.6: UNRESOLVED items gate the RECONCILED decision.
# ==========================================================================
d_job_f11 = mk_job("OPENING", OPENING_PLAN)
upload(manager, d_job_f11, "import.xlsx", make_xlsx({
    "F11": [F11_H, row(F11_H, **{
        "事項キー": "MT-D2", "事項種別": "OTHER",
        "内容": "旧管理会社の精算書未着", "処置期限": "2027-01-31",
        "処置状態": "OPEN", "責任者キー": "2", "金額": 15000})]}))
declare(d_job_f11, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_f11)
d_st, d_body = execute(d_job_f11)
check("d_unresolved_setup: F11 matter without evidence posts as a root",
      d_st == 200 and job_status(d_job_f11) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_reconcile(d_job_f11)
d_rec_u = d_body.get("reconciliation") or {}
d_rep_u = (d_body.get("report") or {}).get("id", -1)
check("d_unresolved_blocks: an UNRESOLVED item with no attribution "
      "evidence blocks RECONCILED (E-UNRESOLVED in the differences)",
      d_st == 200 and d_rec_u.get("zero_diff") is False
      and any(x.startswith("E-UNRESOLVED")
              for x in d_rec_u.get("differences") or [])
      and (d_rec_u.get("unresolved") or {}).get("blocking") is True,
      f"{d_st} {d_body}")
d_st, d_body = d_confirm(d_job_f11, d_rep_u, exec_c)
check("d_unresolved_confirm_refused: confirm is refused while the "
      "UNRESOLVED item blocks (E-CTRL-TOTAL)", d_st == 422
      and "E-CTRL-TOTAL" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
sql1("UPDATE migration_batch_items SET source_payload=JSON_SET("
     "source_payload, '$.evidence_ref', 'B5D-EVIDENCE') WHERE "
     f"batch_id={batch_of(d_job_f11)} AND object_category='UNRESOLVED'")
d_st, d_body = d_reconcile(d_job_f11)
d_rec_u2 = d_body.get("reconciliation") or {}
check("d_unresolved_cleared: with evidence, isolation, due date and a "
      "responsible party set, the item no longer blocks zero-diff",
      d_st == 200 and d_rec_u2.get("zero_diff") is True
      and (d_rec_u2.get("unresolved") or {}).get("blocking") is False,
      f"{d_st} {d_body}")

# ==========================================================================
# C-B5-6 condition 6 + C-10 port: an F10 UNVERIFIABLE posting raises the
# section 7.5 guard; the blocking port reports the real guard count and
# the operation_cases NOT_LANDED meta (B6 hand-off for (ii)).
# ==========================================================================
d_acct_g = f"B5D{TAG[:4]}-G"
d_mk_account(d_acct_g, "7100031")
d_job_g = mk_job("OPENING", OPENING_PLAN)
upload(manager, d_job_g, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(d_acct_g, 100000)],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-D10", "義務連番": 1, "帰属根拠キー": "BK-D10",
        "未清償残額": 50000, "保管口座キー": d_acct_g,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-D10", "出金証拠状態": "UNVERIFIABLE",
        "送金先当事者キー": "PA-PAY", "目的地バージョン": 1,
        "契约キー": "MC-1", "試行金額": 50000})]}))
declare(d_job_g, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_g)
d_st, d_body = execute(d_job_g)
check("d_gate_c6_setup: F10 UNVERIFIABLE job posts and raises the guard",
      d_st == 200 and job_status(d_job_g) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = manager.call(
    "GET", f"{G106}/first-month-gate/blocking-items")
check("d_blocking_port: C-10 query port returns the real guard count "
      "and the operation_cases LANDED connection (B6 C-10(ii))",
      d_st == 200 and _int(d_body.get("guard_unresolved")) >= 1
      and d_body.get("operation_cases_status") == "LANDED"
      and isinstance(d_body.get("operation_cases_blocking"), int)
      and _int(d_body.get("total"))
      == _int(d_body.get("guard_unresolved"))
      + _int(d_body.get("operation_cases_blocking")),
      f"{d_st} {d_body}")
d_st, d_body = d_gate(d_plan2)
d_conds = d_body.get("conditions") or {}
check("d_gate_c6_guard: one unresolved guard item closes the gate "
      "(condition 6)", d_st == 200 and d_body.get("open") is False
      and (d_conds.get("c6_no_blocking") or {}).get("ok") is False,
      f"{d_st} {d_body}")

# -- matrix sweep: every D_GATE_MATRIX entry through the gate-check port --
d_matrix_expect = {
    "invoice_generate": 403, "payment_allocation": 403,
    "fund_occupation": 403, "expense_payment": 403,
    "remittance_instruction": 403, "remittance_file_generate": 403,
    "refund_execute": 403, "month_close_prepare": 403,
    "month_close_execute": 403, "first_settlement_generate": 403,
    "external_delivery": 403,
    "master_data_reference_edit": 200, "trial_calculation": 200,
    "bank_statement_evidence_import": 200, "bank_statement_classify": 200,
    "bank_result_registration": 200, "existing_fact_confirmation": 200,
}
for d_op, d_expect in sorted(d_matrix_expect.items()):
    d_st, d_body = d_gate_check(d_op, d_plan2)
    check(f"d_matrix_entry[{d_op}]: gate-check port returns {d_expect} "
          "while the gate is closed", d_st == d_expect,
          f"{d_st} {detail_of(d_body)}")

# -- restore cutover domain states touched by this fragment -----------------
sql1("DELETE FROM system_configs WHERE config_key IN "
     "('cutover_state:management_fee','cutover_state:expenses',"
     "'cutover_state:remittance')")
for d_key, d_val in d_cutover_orig.items():
    sql1("INSERT INTO system_configs (config_key, value_json, updated_at) "
         f"VALUES ('{esc(d_key)}', '{esc(d_val)}', UTC_TIMESTAMP())")
# ==========================================================================
# B5 road 3b (supplementary) fragment: frozen spec 9.5 "qualification
# loss effect" (資格喪失効果) -- connection of the g103-side
# eligibility points to registration_revoked_at.
#
# Road 3 landed the revocation procedure and three connections inside
# g106 only (native-code resolution E-REVOKED-ENTITY, posting-time
# destination revalidation, share-gate evaluation). This fragment
# verifies the additive g103 connections (domain_g103.py,
# assert_not_revoked103 / entity_revoked103, error E-REVOKED-ENTITY,
# HTTP 409 -- the same form as the g106 connections):
#   coverage calculation   : contract_for_unit_at (via meter reading)
#   occupancy derivation   : lease_for_unit_at (via meter reading)
#   fund calculation       : management-fees/generate (explicit + the
#                            all-contracts branch exclusion),
#                            settlements/generate, expenses create
#   unit eligibility       : utility-meters create on a revoked unit
# Positive controls: the same g103 routes on the non-revoked sibling
# contract / lease / unit pass as before.
# ==========================================================================

# The demo seed carries month_closes 2026-11 as PREPARED, which would
# period-lock every c2 g103 write (same seed handling as the g103
# suites: test_g103_fee.py deletes these two rows at start).
sql1("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")

# -- C2 fixtures: a fresh building / units / contracts / leases ---------
c2_job1, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-C2", "物件コード": "B-C2", "物件名": "C2 Building",
        "住所": "Nagoya 4-4", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-C2O", "PA-C2T")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-C2", "部屋番号": u,
                     "所有者キー": "PA-C2O", "募集賃料": 70000})
        for u in ("U-C2A", "U-C2B", "U-C2C")],
})
walk_to_approved(c2_job1)
c2_st, c2_body = execute(c2_job1)
check("c2 fixture: building/parties/units job posts",
      c2_st == 200 and job_status(c2_job1) == "POSTED",
      f"{c2_st} {detail_of(c2_body)}")

c2_job2, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-C2R", "MC-C2R"), m5_row("MC-C2L", "MC-C2L")],
    "M5U": [M5U_H, m5u_row("CU-C2R", "MC-C2R", "U-C2A"),
            m5u_row("CU-C2L", "MC-C2L", "U-C2B")],
    "M6": [M6_H, m6_row("L-C2R", "L-C2R", **{
               "部屋キー": "U-C2A", "借主キー": "PA-C2T"}),
           m6_row("L-C2L", "L-C2L", **{
               "部屋キー": "U-C2B", "借主キー": "PA-C2T"})],
    "M6P": [M6P_H, m6p_row("LP-C2R", "L-C2R", "PA-C2T", "LESSEE"),
            m6p_row("LP-C2RG", "L-C2R", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0}),
            m6p_row("LP-C2L", "L-C2L", "PA-C2T", "LESSEE"),
            m6p_row("LP-C2LG", "L-C2L", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(c2_job2)
c2_st, c2_body = execute(c2_job2)
check("c2 fixture: contracts/leases job posts",
      c2_st == 200 and job_status(c2_job2) == "POSTED",
      f"{c2_st} {detail_of(c2_body)}")

c2_mc_rev = _int(contract_id("MC-C2R"))
c2_mc_live = _int(contract_id("MC-C2L"))
c2_unit_a = _int(sql1("SELECT id FROM units WHERE tenant_id=1 "
                      "AND unit_number='U-C2A'"))
c2_unit_b = _int(sql1("SELECT id FROM units WHERE tenant_id=1 "
                      "AND unit_number='U-C2B'"))
c2_unit_c = _int(sql1("SELECT id FROM units WHERE tenant_id=1 "
                      "AND unit_number='U-C2C'"))
c2_lease_rev = _int(sql1("SELECT id FROM leases WHERE tenant_id=1 "
                         "AND lease_code='L-C2R'"))
c2_lease_live = _int(sql1("SELECT id FROM leases WHERE tenant_id=1 "
                          "AND lease_code='L-C2L'"))
check("c2 fixture: entity ids resolved",
      c2_mc_rev > 0 and c2_mc_live > 0 and c2_unit_a > 0
      and c2_unit_b > 0 and c2_unit_c > 0
      and c2_lease_rev > 0 and c2_lease_live > 0,
      f"mc_rev={c2_mc_rev} mc_live={c2_mc_live} ua={c2_unit_a} "
      f"ub={c2_unit_b} uc={c2_unit_c} lr={c2_lease_rev} "
      f"ll={c2_lease_live}")

# Revoke (entity layer) the R-side contract, the R-side lease and the
# spare unit, through the road-3 procedure (spec 9.5).
for c2_frag, c2_label in (("MGMT_CONTRACT:MC-C2R", "contract MC-C2R"),
                          ("LEASE:L-C2R", "lease L-C2R"),
                          ("UNIT:U-C2C", "unit U-C2C")):
    c2_root = c_root_id(c2_frag)
    c2_st, c2_body = exec_c.call(
        "POST", f"{G106}/registry/roots/{c2_root}/revoke-entity",
        {"reason": "c2 fixture: registered in error"})
    check(f"c2 fixture: entity revocation lands for {c2_label}",
          c2_st == 200, f"{c2_st} {detail_of(c2_body)} root={c2_root}")

# -- fund calculation: management fee generation ------------------------
c2_st, c2_body = finance.call(
    "POST", f"{G103}/management-fees/generate",
    {"management_contract_id": c2_mc_rev, "period_month": "2026-11-01"})
check("9.5 g103 fee generation: revoked contract is blocked with "
      "E-REVOKED-ENTITY (fund calculation does not include it)",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call(
    "POST", f"{G103}/management-fees/generate",
    {"management_contract_id": c2_mc_live, "period_month": "2026-11-01"})
check("9.5 g103 fee generation (positive control): live contract "
      "is not blocked by the revocation check; while the first-month "
      "gate is closed it is blocked with 403 E-GATE-CLOSED (FIX-F "
      "F-04, verdict 6-1 follow)",
      c2_st == 403 and "E-GATE-CLOSED" in detail_of(c2_body)
      and "E-REVOKED-ENTITY" not in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call(
    "POST", f"{G103}/management-fees/generate",
    {"period_month": "2026-10-01"})
c2_all_ids = [r.get("management_contract_id")
              for r in (c2_body.get("results") or [])
              if isinstance(r, dict)] \
    if isinstance(c2_body, dict) else []
check("9.5 g103 fee generation (all-contracts branch): while the "
      "first-month gate is closed the batch is blocked with 403 "
      "E-GATE-CLOSED before any contract is generated (FIX-F F-04, "
      "verdict 6-1 follow)",
      c2_st == 403 and "E-GATE-CLOSED" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)} rev_in={c2_mc_rev in c2_all_ids} "
      f"live_in={c2_mc_live in c2_all_ids} n={len(c2_all_ids)}")

# -- fund calculation: settlement generation ----------------------------
c2_st, c2_body = finance.call(
    "POST", f"{G103}/settlements/generate",
    {"management_contract_id": c2_mc_rev, "period_month": "2026-11-01"})
check("9.5 g103 settlement generation: revoked contract is blocked "
      "with E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call(
    "POST", f"{G103}/settlements/generate",
    {"management_contract_id": c2_mc_live, "period_month": "2026-11-01"})
check("9.5 g103 settlement generation (positive control): live "
      "contract is not blocked by the revocation check",
      "E-REVOKED-ENTITY" not in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")

# -- fund calculation: expense creation ---------------------------------
c2_st, c2_body = manager.call("POST", f"{G103}/expenses", {
    "management_contract_id": c2_mc_rev, "source_type": "MANUAL",
    "source_reference": f"C2-EXP-R-{TAG}", "description": "c2 revoked",
    "amount": 1000, "tax_amount": 0})
check("9.5 g103 expense create: revoked contract is blocked with "
      "E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = manager.call("POST", f"{G103}/expenses", {
    "management_contract_id": c2_mc_live, "source_type": "MANUAL",
    "source_reference": f"C2-EXP-L-{TAG}", "description": "c2 live",
    "amount": 1000, "tax_amount": 0})
check("9.5 g103 expense create (positive control): live contract "
      "accepts the expense as before",
      c2_st == 201, f"{c2_st} {detail_of(c2_body)}")

# -- occupancy derivation + coverage: meter readings --------------------
c2_st, c2_body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": f"C2MTR-A-{TAG}", "unit_id": c2_unit_a,
    "meter_type": "WATER"})
c2_meter_a = c2_body.get("id", -1) if isinstance(c2_body, dict) else -1
check("c2 fixture: meter on the revoked-lease unit is created "
      "(the unit itself is not revoked)",
      c2_st == 201, f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": c2_meter_a, "reading_date": "2026-11-15",
    "service_month": "2026-11-01", "current_value": 100})
check("9.5 g103 meter reading: occupancy derivation hits the revoked "
      "lease and blocks with E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": f"C2MTR-B-{TAG}", "unit_id": c2_unit_b,
    "meter_type": "WATER"})
c2_meter_b = c2_body.get("id", -1) if isinstance(c2_body, dict) else -1
c2_st, c2_body = manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": c2_meter_b, "reading_date": "2026-11-15",
    "service_month": "2026-11-01", "current_value": 100})
check("9.5 g103 meter reading (positive control): live lease/unit "
      "derives and the reading is created as before",
      c2_st == 201, f"{c2_st} {detail_of(c2_body)}")

# -- unit eligibility: meter creation on a revoked unit -----------------
c2_st, c2_body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": f"C2MTR-C-{TAG}", "unit_id": c2_unit_c,
    "meter_type": "WATER"})
check("9.5 g103 meter create: revoked unit is blocked with "
      "E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")


# ==========================================================================
# Coordinator supplementary section (integration): section 7.3 landing
# revalidation connection for section 9.5 revocation. The integrated
# candidate already carries the connection in domain_g106
# (_revalidate_destination catches E-REVOKED-ENTITY from
# resolve_ref_entity and fails the posting with E-REVALIDATION);
# road 3b's fragment verified the g103 side only, so the landing-side
# permanent checks are added here at integration (disclosed in the
# review package).
# ==========================================================================
c2_job3, _s, _b = run_job({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-C2P", "当事者コード": "PA-C2P", "区分": "個人",
        "氏名／法人名": "Party PA-C2P"})]})
walk_to_approved(c2_job3)
c2_st, c2_body = execute(c2_job3)
check("c2/7.3 fixture: payee party job posts",
      c2_st == 200 and job_status(c2_job3) == "POSTED",
      f"{c2_st} {detail_of(c2_body)}")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-C2P')}, 1, '0001', '001', 'ORDINARY',
   '7654321', 'C2 Payee', 'ACTIVE', '2026-01-01', 'USER')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-C2T')}, 1, '0001', '001', 'ORDINARY',
   '7654322', 'C2 Tenant', 'ACTIVE', '2026-01-01', 'USER')""")
c2_acct_st, c2_acct_body = exec_c.call("POST", f"{G103}/fund-accounts", {
    "account_code": f"C2-{TAG}", "account_name": f"C2-{TAG}",
    "account_type": "OWNER_FUNDS", "is_simulated": False,
    "bank_code": "0010", "branch_code": "010",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "ビーヨン",
    "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
check("c2/7.3 fixture: fund account created",
      c2_acct_st in (200, 201), f"{c2_acct_st} {detail_of(c2_acct_body)}")
c2_root_c2p = _int(sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    f"AND source_identity_key='{SYSTEM}:{NS}:PARTY:PA-C2P'"))
c2_st, c2_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c2_root_c2p}/revoke-entity",
    {"reason": "c2 landing revalidation fixture"})
check("c2/7.3 fixture: payee party entity revocation lands",
      c2_st == 200
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={party_id('PA-C2P')}") != "NULL",
      f"{c2_st} {detail_of(c2_body)}")


def c2_f10_job(payee, basis, settlement):
    # The F1 row rides in the same job (the pattern of fragment D's
    # section 10.4 setup): without it the F10 basis reference stays
    # unresolved (W-OPENING-REF) and the row is held before the
    # payee revalidation is ever reached.
    return opening_job(
        {"F1": [F1_H, f1(f"C2-{TAG}", 30000, 0)],
         "F10": [F10_H, row(F10_H, **{
            "精算キー": settlement, "義務連番": 1, "帰属根拠キー": basis,
            "未清償残額": 30000, "保管口座キー": f"C2-{TAG}",
            "実行主体": "旧管理会社", "試行日": "2026-11-20",
            "銀行証拠参照": "EV-C2", "出金証拠状態": "UNVERIFIABLE",
            "送金先当事者キー": payee, "目的地バージョン": 1,
            "契约キー": "MC-C2L", "試行金額": 30000})]},
        declarations=(("MC-C2L", "ITEMS_DECLARED"),))


c2_job_rev, (c2_st, c2_body) = c2_f10_job("PA-C2P", "BK-C2R", "STL-C2R")
check("9.5/7.3 landing: F10 naming a revoked payee does not land "
      "(posting-time revalidation E-REVALIDATION via E-REVOKED-ENTITY; "
      "the row stays unbound, no settlement shell is created for it)",
      sql1("SELECT COALESCE(target_entity_id, 'NULL') "
           "FROM import_staging_rows "
           f"WHERE job_id={c2_job_rev} AND sheet_kind='F10'") == "NULL",
      f"{c2_st} {detail_of(c2_body)} {job_status(c2_job_rev)} "
      f"{row_of(c2_job_rev, 'F10', 'STL-C2R')}")
c2_job_live, (c2_st, c2_body) = c2_f10_job("PA-C2T", "BK-C2L", "STL-C2L")
check("9.5/7.3 landing (positive control): F10 naming the live payee "
      "lands (row bound to its owner_settlements shell) and the job "
      "posts",
      c2_st == 200 and job_status(c2_job_live) == "POSTED"
      and sql1("SELECT COALESCE(target_entity_type, 'NULL') "
               "FROM import_staging_rows "
               f"WHERE job_id={c2_job_live} AND sheet_kind='F10'")
      == "owner_settlements",
      f"{c2_st} {detail_of(c2_body)} {job_status(c2_job_live)} "
      f"{row_of(c2_job_live, 'F10', 'STL-C2L')}")
