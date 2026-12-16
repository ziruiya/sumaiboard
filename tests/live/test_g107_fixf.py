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
# FIX-F scenario (G107-RUN-002 verdict: F-01 / F-02 / F-04).
# Helpers are the B5 module-D helpers, reused verbatim in spirit:
# d_mk_plan / d_mk_account / d_gate / d_gate_check / d_reconcile /
# d_confirm / d_opening_on (defined below, same shapes as b5part_d).
# =====================================================================

d_exec2, d_exec2_id = h.ex02_client()
register_template()


def d_mk_plan(code, scopes, cutoff, first_open, approve=True):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "FIXF KK",
        "cutoff_date": cutoff, "first_open_month": first_open,
        "required_scopes": scopes})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    if approve and plan_id > 0:
        exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


def d_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "FIXF",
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


def plan_status(plan_id):
    return sql1("SELECT status FROM onboarding_plans "
                f"WHERE id={plan_id}")


def conds_of(body):
    return body.get("conditions") or {}


# ---------------------------------------------------------------------
# Base master data (B3 shape): building B-1, parties, units U-101
# (single owner) and U-102 (shared 1/2 + 1/2, the share-gate premise),
# fee plan FP-{TAG} and an ACTIVE destination v1 for PA-PAY.
# ---------------------------------------------------------------------
base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "FIXF Building",
        "住所": "Nagoya 1-1", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-GUA",
                  "PA-OWN2")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-1", "部屋番号": u,
                     "所有者キー": o, "募集賃料": 80000})
        for u, o in (("U-101", "PA-OWN"), ("U-102", "PA-OWN2"))],
})
walk_to_approved(base_job)
st, body = execute(base_job)
check("FIXF-00 setup: base master data job posts", st == 200
      and job_status(base_job) == "POSTED", f"{st} {detail_of(body)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'FIXF plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

shares_job, _s, _b = run_job({
    "M4": [M4_H,
           row(M4_H, **{"持分キー": "SH-1", "部屋キー": "U-102",
                        "所有者キー": "PA-OWN", "持分分子": 1,
                        "持分分母": 2, "効力開始日": "2026-01-01",
                        "取得事由": "期初"}),
           row(M4_H, **{"持分キー": "SH-2", "部屋キー": "U-102",
                        "所有者キー": "PA-OWN2", "持分分子": 1,
                        "持分分母": 2, "効力開始日": "2026-01-01",
                        "取得事由": "期初"})],
})
walk_to_approved(shares_job)
st, body = execute(shares_job)
check("FIXF-00 setup: complete share group for U-102 posts", st == 200
      and job_status(shares_job) == "POSTED", f"{st} {detail_of(body)}")

# ---------------------------------------------------------------------
# F-04 (early, while every in-flight plan keeps the gate closed):
# settlements/generate is the symmetric control (403 E-GATE-CLOSED on
# both baseline and candidate); management-fees/generate must refuse
# in the same form. On the baseline it returns 200 (the defect).
# ---------------------------------------------------------------------
st, body = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": 0, "period_month": "2027-06-01"})
check("FIXF-01 F-04 control: settlements/generate is refused with "
      "403 E-GATE-CLOSED while the gate is closed",
      st == 403 and "E-GATE-CLOSED" in detail_of(body),
      f"{st} {detail_of(body)}")
st, body = finance.call("POST", f"{G103}/management-fees/generate", {
    "period_month": "2027-06-01"})
check("FIXF-02 F-04: management-fees/generate is refused with "
      "403 E-GATE-CLOSED while the gate is closed (symmetric with "
      "settlements/generate)",
      st == 403 and "E-GATE-CLOSED" in detail_of(body),
      f"{st} {detail_of(body)}")
st, body = d_gate_check("management_fee_generate")
check("FIXF-03 F-04: the gate matrix resolves management_fee_generate "
      "as a DENY entry (not E-GATE-AMBIGUOUS) while the gate is closed",
      st == 403 and "E-GATE-CLOSED" in detail_of(body)
      and "E-GATE-AMBIGUOUS" not in detail_of(body),
      f"{st} {detail_of(body)}")

# ---------------------------------------------------------------------
# Positive plan P: the RUN-002 shape.
#   MASTER scope MGMT_CONTRACT REQUIRED [MC-OK, MC-GATE, MC-HELD]:
#     MC-OK   lands (registry root),
#     MC-GATE hard-gate rejected at validation (E-SHARE-GATE recorded),
#     MC-HELD held with a recorded reason (destination unregistered).
#   OPENING scopes: a first job fails POST_FAILED (HELD row in a
#   declared job, E-OPENING-NONCANDIDATE), a successor job with the
#   same categories posts and RECONCILES.
# ---------------------------------------------------------------------
P_CUTOFF, P_OPEN = "2027-05-31", "2027-06-01"
acct_p = f"FXF{TAG[:4]}-P"
d_mk_account(acct_p, "7300011")
plan_p = d_mk_plan(
    f"PF-P-{TAG}",
    {"MGMT_CONTRACT": {"status": "REQUIRED",
                       "identity_keys": ["MC-OK", "MC-GATE", "MC-HELD"]},
     "OPENING_BALANCE": {"status": "REQUIRED", "identity_keys": [acct_p]},
     "UNALLOCATED_PAYMENT": {"status": "REQUIRED",
                             "identity_keys": ["PAY-1", "PAY-2"]}},
    P_CUTOFF, P_OPEN)
check("FIXF-04 setup: positive plan approved IN_PROGRESS",
      plan_p > 0 and plan_status(plan_p) == "IN_PROGRESS",
      f"plan={plan_p} status={plan_status(plan_p)}")

jm_ok, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-OK", "MC-OK")],
    "M5U": [M5U_H, m5u_row("CU-OK", "MC-OK", "U-101")],
}, plan_id=plan_p)
walk_to_approved(jm_ok)
st, body = execute(jm_ok)
check("FIXF-05 setup: MC-OK lands in plan P (registry root)",
      st == 200 and job_status(jm_ok) == "POSTED"
      and sql1("SELECT COUNT(*) FROM master_source_registry "
               "WHERE tenant_id=1 AND target_entity_id IS NOT NULL "
               f"AND source_identity_key='{SYSTEM}:{NS}:MGMT_CONTRACT:MC-OK'"
               ) == "1",
      f"{st} {detail_of(body)} job={job_status(jm_ok)}")

