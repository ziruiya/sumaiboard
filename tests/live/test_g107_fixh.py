"""G1-07 FIX-F live suite (first-month gate evaluation repair).

Header/helpers are the B5 shared header verbatim (plan/job/opening
fixture builders); the FIX-F scenario at the end of this file is the
batch original. Checks carry the FIXF- prefix.

Covers the G107-RUN-002 verdict dispositions:
- F-01 (DEF P1): plan completeness counts reason-recorded terminal
  dispositions (hard-gate rejection / HELD with recorded reason)
  toward c4, without weakening fail-closed for unrecorded rows.
- F-02 (DEF P1): a POST_FAILED opening job leaves the c5 awaiting
  set only when a same-plan successor job covering the same
  categories has RECONCILED (or a formal closure is recorded).
- F-04 (DEF P3): management-fees/generate gate coverage symmetric
  with settlements/generate.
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
exec_c = h.demo(4)           # user 4, executive (demo login; FIX-E stack runs non-public demo mode, as FIX-A)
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
M4_H = ["持分キー", "部屋キー", "所有者キー", "持分分子", "持分分母",
        "効力開始日", "効力終了日", "取得事由", "備考"]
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
# FIX-H scenario (G107-RUN-003 verdict, defect F-R3-01):
# d_plan_completeness c4 attribution for CONTRACT_UNIT (parent-root
# attribution paired with management_contract_units landing) and
# LEASE_PARTY derived-root normalisation (evaluation side only).
# =====================================================================

d_exec2, d_exec2_id = h.ex02_client()
register_template()


def d_mk_plan(code, scopes, cutoff, first_open, approve=True):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "FIXH KK",
        "cutoff_date": cutoff, "first_open_month": first_open,
        "required_scopes": scopes})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    if approve and plan_id > 0:
        exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


def d_gate(plan_id):
    return exec_c.call("GET", f"{G106}/plans/{plan_id}/first-month-gate")


def plan_status(plan_id):
    return sql1("SELECT status FROM onboarding_plans "
                f"WHERE id={plan_id}")


def conds_of(body):
    return body.get("conditions") or {}


def stage_row(job_id, sheet, key, category, payload, status="VALID"):
    return manager.call("POST", f"{G106}/jobs/{job_id}/staging-rows", {
        "file_seq": 1, "sheet_kind": sheet, "row_no": 99,
        "source_record_key": key, "object_category": category,
        "raw_payload": payload, "normalized_payload": payload,
        "candidate_flag": 1, "row_status": status})


ALL_SCOPES = {
    "BUILDING": {"status": "REQUIRED", "identity_keys": ["B-1"]},
    "PARTY": {"status": "REQUIRED",
              "identity_keys": ["PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN",
                                "PA-GUA"]},
    "UNIT": {"status": "REQUIRED", "identity_keys": ["U-101"]},
    "MGMT_CONTRACT": {"status": "REQUIRED", "identity_keys": ["MC-1"]},
    "CONTRACT_UNIT": {"status": "REQUIRED", "identity_keys": ["CU-1"]},
    "LEASE": {"status": "REQUIRED", "identity_keys": ["L-1"]},
    "LEASE_PARTY": {"status": "REQUIRED", "identity_keys": ["LP-L-1", "LP-L-1G"]},
}

# Positive: all-scope plan must reach c4=true and gate open.
plan_p = d_mk_plan(f"PH-P-{TAG}", ALL_SCOPES, "2028-03-31", "2028-04-01")
check("FIXH-01 setup: all-scope plan approved IN_PROGRESS",
      plan_p > 0 and plan_status(plan_p) == "IN_PROGRESS",
      f"plan={plan_p} status={plan_status(plan_p)}")

# Parties-only base job bound to plan_p, so PA-PAY exists for the
# destination insert; fee plan + destination must exist BEFORE the
# all-scope job posts its management contract.
base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "FIXH Building",
        "住所": "Nagoya 1-1", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-GUA")],
    "M2": [M2_H, row(M2_H, **{"部屋キー": "U-101", "物件キー": "B-1",
                              "部屋番号": "U-101", "所有者キー": "PA-OWN",
                              "募集賃料": 80000})],
}, plan_id=plan_p)
walk_to_approved(base_job)
st, body = execute(base_job)
check("FIXH-00 setup: base master job posts on the all-scope plan",
      st == 200 and job_status(base_job) == "POSTED",
      f"{st} {detail_of(body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'FIXH plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

jm_p, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1", "MC-1")],
    "M5U": [M5U_H, m5u_row("CU-1", "MC-1", "U-101")],
    "M6": [M6_H, m6_row("L-1", "L-1")],
    "M6P": [M6P_H, m6p_row("LP-L-1", "L-1", "PA-TEN", "LESSEE"),
            m6p_row("LP-L-1G", "L-1", "PA-GUA", "GUARANTOR")],
}, plan_id=plan_p)
walk_to_approved(jm_p)
st, body = execute(jm_p)
check("FIXH-02 setup: all-scope master job posts (MC + CU + lease + LP)",
      st == 200 and job_status(jm_p) == "POSTED",
      f"{st} {detail_of(body)} job={job_status(jm_p)}")
cu_parent = sql1("SELECT target_entity_id FROM import_staging_rows "
                 "WHERE job_id=" + str(jm_p) +
                 " AND object_category='CONTRACT_UNIT'")
mcu_n = sql1("SELECT COUNT(*) FROM management_contract_units "
             "WHERE tenant_id=1 AND management_contract_id="
             + (cu_parent or "-1"))
lp_root_n = sql1("SELECT COUNT(*) FROM master_source_registry "
                 "WHERE tenant_id=1 AND job_id=" + str(jm_p) +
                 " AND source_identity_key LIKE '%#%'")
check("FIXH-03 setup: CU landed in management_contract_units and the "
      "LP derived root exists in the registry",
      mcu_n == "1" and _int(lp_root_n) >= 1,
      f"mcu={mcu_n} lp_root={lp_root_n}")

st, body = d_gate(plan_p)
conds = conds_of(body)
guidance = body.get("guidance") or {}
check("FIXH-04 F-R3-01 positive: c4_master_landed is true for the "
      "all-scope plan (CU attributed via parent root + MCU landing; "
      "LP counted via derived-root normalisation)",
      st == 200 and (conds.get("c4_master_landed") or {}).get("ok") is True,
      f"{st} c4={conds.get('c4_master_landed')} "
      f"incomplete={guidance.get('incomplete_scopes')}")
check("FIXH-05 F-R3-01 positive: incomplete_scopes no longer lists "
      "LEASE_PARTY or CONTRACT_UNIT",
      "LEASE_PARTY" not in (guidance.get("incomplete_scopes") or [])
      and "CONTRACT_UNIT" not in (guidance.get("incomplete_scopes") or []),
      f"incomplete={guidance.get('incomplete_scopes')}")

for key in ("cutover_state:management_fee", "cutover_state:expenses",
            "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, "
         "updated_at) "
         f"VALUES ('{key}', '\"ACTIVATED\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\"ACTIVATED\"'")
st, body = exec_c.call("POST", f"{G106}/plans/{plan_p}/transition",
                       {"to_status": "READY_FOR_FIRST_MONTH"})
check("FIXH-06 positive: all-scope plan READY transition succeeds",
      st == 200 and plan_status(plan_p) == "READY_FOR_FIRST_MONTH",
      f"{st} {detail_of(body)} status={plan_status(plan_p)}")
st, body = d_gate(plan_p)
check("FIXH-07 positive: gate open=True for the all-scope plan",
      st == 200 and body.get("open") is True,
      f"{st} open={body.get('open')} conds={conds_of(body)}")

# Negative (a): CU row whose parent root IS landed but which itself
# has no MCU landing must NOT be attributed -- c4 false.
scopes_a = {
    "MGMT_CONTRACT": {"status": "REQUIRED", "identity_keys": ["MC-1"]},
    "CONTRACT_UNIT": {"status": "REQUIRED",
                      "identity_keys": ["CU-1", "CU-ORPHAN"]},
}
plan_a = d_mk_plan(f"PH-A-{TAG}", scopes_a, "2028-05-31", "2028-06-01")
jm_a = mk_job("MASTER", plan_a)
st, body = stage_row(jm_a, "M5U", "CU-ORPHAN", "CONTRACT_UNIT",
                     {"contract_key": "MC-1", "unit_key": "U-101",
                      "valid_from": "2026-05-01",
                      "valid_to": "2027-03-31"})
check("FIXH-08 setup: orphan CU row staged (parent landed, no MCU row)",
      st == 201, f"{st} {detail_of(body)}")
sql1("UPDATE import_staging_rows SET target_entity_type='MGMT_CONTRACT', "
     f"target_entity_id={cu_parent} WHERE job_id={jm_a} "
     "AND source_record_key='CU-ORPHAN'")
st, body = d_gate(plan_a)
conds = conds_of(body)
check("FIXH-09 negative (a): CU row without an MCU landing is NOT "
      "attributed even though its parent root landed -- c4 false",
      st == 200 and body.get("open") is False
      and (conds.get("c4_master_landed") or {}).get("ok") is False
      and "CONTRACT_UNIT" in str(
          (body.get("guidance") or {}).get("incomplete_scopes")),
      f"{st} open={body.get('open')} c4={conds.get('c4_master_landed')} "
      f"incomplete={(body.get('guidance') or {}).get('incomplete_scopes')}")

# Negative (b): LP row with no derived root must NOT be counted.
scopes_b = {
    "LEASE_PARTY": {"status": "REQUIRED",
                    "identity_keys": ["LP-L-GHOST"]},
}
plan_b = d_mk_plan(f"PH-B-{TAG}", scopes_b, "2028-07-31", "2028-08-01")
jm_b = mk_job("MASTER", plan_b)
st, body = stage_row(jm_b, "M6P", "LP-L-GHOST", "LEASE_PARTY",
                     {"lease_key": "L-GHOST", "party_key": "PA-TEN",
                      "party_role": "LESSEE", "valid_from": "2026-04-01"})
check("FIXH-10 setup: ghost LP row staged (no derived root exists)",
      st == 201, f"{st} {detail_of(body)}")
st, body = d_gate(plan_b)
conds = conds_of(body)
check("FIXH-11 negative (b): LP row without a derived root is NOT "
      "counted -- c4 false",
      st == 200 and body.get("open") is False
      and (conds.get("c4_master_landed") or {}).get("ok") is False
      and "LEASE_PARTY" in str(
          (body.get("guidance") or {}).get("incomplete_scopes")),
      f"{st} open={body.get('open')} c4={conds.get('c4_master_landed')} "
      f"incomplete={(body.get('guidance') or {}).get('incomplete_scopes')}")

# Negative (c): unlanded row with no recorded reason keeps gate closed.
plan_c = d_mk_plan(
    f"PH-C-{TAG}",
    {"MGMT_CONTRACT": {"status": "REQUIRED", "identity_keys": ["MC-NC"]}},
    "2028-09-30", "2028-10-01")
jm_c = mk_job("MASTER", plan_c)
st, body = manager.call("POST", f"{G106}/jobs/{jm_c}/staging-rows", {
    "file_seq": 1, "sheet_kind": "M5", "row_no": 1,
    "source_record_key": "MC-NC", "object_category": "MGMT_CONTRACT",
    "raw_payload": {"contract_key": "MC-NC"},
    "normalized_payload": {"contract_key": "MC-NC"},
    "candidate_flag": 0, "row_status": "HELD"})
check("FIXH-12 setup: unrecorded HELD row staged via API",
      st == 201, f"{st} {detail_of(body)}")
st, body = d_gate(plan_c)
conds = conds_of(body)
check("FIXH-13 negative (c): unlanded row with no recorded reason "
      "keeps c4 false and the gate closed",
      st == 200 and body.get("open") is False
      and (conds.get("c4_master_landed") or {}).get("ok") is False,
      f"{st} open={body.get('open')} c4={conds.get('c4_master_landed')}")

sql1("DELETE FROM system_configs WHERE config_key IN "
     "('cutover_state:management_fee','cutover_state:expenses',"
     "'cutover_state:remittance')")

h.finish()
