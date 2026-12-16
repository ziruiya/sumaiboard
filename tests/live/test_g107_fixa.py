"""G1-07 FIX-A live suite (user-management completion batch).
Header/helpers reused from the B9 suite verbatim. Original docstring: G1-06 B9 live suite: owner portal, data-return export, manual /
support / incident notices, external audit anchoring (spec 14-17).

Assembled by the coordinator: this shared header plus the four module
fragments b9part_a/b/c/d (module A first). Header body is the B7
harness carried over unchanged (plan/job/opening fixture builders).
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
exec_c = h.demo(4)           # user 4, executive (demo login; FIX-A stack runs non-public demo mode)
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


# ---------------------------------------------------------------------
# H-3 / P3-F1 (G1-07 hygiene batch): upload-status log. Every fixture
# upload attempt is recorded (job, attempt no, HTTP status, staging
# rows landed) so a lost upload is visible in the suite log instead of
# surfacing later as an unexplained rows=0 assertion failure.
# ---------------------------------------------------------------------
UPLOAD_LOG = []


def _staging_rows(job_id):
    return _int(sql1("SELECT COUNT(*) FROM import_staging_rows "
                     f"WHERE job_id={job_id}"))


def upload_until_landed(client, job_id, filename, content,
                        max_attempts=4):
    """Upload with bounded retry until staging rows land.

    P3-F1: the sample profile write limiter (60 writes / 60 s per
    session, backend/main.py allow_write) can leave a job with zero
    staging rows inside a rate-limit window even though upload()'s
    own HTTP 429 re-login loop eventually returns 200 -- the upload
    that carried the file can be the one dropped, and the job then
    silently holds no rows. Retry with bounded backoff until rows
    are observable. T-14 stays in force: once rows ARE present the
    downstream assertions judge the product exactly as before; this
    helper only guarantees the fixture itself arrived.
    """
    status, body = None, None
    for attempt in range(1, max_attempts + 1):
        status, body = upload(client, job_id, filename, content)
        rows = _staging_rows(job_id)
        UPLOAD_LOG.append((job_id, attempt, status, rows))
        print(f"UPLOAD-STATUS job={job_id} attempt={attempt} "
              f"http={status} staging_rows={rows}")
        if rows > 0:
            break
        if attempt < max_attempts:
            time.sleep(15)
    return status, body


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
    status, body = upload_until_landed(manager, job_id, "import.xlsx",
                                       make_xlsx(sheets))
    return job_id, status, body


def opening_job(sheets, declarations=(("MC-1", "ITEMS_DECLARED"),),
                walk=True, do_execute=True):
    job_id = mk_job("OPENING", OPENING_PLAN)
    upload_until_landed(manager, job_id, "import.xlsx",
                        make_xlsx(sheets))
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




def mk_job_as(client, track="MASTER", plan_id=None, **extra):
    code = f"B9-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id or MASTER_PLAN,
        "track": track, "source_system": SYSTEM,
        "source_namespace": NS,
        "source_description": "b9 road B fixture",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
    }
    if track == "OPENING":
        payload["cutoff_date"] = CUTOFF
        payload["first_open_month"] = FIRST_OPEN
    payload.update(extra)
    status, body = client.call("POST", f"{G106}/jobs", payload)
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def execute_as(job_id, client):
    return client.call(
        "POST", f"{G106}/jobs/{job_id}/execute-posting", {})


def mk_account_as(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "B9B",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    acct_id = body.get("id", -1) if isinstance(body, dict) else -1
    if not isinstance(acct_id, int) or int(acct_id) <= 0:
        acct_id = _int(sql1(
            "SELECT id FROM fund_accounts WHERE tenant_id=1 "
            f"AND account_code='{esc(code)}'"))
    return int(acct_id)



# =====================================================================
# FIX-A body: user creation path (POST /api/accounts) and the three
# separation-of-duties routes it unlocks. Actors: exec_c = bootstrap
# administrator (user 4, executive, guest login); created users log in
# through the real password pipeline (initial password -> forced
# change -> FULL). Separation checks are asserted UNCHANGED.
# =====================================================================
G102 = "/api/rental/g102"
INIT_PW = "Fixa-Init-2026!x"
NEW_PW = "Fixa-New-2026!y"
SUF = TAG[-4:].upper()
FIN_CODE = f"FXF{SUF}"
EXE_CODE = f"FXE{SUF}"
MGR_CODE = f"FXM{SUF}"


def pw_login(code, password):
    client = h.Client()
    status, body = client.call("POST", "/api/auth/login",
                               {"employee_code": code, "password": password})
    return client, status, body


def create_user(code, role, client=None):
    return (client or exec_c).call("POST", "/api/accounts", {
        "employee_code": code, "display_name": f"FIXA {code}",
        "role": role, "initial_password": INIT_PW})


def activate(code):
    client, status, body = pw_login(code, INIT_PW)
    if status != 200:
        return client, status, body
    status, body = client.call("POST", "/api/auth/change-password", {
        "current_password": INIT_PW, "new_password": NEW_PW})
    return client, status, body


# -- creation contract -------------------------------------------------
st, body = create_user(FIN_CODE, "finance")
fin_id = _int(body.get("id")) if isinstance(body, dict) else -1
fin_row = sql1("SELECT CONCAT(role, '|', account_status, '|', must_change_password) "
           f"FROM users WHERE id={fin_id}")
check("FIXA-01 admin creates an hq_finance user (role finance) via POST /api/accounts",
      st == 201 and fin_id > 0 and fin_row == "finance|ACTIVE|1",
      f"{st} {body} row={fin_row}")
audit_n = _int(sql1("SELECT COUNT(*) FROM audit_events WHERE action='account.created' "
                    f"AND object_id={fin_id}"))
check("FIXA-02 user creation is written to the audit chain (account.created)",
      audit_n >= 1, f"audit_events={audit_n}")

st, body = create_user(FIN_CODE, "finance")
check("FIXA-03 duplicate employee_code refused 409",
      st == 409, f"{st} {body}")

st, body = create_user(f"FXW{SUF}", "finance", client=None)
# weak password form: use a dedicated payload
st2, body2 = exec_c.call("POST", "/api/accounts", {
    "employee_code": f"FXW{SUF}", "display_name": "weak", "role": "finance",
    "initial_password": "weak"})
check("FIXA-04 initial password must satisfy the existing password policy (422)",
      st2 == 422, f"{st2} {body2}")

st, body = exec_c.call("POST", "/api/accounts", {
    "employee_code": f"FXR{SUF}", "display_name": "bad role", "role": "superuser",
    "initial_password": INIT_PW})
check("FIXA-05 role outside the existing account-management set refused 422",
      st == 422, f"{st} {body}")

st, body = create_user(f"FXN{SUF}", "finance", client=manager)
check("FIXA-06 non-administrator (manager) cannot create users (403)",
      st == 403, f"{st} {body}")

st, body = create_user(EXE_CODE, "executive")
exe_id = _int(body.get("id")) if isinstance(body, dict) else -1
check("FIXA-07 admin creates a second executive user",
      st == 201 and exe_id > 0, f"{st} {body}")
st, body = create_user(MGR_CODE, "store_manager", client=None)
mgr_new_id = _int(body.get("id")) if isinstance(body, dict) else -1
check("FIXA-08 store-bound role without store_id refused 422 (existing transfer form)",
      st == 422, f"{st} {body}")

# -- first-login pipeline for created users ----------------------------
fin_client, st, body = pw_login(FIN_CODE, INIT_PW)
check("FIXA-09 created user can log in with the initial password (stage gate holds)",
      st == 200, f"{st} {body}")
st, body = fin_client.call("GET", f"{G103}/fund-accounts")
check("FIXA-10 before the forced password change, business APIs stay closed (403)",
      st == 403, f"{st}")
fin_client, st, body = activate(FIN_CODE)
st2, body2 = fin_client.call("GET", f"{G103}/fund-accounts")
check("FIXA-11 after the forced password change the created finance user reaches FULL",
      st == 200 and st2 == 200, f"change={st} fund-accounts={st2}")
exe_client, st, body = activate(EXE_CODE)
check("FIXA-12 created executive completes the first-login pipeline",
      st == 200, f"{st} {body}")

# -- base master fixtures (parties/building/unit) ----------------------
register_template()
_base = mk_job_as(exec_c)
upload_until_landed(manager, _base, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BFX", "物件コード": "BFX",
        "物件名": "FIXA Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"}) for k in
        ("P9-OWN", "P9-PRI", "P9-PAY", "P9-TEN", "P9-GUA")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "UFX-101", "物件キー": "BFX", "部屋番号": "101",
        "所有者キー": "P9-OWN", "募集賃料": 80000})],
}))
walk_to_approved(_base)
st, body = execute_as(_base, manager)
check("FIXA-13 setup: base master job posts",
      st == 200 and job_status(_base) == "POSTED", f"{st} {detail_of(body)}")

# -- (1) destination confirm by another user ---------------------------
pay_party = _int(party_id("P9-PAY"))
st, dest = fin_client.call("POST", f"{G102}/remittance-destinations", {
    "payee_party_id": pay_party, "bank_code": "0030", "branch_code": "030",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "FIXA Payee", "effective_from": "2026-11-01"})
dest_id = _int(dest.get("id")) if isinstance(dest, dict) else -1
dest_ver = _int(dest.get("version")) if isinstance(dest, dict) else -1
check("FIXA-14 created finance user registers a remittance destination (PENDING)",
      st == 201 and dest_id > 0
      and sql1(f"SELECT status FROM remittance_destinations WHERE id={dest_id}")
      == "PENDING_CONFIRMATION", f"{st} {dest}")
st, body = fin_client.call("POST", f"{G102}/remittance-destinations/{dest_id}/confirm",
                           {"version": dest_ver})
check("FIXA-15 SEPARATION UNCHANGED: the registrar cannot confirm their own destination",
      st in (403, 422)
      and sql1(f"SELECT status FROM remittance_destinations WHERE id={dest_id}")
      == "PENDING_CONFIRMATION", f"{st} {body}")
st, body = exe_client.call("POST", f"{G102}/remittance-destinations/{dest_id}/confirm",
                           {"version": dest_ver})
check("FIXA-16 destination confirmed by the created executive (other user) -> ACTIVE",
      st == 200
      and sql1(f"SELECT CONCAT(status, '|', confirmed_by) FROM remittance_destinations "
               f"WHERE id={dest_id}") == f"ACTIVE|{exe_id}",
      f"{st} {body}")

# -- (1b) management contract placement progresses ---------------------
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FPFX-{TAG}', 'FIXA plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL, 'ACTIVE')""")
_cjob = mk_job_as(manager)
upload_until_landed(manager, _cjob, "import.xlsx", make_xlsx({
    "M5": [M5_H, m5_row("MC-FX", "MC-FX", **{
        "所有者キー": "P9-OWN", "精算主体キー": "P9-PRI",
        "送金先当事者キー": "P9-PAY", "料率プランコード": f"FPFX-{TAG}"})],
    "M5U": [M5U_H, m5u_row("CU-FX", "MC-FX", "UFX-101")],
    "M6": [M6_H, m6_row("L-FX", "L-FX", **{
        "部屋キー": "UFX-101", "借主キー": "P9-TEN", "保証人キー": "P9-GUA"})],
    "M6P": [M6P_H, m6p_row("LP-FX", "L-FX", "P9-TEN", "LESSEE"),
            m6p_row("LP-FXG", "L-FX", "P9-GUA", "GUARANTOR", **{"主担当": 0})],
}))
walk_to_approved(_cjob)
st, body = execute_as(_cjob, manager)
mc_n = _int(sql1("SELECT COUNT(*) FROM management_contracts WHERE tenant_id=1 "
                 "AND contract_code='MC-FX'"))