jm_gate, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-GATE", "MC-GATE")],
    "M5U": [M5U_H, m5u_row("CU-G", "MC-GATE", "U-102")],
}, plan_id=plan_p)
check("FIXF-06 setup: MC-GATE is REJECTED at validation with the "
      "E-SHARE-GATE reason recorded (RUN-002 MC-045/046 shape)",
      row_of(jm_gate, "M5", "MC-GATE") == "REJECTED:0"
      and "E-SHARE-GATE" in (errors_of(jm_gate, "MC-GATE") or ""),
      f"{row_of(jm_gate, 'M5', 'MC-GATE')} / {errors_of(jm_gate, 'MC-GATE')}")

jm_held, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-HELD", "MC-HELD",
                        **{"送金目的地バージョン": 99})],
    "M5U": [M5U_H, m5u_row("CU-H", "MC-HELD", "U-101")],
}, plan_id=plan_p)
check("FIXF-07 setup: MC-HELD stays HELD with a recorded reason",
      row_of(jm_held, "M5", "MC-HELD") == "HELD:0"
      and bool(errors_of(jm_held, "MC-HELD")),
      f"{row_of(jm_held, 'M5', 'MC-HELD')} / {errors_of(jm_held, 'MC-HELD')}")

# -- OPENING: failed job, then a reconciled successor ------------------
DECLARED_P = {"count": 3, "amount": 1500000,
              "counts": {"OPENING_BALANCE": 1, "UNALLOCATED_PAYMENT": 2},
              "amounts": {"OPENING_BALANCE": 1000000,
                          "UNALLOCATED_PAYMENT": 500000}}


def f2_row(key, acct, amount, contract=None):
    values = {"入金キー": key, "入金日": "2027-05-20", "支払人名義": "PAYER",
              "金額": amount, "保管口座キー": acct, "銀行明細参照": "STMT-1",
              "証拠ファイルID": 1}
    if contract is not None:
        values["帰属契约キー"] = contract
    return row(F2_H, **values)


