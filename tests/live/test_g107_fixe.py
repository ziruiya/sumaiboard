"""G1-07 FIX-E live suite (plan transition gate, F-X2-7).

Header/helpers are the B5 shared header verbatim (plan/job/opening
fixture builders); the FIX-E scenario at the end of this file is the
batch original. Checks carry the FIXE- prefix.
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
# FIX-E scenario (F-X2-7): plan READY_FOR_FIRST_MONTH transition gate.
# Helpers are the B5 module-D helpers, reused verbatim in spirit:
# d_mk_plan / d_mk_account / d_gate / d_gate_check / d_reconcile /
# d_confirm / d_opening_on (defined below, same shapes as b5part_d).
# =====================================================================

d_exec2, d_exec2_id = h.ex02_client()
register_template()


def d_mk_plan(code, scopes, cutoff, first_open, approve=True):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "FIXE KK",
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
        "bank_account_holder": "FIXE",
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


def plan_status(plan_id):
    return sql1("SELECT status FROM onboarding_plans "
                f"WHERE id={plan_id}")


def transition_plan_to(plan_id, to_status):
    return exec_c.call("POST", f"{G106}/plans/{plan_id}/transition",
                       {"to_status": to_status})


# ---------------------------------------------------------------------
# Negative case: the X2 reproduction shape. A plan that satisfies
# nothing beyond approval (no opening job at all, no cutover
# activation) was flipped to READY_FOR_FIRST_MONTH with HTTP 200 in
# X2 stage10. The transition must now be refused with the gate form
# and the plan state must not move.
# ---------------------------------------------------------------------
neg_plan = d_mk_plan(
    f"PFE-N-{TAG}",
    {"OPENING_BALANCE": {"status": "REQUIRED",
                         "identity_keys": [f"FXEN-{TAG}"]}},
    "2027-02-28", "2027-03-01")
check("FIXE-01 setup: negative plan is approved IN_PROGRESS",
      neg_plan > 0 and plan_status(neg_plan) == "IN_PROGRESS",
      f"plan={neg_plan} status={plan_status(neg_plan)}")

st, body = transition_plan_to(neg_plan, "READY_FOR_FIRST_MONTH")
check("FIXE-02 negative: READY transition refused with E-GATE-CLOSED "
      "when the gate conjunction is unmet (X2 stage10 shape)",
      st == 403 and "E-GATE-CLOSED" in detail_of(body),
      f"{st} {detail_of(body)}")
check("FIXE-03 negative: plan status unchanged after refusal",
      plan_status(neg_plan) == "IN_PROGRESS",
      f"status={plan_status(neg_plan)}")

st, body = d_gate_check("first_settlement_generate", neg_plan)
check("FIXE-04 control: operational gate re-evaluation still closed "
      "for the same plan (business gate untouched)",
      st == 403 and "E-GATE-CLOSED" in detail_of(body),
      f"{st} {detail_of(body)}")

st, body = d_gate(neg_plan)
check("FIXE-05 control: gate evaluation reports open=False for the "
      "negative plan", st == 200 and body.get("open") is False,
      f"{st} {body.get('open')}")

st, body = transition_plan_to(neg_plan, "SUSPENDED")
check("FIXE-06 control: non-READY transitions are not gated "
      "(SUSPENDED still allowed)", st == 200
      and plan_status(neg_plan) == "SUSPENDED",
      f"{st} {detail_of(body)} status={plan_status(neg_plan)}")

# ---------------------------------------------------------------------
# Positive case: satisfy every gate condition first (opening job
# posted + reconciled + confirmed by a third party, no blocking
# items, cutover domains ACTIVATED, unique plan for its
# cutoff/first-open pair), then the READY transition must pass.
# ---------------------------------------------------------------------
pos_acct = f"FXEP-{TAG}"
d_mk_account(pos_acct, "7200011")
pos_plan = d_mk_plan(
    f"PFE-P-{TAG}",
    {"OPENING_BALANCE": {"status": "REQUIRED",
                         "identity_keys": [pos_acct]}},
    "2027-01-31", "2027-02-01")
check("FIXE-07 setup: positive plan is approved IN_PROGRESS",
      pos_plan > 0 and plan_status(pos_plan) == "IN_PROGRESS",
      f"plan={pos_plan} status={plan_status(pos_plan)}")

pos_job, st, body = d_opening_on(
    pos_plan, {"F1": [F1_H, f1(pos_acct, 50000)]},
    "2027-01-31", "2027-02-01")
check("FIXE-08 setup: opening job posts for the positive plan",
      st == 200 and job_status(pos_job) == "POSTED",
      f"{st} {detail_of(body)} job={job_status(pos_job)}")

# A separate mid-state plan for the c5 negative: its opening job is
# POSTED but not RECONCILED, so the conjunction is still unmet.
mid_acct = f"FXEM-{TAG}"
d_mk_account(mid_acct, "7200012")
mid_plan = d_mk_plan(
    f"PFE-M-{TAG}",
    {"OPENING_BALANCE": {"status": "REQUIRED",
                         "identity_keys": [mid_acct]}},
    "2027-03-31", "2027-04-01")
mid_job, m_st, m_body = d_opening_on(
    mid_plan, {"F1": [F1_H, f1(mid_acct, 30000)]},
    "2027-03-31", "2027-04-01")
check("FIXE-09a setup: mid plan opening job posts (not reconciled)",
      m_st == 200 and job_status(mid_job) == "POSTED",
      f"{m_st} {detail_of(m_body)} job={job_status(mid_job)}")
st, body = transition_plan_to(mid_plan, "READY_FOR_FIRST_MONTH")
check("FIXE-09 negative-2: READY transition still refused while the "
      "opening job is POSTED but not RECONCILED (c5 unmet)",
      st == 403 and "E-GATE-CLOSED" in detail_of(body)
      and plan_status(mid_plan) == "IN_PROGRESS",
      f"{st} {detail_of(body)} status={plan_status(mid_plan)}")

st, body = d_reconcile(pos_job)
rep_id = (body.get("report") or {}).get("id", -1)
st, body = d_confirm(pos_job, rep_id, exec_c)
check("FIXE-10 setup: opening job reconciled and confirmed by a "
      "third party", st == 200 and job_status(pos_job) == "RECONCILED",
      f"{st} {detail_of(body)} job={job_status(pos_job)}")

for key in ("cutover_state:management_fee", "cutover_state:expenses",
            "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, "
         "updated_at) "
         f"VALUES ('{key}', '\"ACTIVATED\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\"ACTIVATED\"'")

st, body = d_gate(pos_plan)
conds = body.get("conditions") or {}
check("FIXE-11 setup: gate evaluation (with candidate READY state "
      "excluded, c7 only) -- all non-state conditions hold",
      st == 200 and all((c or {}).get("ok") for name, c in conds.items()
                        if name != "c7_plan_state"),
      f"{st} {conds}")

st, body = transition_plan_to(pos_plan, "READY_FOR_FIRST_MONTH")
check("FIXE-12 positive: READY transition succeeds once the gate "
      "conjunction is satisfied", st == 200
      and plan_status(pos_plan) == "READY_FOR_FIRST_MONTH",
      f"{st} {detail_of(body)} status={plan_status(pos_plan)}")

st, body = d_gate(pos_plan)
check("FIXE-13 positive: gate now reports open=True on the READY plan",
      st == 200 and body.get("open") is True,
      f"{st} {body.get('open')}")

st, body = d_gate_check("first_settlement_generate", pos_plan)
check("FIXE-14 positive: operational gate check allows "
      "first_settlement_generate on the READY plan",
      st == 200 and body.get("allowed") is True,
      f"{st} {detail_of(body)}")

# restore cutover domain states touched by this suite
sql1("DELETE FROM system_configs WHERE config_key IN "
     "('cutover_state:management_fee','cutover_state:expenses',"
     "'cutover_state:remittance')")

h.finish()