check("FIXA-17 with the destination confirmed, the management contract lands (not HELD)",
      st == 200 and job_status(_cjob) == "POSTED" and mc_n == 1,
      f"{st} {detail_of(body)} mc={mc_n} errors={errors_of(_cjob)}")

# -- (2) opening correction / batch reverse by another user ------------
def opening_job_as(client, acct_code, amount):
    mk_account_as(acct_code, "33333" + str(abs(hash(acct_code)) % 90 + 10))
    job = mk_job_as(client, track="OPENING", plan_id=OPENING_PLAN)
    upload_until_landed(manager, job, "import.xlsx", make_xlsx({
        "F1": [F1_H, f1(acct_code, amount)]}))
    declare(job, (("MC-1", "ITEMS_DECLARED"),))
    walk_to_approved(job)
    st, body = execute_as(job, manager)
    return job, st, body


job_r, st, body = opening_job_as(exec_c, f"FR-{TAG}", 50000)
batch_r = _int(batch_of(job_r))
st, body = manager.call("POST", f"{G106}/jobs/{job_r}/reconcile", {})
rep_id = _int(((body.get("report") or {}).get("id", -1))) if isinstance(body, dict) else -1
st, body = exec_c.call("POST", f"{G106}/jobs/{job_r}/reconcile/confirm",
                       {"report_id": rep_id})