def opening_on_p(pay_rows):
    job_id = mk_job("OPENING", plan_p, cutoff_date=P_CUTOFF,
                    first_open_month=P_OPEN, declared_totals=DECLARED_P)
    upload(manager, job_id, "import.xlsx", make_xlsx({
        "F1": [F1_H, f1(acct_p, 1000000)],
        "F2": [F2_H] + pay_rows}))
    declare(job_id, (("MC-1", "ITEMS_DECLARED"),))
    walk_to_approved(job_id)
    return job_id


job_fail = opening_on_p([f2_row("PAY-1", acct_p, 400000),
                         f2_row("PAY-2", acct_p, 100000,
                                contract="MC-GHOST")])
st, body = execute(job_fail)
check("FIXF-08 setup: first OPENING job of plan P fails POST_FAILED "
      "(HELD row in a declared job, zero landing)",
      st == 409 and "E-OPENING-NONCANDIDATE" in detail_of(body)
      and job_status(job_fail) == "POST_FAILED",
      f"{st} {detail_of(body)} job={job_status(job_fail)}")

job_succ = opening_on_p([f2_row("PAY-1", acct_p, 400000),
                         f2_row("PAY-2", acct_p, 100000)])
st, body = execute(job_succ)
check("FIXF-09 setup: successor OPENING job posts",
      st == 200 and job_status(job_succ) == "POSTED",
      f"{st} {detail_of(body)} job={job_status(job_succ)}")
st, body = d_reconcile(job_succ)
rep_id = (body.get("report") or {}).get("id", -1)
st, body = d_confirm(job_succ, rep_id, exec_c)
check("FIXF-10 setup: successor job RECONCILED (third-party confirm)",
      st == 200 and job_status(job_succ) == "RECONCILED",
      f"{st} {detail_of(body)} job={job_status(job_succ)}")

# Mid-state: everything except c7/c9 now holds for plan P. c4 must be
# satisfied by landed + reasoned terminal dispositions; c5 must no
# longer count the superseded POST_FAILED job as awaiting.
st, body = d_gate(plan_p)
conds = conds_of(body)
check("FIXF-11 F-01: c4_master_landed holds with a hard-gate-rejected "
      "row and a reason-recorded HELD row in the MASTER scope "
      "(terminal dispositions count, distinct from landing)",
      st == 200 and (conds.get("c4_master_landed") or {}).get("ok") is True,
      f"{st} {conds.get('c4_master_landed')}")
check("FIXF-12 F-02: c5_opening_reconciled holds although a POST_FAILED "
      "job exists, because its successor RECONCILED",
      st == 200
      and (conds.get("c5_opening_reconciled") or {}).get("ok") is True
      and str(job_fail) not in str(
          (conds.get("c5_opening_reconciled") or {}).get("detail", "")),
      f"{st} {conds.get('c5_opening_reconciled')}")

for key in ("cutover_state:management_fee", "cutover_state:expenses",
            "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, "
         "updated_at) "
         f"VALUES ('{key}', '\"ACTIVATED\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\"ACTIVATED\"'")
st, body = exec_c.call("POST", f"{G106}/plans/{plan_p}/transition",
                       {"to_status": "READY_FOR_FIRST_MONTH"})
check("FIXF-13 positive: plan P READY transition succeeds",
      st == 200 and plan_status(plan_p) == "READY_FOR_FIRST_MONTH",
      f"{st} {detail_of(body)} status={plan_status(plan_p)}")
st, body = d_gate(plan_p)
conds = conds_of(body)
check("FIXF-14 positive: gate open=True for the RUN-002 shape "
      "(rejected + HELD master rows, failed-then-reconciled opening)",
      st == 200 and body.get("open") is True
      and (conds.get("c4_master_landed") or {}).get("ok") is True
      and (conds.get("c5_opening_reconciled") or {}).get("ok") is True,
      f"{st} open={body.get('open')} conds={conds}")
st, body = d_gate_check("management_fee_generate", plan_p)
check("FIXF-15 F-04 positive: management_fee_generate is allowed "
      "once the gate is open",
      st == 200 and body.get("allowed") is True,
      f"{st} {detail_of(body)}")