check("FIXA-18 SEPARATION UNCHANGED: job registrar cannot confirm own reconciliation (403)",
      st == 403 and "E-RECONCILER-QUALIFICATION" in detail_of(body),
      f"{st} {detail_of(body)}")
st, body = exe_client.call("POST", f"{G106}/jobs/{job_r}/reconcile/confirm",
                           {"report_id": rep_id})
check("FIXA-19 reconciliation confirmed by the created executive (other user)",
      st == 200 and job_status(job_r) == "RECONCILED",
      f"{st} {detail_of(body)} job={job_status(job_r)}")

job_c, st, body = opening_job_as(exec_c, f"FC-{TAG}", 50000)
batch_c = _int(batch_of(job_c))
root_c = _int(sql1("SELECT id FROM migration_batch_items WHERE tenant_id=1 "
                   f"AND item_role='ROOT' AND batch_id={batch_c}"))
st, body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": batch_c, "root_item_id": root_c, "corrected_amount": 60000,
    "reason": "fixa self probe"})
check("FIXA-20 SEPARATION UNCHANGED: registrar self-correction refused 409 E-CORRECTION-APPROVER",
      st == 409 and "E-CORRECTION-APPROVER" in detail_of(body),
      f"{st} {detail_of(body)}")
st, body = exe_client.call("POST", f"{G106}/opening-corrections", {
    "batch_id": batch_c, "root_item_id": root_c, "corrected_amount": 60000,
    "reason": "fixa correction"})
check("FIXA-21 opening correction approved by the created executive (other user)",
      st == 200, f"{st} {detail_of(body)}")

job_v, st, body = opening_job_as(exec_c, f"FV-{TAG}", 50000)
batch_v = _int(batch_of(job_v))
st, body = exec_c.call("POST", f"{G106}/opening-batches/{batch_v}/reverse",
                       {"reason": "fixa self probe"})
check("FIXA-22 SEPARATION UNCHANGED: registrar self-reversal refused 409 E-REVERSAL-APPROVER",
      st == 409 and "E-REVERSAL-APPROVER" in detail_of(body),
      f"{st} {detail_of(body)}")
st, body = exe_client.call("POST", f"{G106}/opening-batches/{batch_v}/reverse",
                           {"reason": "fixa reversal"})
check("FIXA-23 batch reversal approved by the created executive (other user)",
      st == 200 and sql1(f"SELECT status FROM migration_batches WHERE id={batch_v}")
      == "REVERSED", f"{st} {detail_of(body)}")

# -- (3) data-return export with the created hq_finance user -----------
sql1("""CREATE TABLE IF NOT EXISTS data_classification_registry (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  table_name VARCHAR(120) NOT NULL, classification VARCHAR(24) NOT NULL,
  excluded_fields JSON NULL, basis VARCHAR(500) NOT NULL,
  registered_by INT NOT NULL, approved_by INT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'PENDING', version INT NOT NULL,
  created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_classification_version (tenant_id, table_name, version),
  INDEX idx_classification_table (tenant_id, table_name, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
sql1("""CREATE TABLE IF NOT EXISTS export_packages (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  package_code VARCHAR(32) NOT NULL, requested_by INT NOT NULL,
  approved_by INT NULL, reason VARCHAR(500) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'REQUESTED',
  designated_downloader_id INT NULL, manifest_file_id INT NULL,
  archive_file_id INT NULL, snapshot_at DATETIME NULL,
  pinned_file_ids JSON NULL, expires_at DATETIME NULL,
  delivered_by INT NULL, delivered_at DATETIME NULL,
  execution_key VARCHAR(200) NULL, version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_export_package_code (tenant_id, package_code),
  INDEX idx_export_status (tenant_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
st, body = fin_client.call("POST", f"{G106}/export-classifications/seed", {})
reg_n = _int(sql1("SELECT COUNT(DISTINCT table_name) FROM data_classification_registry "
                  "WHERE tenant_id=1"))
check("FIXA-24 created hq_finance user can seed export classifications (F-X2-6 leg)",
      st == 201 and reg_n >= 250, f"{st} reg={reg_n}")
st, body = fin_client.call("POST", f"{G106}/export-classifications/bulk-approve", {})
check("FIXA-25 SEPARATION UNCHANGED: hq_finance cannot bulk-approve classifications (403)",
      st == 403, f"{st}")
st, body = exe_client.call("POST", f"{G106}/export-classifications/bulk-approve", {})
appr_n = _int(sql1("SELECT COUNT(*) FROM data_classification_registry "
                   "WHERE tenant_id=1 AND status='APPROVED'"))
check("FIXA-26 classifications bulk-approved by the created executive",
      st == 200 and appr_n >= 250, f"{st} approved={appr_n}")
st, body = fin_client.call("POST", f"{G106}/export-packages", {
    "package_code": f"FXA-{TAG}", "reason": "fixa data return",
    "designated_downloader_id": fin_id})
pkg_id = _int(body.get("id")) if isinstance(body, dict) else -1
check("FIXA-27 created hq_finance user can create an export package",
      st in (200, 201) and pkg_id > 0, f"{st} {body}")
st, body = exe_client.call("POST", f"{G106}/export-packages/{pkg_id}/approve", {})
check("FIXA-28 export package approved by the created executive (other user)",
      st == 200 and sql1(f"SELECT status FROM export_packages WHERE id={pkg_id}")
      == "APPROVED", f"{st} {detail_of(body)}")

print(f"SUMMARY PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")
sys.exit(1 if h.FAILURES else 0)