# ---------------------------------------------------------------------
# Negative N1 (F-01 fail-closed invariant): staged rows created
# directly through the staging-row API carry NO recorded reason --
# a HELD row and a REJECTED row with zero import_errors must NOT
# count as disposed, so c4 stays false.
# ---------------------------------------------------------------------
plan_n1 = d_mk_plan(
    f"PF-N1-{TAG}",
    {"MGMT_CONTRACT": {"status": "REQUIRED",
                       "identity_keys": ["MC-N1H", "MC-N1R"]}},
    "2027-07-31", "2027-08-01")
jm_n1 = mk_job("MASTER", plan_n1)
for row_no, (key, status) in enumerate(
        (("MC-N1H", "HELD"), ("MC-N1R", "REJECTED")), start=1):
    st, body = manager.call(
        "POST", f"{G106}/jobs/{jm_n1}/staging-rows", {
            "file_seq": 1, "sheet_kind": "M5", "row_no": row_no,
            "source_record_key": key, "object_category": "MGMT_CONTRACT",
            "raw_payload": {"contract_key": key},
            "normalized_payload": {"contract_key": key},
            "candidate_flag": 0, "row_status": status})
    check(f"FIXF-16 setup: unrecorded {status} row {key} staged via API",
          st == 201, f"{st} {detail_of(body)}")
check("FIXF-17 setup: the N1 rows carry no recorded reason at all",
      sql1("SELECT COUNT(*) FROM import_errors "
           f"WHERE job_id={jm_n1}") == "0",
      sql1("SELECT COUNT(*) FROM import_errors "
           f"WHERE job_id={jm_n1}"))
st, body = d_gate(plan_n1)
conds = conds_of(body)
check("FIXF-18 F-01 negative: unrecorded HELD / REJECTED rows do NOT "
      "count as disposed -- c4 stays false and the gate stays closed",
      st == 200 and body.get("open") is False
      and (conds.get("c4_master_landed") or {}).get("ok") is False,
      f"{st} open={body.get('open')} c4={conds.get('c4_master_landed')}")

# ---------------------------------------------------------------------
# Negative N2 (F-02 fail-closed invariant): a POST_FAILED job with
# no successor and no closure record keeps blocking c5.
# ---------------------------------------------------------------------
acct_n2 = f"FXF{TAG[:4]}-N2"
d_mk_account(acct_n2, "7300012")
plan_n2 = d_mk_plan(
    f"PF-N2-{TAG}",
    {"OPENING_BALANCE": {"status": "REQUIRED", "identity_keys": [acct_n2]},
     "UNALLOCATED_PAYMENT": {"status": "REQUIRED",
                             "identity_keys": ["PAY-1", "PAY-2"]}},
    "2027-09-30", "2027-10-01")
job_n2 = mk_job("OPENING", plan_n2, cutoff_date="2027-09-30",
                first_open_month="2027-10-01", declared_totals=DECLARED_P)
upload(manager, job_n2, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(acct_n2, 1000000)],
    "F2": [F2_H, f2_row("PAY-1", acct_n2, 400000),
           f2_row("PAY-2", acct_n2, 100000, contract="MC-GHOST")]}))
declare(job_n2, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_n2)
st, body = execute(job_n2)
check("FIXF-19 setup: N2 OPENING job fails POST_FAILED with no "
      "successor and no closure record",
      st == 409 and job_status(job_n2) == "POST_FAILED",
      f"{st} {detail_of(body)} job={job_status(job_n2)}")
st, body = d_gate(plan_n2)
conds = conds_of(body)
check("FIXF-20 F-02 negative: the orphan POST_FAILED job keeps "
      "blocking -- c5 false, the job is listed as awaiting "
      "reconciliation, and the gate stays closed",
      st == 200 and body.get("open") is False
      and (conds.get("c5_opening_reconciled") or {}).get("ok") is False
      and str(job_n2) in str(
          (conds.get("c5_opening_reconciled") or {}).get("detail", "")),
      f"{st} open={body.get('open')} c5={conds.get('c5_opening_reconciled')}")

# restore cutover domain states touched by this suite
sql1("DELETE FROM system_configs WHERE config_key IN "
     "('cutover_state:management_fee','cutover_state:expenses',"
     "'cutover_state:remittance')")

h.finish()
