"""G1-06 B8 live suite: owner portal, data-return export, manual /
support / incident notices, external audit anchoring (spec 14-17).

Assembled by the coordinator: this shared header plus the four module
fragments b8part_a/b/c/d (module A first). Header body is the B7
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
# B8 fragment A (module A: spec 14 owner portal -- enablement decision
# with evidence binding, continuing qualification / automatic
# suspension, invitation lifecycle, delivery semantics connection;
# v34 migration ownership; build brief section 4 road A).
# Closure conditions: C-B8-3, C-B8-4 (incl. (d) fictional end-to-end
# opening), C-B8-5, C-B8-6.
# All top-level names carry the a8_ prefix.
# =====================================================================
import hashlib
import http.cookiejar

A8_PORTAL = f"{G106}/portal"
A8_G104 = "/api/rental/g104"


def a8_ins(statement):
    sql1("SET FOREIGN_KEY_CHECKS=0; " + statement
         + "; SET FOREIGN_KEY_CHECKS=1")


def a8_user_client(code):
    """A session client for a fresh user cloned from user 4 (the
    ex02_client pattern from the shared harness)."""
    existing = sql1(
        f"SELECT id FROM users WHERE employee_code='{code}' LIMIT 1")
    if not existing:
        sql1(f"""INSERT INTO users (name, role, store_id, employee_code,
               display_name, password_hash, account_status,
               must_change_password)
               SELECT name, role, store_id, '{code}', display_name,
                      password_hash, 'ACTIVE', 0 FROM users
               WHERE id=4""")
    user_id = _int(sql1(
        f"SELECT id FROM users WHERE employee_code='{code}' LIMIT 1"))
    client = h.Client()

    def _issue():
        token = "a8tok" + uuid.uuid4().hex
        digest = hashlib.sha256(token.encode()).hexdigest()
        sql1(f"""INSERT INTO auth_sessions (id, user_id, token_hash,
               created_at, last_seen_at, expires_at, auth_stage,
               auth_epoch, policy_epoch)
               VALUES (UUID(), {user_id}, '{digest}',
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR),
                       'FULL', 1, 2)""")
        client.jar.clear()
        cookie = http.cookiejar.Cookie(
            version=0, name="mallboard_session", value=token, port=None,
            port_specified=False, domain="127.0.0.1",
            domain_specified=False, domain_initial_dot=False, path="/",
            path_specified=True, secure=False, expires=None, discard=True,
            comment=None, comment_url=None, rest={})
        client.jar.set_cookie(cookie)

    _issue()
    client._reauth = _issue
    return client, user_id


# ---------------------------------------------------------------------
# Fixtures: two fictional landlords, one fictional contract each, one
# fictional owner user (C-B8-4(d) fictional opening acceptance).
# ---------------------------------------------------------------------
A8_P1_CODE = f"A8P1-{TAG}"
A8_P2_CODE = f"A8P2-{TAG}"
a8_ins(f"""INSERT INTO parties (tenant_id, party_code, party_type,
         display_name, status, created_by, updated_by)
         VALUES (1, '{A8_P1_CODE}', 'INDIVIDUAL', 'A8 Fictional Owner 1',
                 'ACTIVE', 4, 4),
                (1, '{A8_P2_CODE}', 'INDIVIDUAL', 'A8 Fictional Owner 2',
                 'ACTIVE', 4, 4)""")
A8_P1 = _int(sql1(f"SELECT id FROM parties WHERE party_code='{A8_P1_CODE}'"))
A8_P2 = _int(sql1(f"SELECT id FROM parties WHERE party_code='{A8_P2_CODE}'"))
check("A8-FIX: fictional landlord parties exist", A8_P1 > 0 and A8_P2 > 0,
      f"{A8_P1} {A8_P2}")

A8_C1_CODE = f"A8C1-{TAG}"
A8_C2_CODE = f"A8C2-{TAG}"
a8_ins(f"""INSERT INTO management_contracts (tenant_id, contract_code,
         owner_party_id, principal_party_id, payee_party_id,
         acquisition_channel, accepted_date, start_date,
         assigned_user_id, fee_plan_id, fee_plan_version,
         fee_plan_snapshot, charge_rule_snapshot, settlement_cutoff_day,
         remittance_day, deposit_custodian, status, created_by, updated_by)
         VALUES (1, '{A8_C1_CODE}', {A8_P1}, {A8_P1}, {A8_P1}, 'DIRECT',
                 '2026-01-01', '2026-01-01', 2, 1, 1, '{{}}', '{{}}',
                 25, 10, 'COMPANY', 'ACTIVE', 4, 4),
                (1, '{A8_C2_CODE}', {A8_P2}, {A8_P2}, {A8_P2}, 'DIRECT',
                 '2026-01-01', '2026-01-01', 2, 1, 1, '{{}}', '{{}}',
                 25, 10, 'COMPANY', 'ACTIVE', 4, 4)""")
A8_C1 = _int(sql1(
    f"SELECT id FROM management_contracts WHERE contract_code='{A8_C1_CODE}'"))
A8_C2 = _int(sql1(
    f"SELECT id FROM management_contracts WHERE contract_code='{A8_C2_CODE}'"))
check("A8-FIX: fictional management contracts exist",
      A8_C1 > 0 and A8_C2 > 0, f"{A8_C1} {A8_C2}")

A8_EVID, _ = h.make_stored_file(f"a8-evid-{TAG}")
A8_OWNER, A8_OWNER_UID = a8_user_client(f"A8-OWN-{TAG}")


A8_FILE, _ = h.make_stored_file(f"a8-doc-{TAG}")
A8_PKG = hashlib.sha256(f"a8pkg-{TAG}".encode()).hexdigest()
a8_ins(f"""INSERT INTO document_instances (tenant_id, document_type,
         legal_class, legal_applicability, intake_kind,
         template_version_id, management_contract_id,
         recipient_party_id, subject_refs, business_root_key,
         content_snapshot, content_hash, package_hash, file_id,
         status, created_by, updated_by)
         VALUES (1, 'MANAGEMENT_REPORT', 'STATUTORY', 'APPLICABLE',
                 'NORMAL', 1, {A8_C1}, {A8_P1}, '{{}}',
                 'A8-ROOT-{TAG}', '{{}}', '{A8_PKG}', '{A8_PKG}',
                 {A8_FILE}, 'ISSUED', 4, 4)""")
A8_INST = _int(sql1("SELECT id FROM document_instances "
                    f"WHERE business_root_key='A8-ROOT-{TAG}'"))
a8_ins(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
         entity_id, link_role, visibility_class, linked_by, created_by,
         updated_by)
         VALUES (1, {A8_FILE}, 'MANAGEMENT_CONTRACT', {A8_C1},
                 'REPORT', 'OWNER_VISIBLE', 4, 4, 4)""")
A8_LINK = _int(sql1("SELECT id FROM file_links "
                    f"WHERE file_id={A8_FILE} "
                    "AND entity_type='MANAGEMENT_CONTRACT'"))
check("A8-FIX: fictional document instance + OWNER_VISIBLE link exist",
      A8_INST > 0 and A8_LINK > 0, f"{A8_INST} {A8_LINK}")


def a8_checklist():
    return [
        {"key": "auth_config", "evidence_file_id": A8_EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:00:00"},
        {"key": "visibility_classification", "evidence_file_id": A8_EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:05:00"},
        {"key": "delivery_path", "evidence_file_id": A8_EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:10:00"},
    ]


def a8_enablement(field):
    return sql1(f"SELECT {field} FROM portal_enablement "
                "WHERE tenant_id=1 AND row_kind='ENABLEMENT' LIMIT 1")


# ---------------------------------------------------------------------
# C-B8-3: enablement decision, evidence reference mandatory, evidence
# version binding (auth config hash / deployment_id / app version).
# ---------------------------------------------------------------------
a8_st, a8_body = exec_c.call("POST", f"{A8_PORTAL}/enablement/decide", {
    "decision": "ENABLED",
    "checklist": [{"key": "auth_config", "verified_by": 4,
                   "verified_at": "2026-11-30T10:00:00"}]})
check("A8-3a: ENABLED with an evidence-less checklist item is refused "
      "(E-PORTAL-EVIDENCE)", a8_st == 422
      and "E-PORTAL-EVIDENCE" in detail_of(a8_body),
      f"{a8_st} {a8_body}")

a8_st, a8_body = manager.call("POST", f"{A8_PORTAL}/enablement/decide", {
    "decision": "ENABLED", "checklist": a8_checklist()})
check("A8-3b: manager cannot decide enablement (executive only, INV-K)",
      a8_st == 403, f"{a8_st} {a8_body}")

a8_st, a8_body = exec_c.call("POST", f"{A8_PORTAL}/enablement/decide", {
    "decision": "ENABLED", "checklist": a8_checklist()})
check("A8-3c: executive ENABLED decision with full evidence succeeds",
      a8_st in (200, 201) and a8_body.get("decision") == "ENABLED",
      f"{a8_st} {a8_body}")
check("A8-3d: premise digests (3 digests + deployment + app version) "
      "are stored on the decision row",
      all(k in str(a8_body.get("premise_digests") or "")
          for k in ("auth_config_hash", "visibility_digest",
                    "destination_digest", "deployment_id",
                    "app_version")),
      f"{a8_body.get('premise_digests')}")
a8_items = a8_body.get("checklist") or []
check("A8-3e: every checklist item carries the bound version triple",
      len(a8_items) == 3 and all(
          item.get("bound_auth_config_hash")
          and item.get("bound_deployment_id")
          and item.get("bound_app_version") for item in a8_items),
      f"{a8_items}")

# ---------------------------------------------------------------------
# C-B8-5: invitation lifecycle (issue / chain / bind / revoke / expiry /
# succession hold / structural single active credential).
# ---------------------------------------------------------------------
a8_st, a8_body = manager.call("POST", f"{A8_PORTAL}/invitations", {
    "party_id": A8_P1, "contract_id": A8_C1})
check("A8-5a: manager issues an invitation for a current landlord",
      a8_st == 201 and a8_body.get("credential"), f"{a8_st} {a8_body}")
A8_INV1 = _int(a8_body.get("id"))
A8_CRED1 = a8_body.get("credential") or ""
a8_hash = sql1("SELECT credential_hash FROM portal_enablement "
               f"WHERE id={A8_INV1}")
check("A8-5b: only the credential hash is stored (plaintext never "
      "persisted)", a8_hash == hashlib.sha256(
          A8_CRED1.encode()).hexdigest() and A8_CRED1 not in a8_hash,
      a8_hash)

a8_st, a8_body2 = manager.call("POST", f"{A8_PORTAL}/invitations", {
    "party_id": A8_P1, "contract_id": A8_C1})
A8_INV2 = _int(a8_body2.get("id"))
A8_CRED2 = a8_body2.get("credential") or ""
a8_old = sql1("SELECT CONCAT(invitation_status, ':', "
              "COALESCE(active_key, 'NULL')) FROM portal_enablement "
              f"WHERE id={A8_INV1}")
a8_chain = sql1("SELECT COALESCE(previous_invitation_id, -1) "
                f"FROM portal_enablement WHERE id={A8_INV2}")
a8_active = sql1("SELECT COUNT(*) FROM portal_enablement "
                 "WHERE tenant_id=1 AND row_kind='INVITATION' "
                 f"AND party_id={A8_P1} AND active_key IS NOT NULL")
check("A8-5c: reissue revokes the old credential, chains "
      "previous_invitation_id, and keeps exactly one active credential",
      a8_st == 201 and a8_old.startswith("REVOKED")
      and _int(a8_chain) == A8_INV1 and a8_active == "1",
      f"{a8_old} chain={a8_chain} active={a8_active}")

a8_st, a8_body = A8_OWNER.call("POST", f"{A8_PORTAL}/invitations/bind", {
    "credential": "SB-PORTAL-WRONG-CREDENTIAL"})
check("A8-5d: binding with a wrong credential is refused",
      a8_st == 422 and "E-PORTAL-INVITATION" in detail_of(a8_body),
      f"{a8_st} {a8_body}")

a8_st, a8_body = A8_OWNER.call("POST", f"{A8_PORTAL}/invitations/bind", {
    "credential": A8_CRED2})
check("A8-5e: binding with the live credential creates an ACTIVE "
      "binding for the presenting user", a8_st == 201
      and a8_body.get("binding_status") == "ACTIVE"
      and _int(a8_body.get("bound_user_id")) == A8_OWNER_UID,
      f"{a8_st} {a8_body}")
A8_BIND1 = _int(a8_body.get("id"))
a8_inv2_status = sql1("SELECT invitation_status FROM portal_enablement "
                      f"WHERE id={A8_INV2}")
a8_owner_acct = sql1("SELECT party_id FROM owner_accounts "
                     f"WHERE user_id={A8_OWNER_UID}")
check("A8-5f: the consumed invitation is BOUND and owner_accounts is "
      "linked to the landlord party", a8_inv2_status == "BOUND"
      and _int(a8_owner_acct) == A8_P1,
      f"{a8_inv2_status} {a8_owner_acct}")

a8_st, a8_body = A8_OWNER.call("POST", f"{A8_PORTAL}/invitations/bind", {
    "credential": A8_CRED2})
check("A8-5g: a consumed credential cannot be reused (one-time)",
      a8_st == 422, f"{a8_st} {a8_body}")

a8_st, a8_body = manager.call("POST", f"{A8_PORTAL}/invitations", {
    "party_id": A8_P2, "contract_id": A8_C2})
A8_INV3 = _int(a8_body.get("id"))
A8_CRED3 = a8_body.get("credential") or ""
a8_st_r, _b = manager.call(
    "POST", f"{A8_PORTAL}/invitations/{A8_INV3}/revoke", {})
a8_st, a8_body = A8_OWNER.call("POST", f"{A8_PORTAL}/invitations/bind", {
    "credential": A8_CRED3})
check("A8-5h: a revoked credential cannot bind", a8_st_r == 200
      and a8_st == 422, f"revoke={a8_st_r} bind={a8_st} {a8_body}")

a8_st, a8_body = manager.call("POST", f"{A8_PORTAL}/invitations", {
    "party_id": A8_P2, "contract_id": A8_C2})
A8_INV4 = _int(a8_body.get("id"))
A8_CRED4 = a8_body.get("credential") or ""
sql1("UPDATE portal_enablement SET expires_at='2026-11-29 00:00:00' "
     f"WHERE id={A8_INV4}")
a8_st, a8_body = A8_OWNER.call("POST", f"{A8_PORTAL}/invitations/bind", {
    "credential": A8_CRED4})
a8_inv4_status = sql1("SELECT invitation_status FROM portal_enablement "
                      f"WHERE id={A8_INV4}")
check("A8-5i: an expired credential is refused and the invitation "
      "becomes EXPIRED", a8_st == 422
      and "E-PORTAL-INVITATION-EXPIRED" in detail_of(a8_body)
      and a8_inv4_status == "EXPIRED", f"{a8_st} {a8_body} {a8_inv4_status}")

a8_ins(f"""INSERT INTO succession_mappings (tenant_id, mapping_id,
         contract_id, predecessor_party_id, successor_party_id,
         basis_ref, status, created_by, updated_by)
         VALUES (1, 880001, {A8_C2}, {A8_P2}, NULL, 'A8-FIXTURE',
                 'PENDING_SUCCESSOR', 4, 4)""")
a8_st, a8_body = manager.call("POST", f"{A8_PORTAL}/invitations", {
    "party_id": A8_P2, "contract_id": A8_C2})
check("A8-5j: issuance is held while the landlord identity is in "
      "unconfirmed succession (E-PORTAL-SUCCESSION)", a8_st == 422
      and "E-PORTAL-SUCCESSION" in detail_of(a8_body),
      f"{a8_st} {a8_body}")

# ---------------------------------------------------------------------
# C-B8-4(d): fictional opening end-to-end -- view and download with a
# delivery-attempt registration (C-B8-6(a) read through the 04 side).
# ---------------------------------------------------------------------
a8_st, a8_body = A8_OWNER.call("GET", f"{A8_PORTAL}/parties/{A8_P1}")
check("A8-4d-1: bound landlord can view the portal scope after the "
      "fictional opening", a8_st == 200
      and _int(a8_body.get("party_id")) == A8_P1, f"{a8_st} {a8_body}")

a8_before = _int(sql1("SELECT COUNT(*) FROM document_deliveries "
                      f"WHERE tenant_id=1 AND instance_id={A8_INST}"))
a8_st, a8_body = A8_OWNER.call(
    "GET", f"{A8_PORTAL}/files/{A8_LINK}/download")
a8_after = _int(sql1("SELECT COUNT(*) FROM document_deliveries "
                     f"WHERE tenant_id=1 AND instance_id={A8_INST}"))
check("A8-4d-2: portal download succeeds and registers exactly one "
      "delivery attempt in document_deliveries", a8_st == 200
      and a8_after == a8_before + 1
      and _int(a8_body.get("delivery_id")) > 0,
      f"{a8_st} {a8_body} {a8_before}->{a8_after}")
A8_DELIV = _int(a8_body.get("delivery_id"))

a8_st, a8_body = manager.call(
    "GET", f"{A8_G104}/instances/{A8_INST}/delivery-status")
a8_attempts = a8_body.get("attempts") or []
a8_mine = [a for a in a8_attempts if _int(a.get("id")) == A8_DELIV]
check("A8-6a: the 04-side evaluation reads the portal attempt as NOT "
      "completed (conditions unmet, never recorded as delivered)",
      a8_st == 200 and len(a8_mine) == 1
      and a8_mine[0].get("completed") is False
      and a8_body.get("delivered") is False,
      f"{a8_st} {a8_mine}")

# ---------------------------------------------------------------------
# C-B8-4(a)(b)(c): premise collapse -> same-transaction suspension of
# the landlord scope; existing sessions refused at the next request;
# manual DISABLED release does not clear a suspension; only the
# section 14.1 re-evaluation restores access.
# ---------------------------------------------------------------------
sql1("UPDATE system_configs SET value_json='14' "
     "WHERE config_key='auth.password_min_length'")
a8_st, a8_body = A8_OWNER.call("GET", f"{A8_PORTAL}/parties/{A8_P1}")
a8_bind_state = sql1("SELECT COALESCE(decision, 'NULL') "
                     f"FROM portal_enablement WHERE id={A8_BIND1}")
check("A8-4a: after an auth-config change the existing session's next "
      "portal request is refused and the scope is SUSPENDED in the "
      "same transaction", a8_st == 403
      and "E-PORTAL" in detail_of(a8_body)
      and a8_bind_state == "SUSPENDED",
      f"{a8_st} {a8_body} binding={a8_bind_state}")
check("A8-4b: the suspension is landlord-scoped -- the tenant "
      "enablement decision row itself stays ENABLED",
      a8_enablement("decision") == "ENABLED",
      a8_enablement("decision"))
a8_st, a8_body = A8_OWNER.call(
    "GET", f"{A8_PORTAL}/files/{A8_LINK}/download")
check("A8-4a2: downloads are equally refused while suspended",
      a8_st == 403, f"{a8_st} {a8_body}")

a8_st, _b = exec_c.call("POST", f"{A8_PORTAL}/enablement/disable", {})
a8_st2, a8_body = exec_c.call("POST", f"{A8_PORTAL}/enablement/decide", {
    "decision": "ENABLED", "checklist": a8_checklist()})
a8_st3, a8_body3 = A8_OWNER.call("GET", f"{A8_PORTAL}/parties/{A8_P1}")
check("A8-4c: manual DISABLED release alone does NOT clear a "
      "suspension (distinct recovery paths)", a8_st == 200
      and a8_st2 in (200, 201) and a8_st3 == 403,
      f"disable={a8_st} decide={a8_st2} view={a8_st3} {a8_body3}")

a8_st, a8_body = exec_c.call(
    "POST", f"{A8_PORTAL}/enablement/reevaluate",
    {"checklist": a8_checklist()})
a8_st2, a8_body2 = A8_OWNER.call("GET", f"{A8_PORTAL}/parties/{A8_P1}")
a8_bind_state = sql1("SELECT COALESCE(decision, 'NULL') "
                     f"FROM portal_enablement WHERE id={A8_BIND1}")
check("A8-4c2: the section 14.1 re-evaluation (checklist re-run) "
      "restores the suspended scope", a8_st in (200, 201)
      and a8_st2 == 200 and a8_bind_state == "NULL",
      f"reeval={a8_st} view={a8_st2} binding={a8_bind_state}")

# ---------------------------------------------------------------------
# C-B8-6(b): paper delivery recording -- bulk stops at MAILED;
# DELIVERED is individual-only and requires evidence.
# ---------------------------------------------------------------------
a8_st, a8_body = manager.call(
    "POST", f"{A8_PORTAL}/paper-deliveries/bulk",
    {"instance_ids": [A8_INST], "target_status": "MAILED"})
a8_mailed = sql1("SELECT COUNT(*) FROM delivery_events e "
                 "JOIN document_deliveries d ON d.id=e.delivery_id "
                 f"WHERE d.instance_id={A8_INST} "
                 "AND d.method='PAPER_MAIL' "
                 "AND e.event_type='DISPATCHED'")
check("A8-6b1: bulk paper recording up to MAILED is accepted and "
      "recorded as DISPATCHED events", a8_st == 201
      and _int(a8_mailed) >= 1, f"{a8_st} {a8_body} mailed={a8_mailed}")

a8_st, a8_body = manager.call(
    "POST", f"{A8_PORTAL}/paper-deliveries/bulk",
    {"instance_ids": [A8_INST], "target_status": "DELIVERED"})
check("A8-6b2: bulk transition to DELIVERED is refused "
      "(E-PORTAL-PAPER-BULK)", a8_st == 422
      and "E-PORTAL-PAPER-BULK" in detail_of(a8_body),
      f"{a8_st} {a8_body}")

a8_st, a8_body = manager.call(
    "POST", f"{A8_PORTAL}/paper-deliveries/individual",
    {"instance_id": A8_INST, "target_status": "DELIVERED"})
check("A8-6b3: individual DELIVERED without evidence is refused "
      "(E-PORTAL-PAPER-EVIDENCE)", a8_st == 422
      and "E-PORTAL-PAPER-EVIDENCE" in detail_of(a8_body),
      f"{a8_st} {a8_body}")

a8_st, a8_body = manager.call(
    "POST", f"{A8_PORTAL}/paper-deliveries/individual",
    {"instance_id": A8_INST, "target_status": "DELIVERED",
     "evidence_file_id": A8_EVID})
a8_deliv_ev = sql1("SELECT COUNT(*) FROM delivery_events e "
                   "JOIN document_deliveries d ON d.id=e.delivery_id "
                   f"WHERE d.instance_id={A8_INST} "
                   "AND e.event_type='DELIVERED_BASIS' "
                   f"AND e.evidence_file_id={A8_EVID}")
check("A8-6b4: individual DELIVERED with evidence is recorded with a "
      "DELIVERED_BASIS event bound to the evidence file",
      a8_st == 201 and _int(a8_deliv_ev) >= 1,
      f"{a8_st} {a8_body} ev={a8_deliv_ev}")

# =====================================================================
# B8 module B (spec section 15: data-return export) -- suite fragment.
import zipfile

# Scaffold: the two v34 tables owned by section 15 are applied here
# with the build brief section 3 canonical DDL verbatim (fixture only;
# the product migration is road A's).
# =====================================================================

sql1("""CREATE TABLE IF NOT EXISTS data_classification_registry (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  table_name VARCHAR(120) NOT NULL,
  classification VARCHAR(24) NOT NULL,
  excluded_fields JSON NULL,
  basis VARCHAR(500) NOT NULL,
  registered_by INT NOT NULL,
  approved_by INT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
  version INT NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_classification_version (tenant_id, table_name, version),
  INDEX idx_classification_table (tenant_id, table_name, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")

sql1("""CREATE TABLE IF NOT EXISTS export_packages (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  package_code VARCHAR(32) NOT NULL,
  requested_by INT NOT NULL,
  approved_by INT NULL,
  reason VARCHAR(500) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'REQUESTED',
  designated_downloader_id INT NULL,
  manifest_file_id INT NULL,
  archive_file_id INT NULL,
  snapshot_at DATETIME NULL,
  pinned_file_ids JSON NULL,
  expires_at DATETIME NULL,
  delivered_by INT NULL,
  delivered_at DATETIME NULL,
  execution_key VARCHAR(200) NULL,
  version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_export_package_code (tenant_id, package_code),
  INDEX idx_export_status (tenant_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")

B8B = f"{G106}"
PKG_SEQ = [0]


def b8_code(n):
    PKG_SEQ[0] += 1
    return f"B8B-{TAG}-{PKG_SEQ[0]:02d}-{n}"


def reg_row(table):
    raw = sql1(
        "SELECT CONCAT(id, ':', status, ':', version, ':', classification) "
        "FROM data_classification_registry WHERE tenant_id=1 "
        f"AND table_name='{esc(table)}' AND status='APPROVED' "
        "ORDER BY version DESC LIMIT 1")
    return raw


def pkg_field(pkg_id, field):
    return sql1(f"SELECT {field} FROM export_packages WHERE id={int(pkg_id)}")


def mk_package(downloader=3, requester=None):
    code = b8_code("PKG")
    status, body = (requester or finance).call(
        "POST", f"{B8B}/export-packages",
        {"package_code": code, "reason": "data return fixture",
         "designated_downloader_id": downloader})
    return status, body


def approve_package(pkg_id):
    return exec_c.call("POST", f"{B8B}/export-packages/{pkg_id}/approve", {})


def generate_package(pkg_id, client=None):
    return (client or finance).call(
        "POST", f"{B8B}/export-packages/{pkg_id}/generate", {})


def step_up_sql(user_id):
    sql1(f"""UPDATE auth_sessions SET step_up_at =
           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
           WHERE user_id={int(user_id)} AND revoked_at IS NULL""")


def clear_step_up_sql(user_id):
    sql1(f"""UPDATE auth_sessions SET step_up_at=NULL
           WHERE user_id={int(user_id)} AND revoked_at IS NULL""")


def raw_download(client, pkg_id):
    req = urllib.request.Request(
        h.BASE + f"{B8B}/export-packages/{pkg_id}/download",
        data=b"{}", method="POST")
    req.add_header("X-Requested-With", "XMLHttpRequest")
    req.add_header("Origin", h.BASE)
    req.add_header("Content-Type", "application/json")
    try:
        with client.opener.open(req, timeout=h.HTTP_TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except Exception as exc:  # noqa: BLE001 - red-run resilience
        return 0, str(exc).encode()


# -- classification seed (C-B8-7) --------------------------------------
status, seed_body = finance.call(
    "POST", f"{B8B}/export-classifications/seed", {})
db_tables = _int(sql1(
    "SELECT COUNT(*) FROM information_schema.tables "
    "WHERE table_schema=DATABASE() AND table_type='BASE TABLE'"))
reg_rows = _int(sql1(
    "SELECT COUNT(DISTINCT table_name) FROM data_classification_registry "
    "WHERE tenant_id=1"))
check("B8B-01 seed registers every DB table",
      status == 201 and reg_rows == db_tables and db_tables >= 250,
      f"status={status} reg={reg_rows} db={db_tables} body={str(seed_body)[:160]}")

users_reg = sql1(
    "SELECT CONCAT(classification, '|', COALESCE(excluded_fields,'')) "
    "FROM data_classification_registry WHERE tenant_id=1 "
    "AND table_name='users' ORDER BY version DESC LIMIT 1")
check("B8B-02 users RETURNABLE with password_hash/totp_secret_enc excluded",
      "RETURNABLE" in users_reg and "password_hash" in users_reg
      and "totp_secret_enc" in users_reg, users_reg[:200])

sec_reg = sql1(
    "SELECT GROUP_CONCAT(CONCAT(table_name, '=', classification) "
    "ORDER BY table_name) FROM data_classification_registry "
    "WHERE tenant_id=1 AND table_name IN ('auth_sessions',"
    "'password_reset_tokens','user_recovery_codes','mfa_enrollments') "
    "AND version=1")
check("B8B-03 secret tables EXCLUDED_SECURITY in seed",
      sec_reg.count("EXCLUDED_SECURITY") == 4, sec_reg[:240])

pending_before = _int(sql1(
    "SELECT COUNT(*) FROM data_classification_registry "
    "WHERE tenant_id=1 AND status='PENDING'"))
check("B8B-04 seed rows start PENDING",
      status == 201 and pending_before >= 250, f"pending={pending_before}")

status, body = finance.call(
    "POST", f"{B8B}/export-classifications/bulk-approve", {})
check("B8B-05 finance cannot bulk-approve classifications (403)",
      status == 403, f"status={status}")

status, body = exec_c.call(
    "POST", f"{B8B}/export-classifications/bulk-approve", {})
approved_now = _int(sql1(
    "SELECT COUNT(*) FROM data_classification_registry "
    "WHERE tenant_id=1 AND status='APPROVED'"))
check("B8B-06 executive bulk-approve approves the seed",
      status == 200 and approved_now >= 250,
      f"status={status} approved={approved_now} body={str(body)[:120]}")

# -- classification registration guards --------------------------------
status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "buildings", "classification": "RETURNABLE"})
check("B8B-07 registration without basis refused E-CLASS-BASIS",
      status == 422 and "E-CLASS-BASIS" in detail_of(body),
      f"status={status} body={str(body)[:160]}")

status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "buildings", "classification": "RETURNABLE",
    "basis": "business data",
    "excluded_fields": [{"field": "building_code"}]})
check("B8B-08 excluded_field without its own basis refused E-CLASS-BASIS",
      status == 422 and "E-CLASS-BASIS" in detail_of(body),
      f"status={status} body={str(body)[:160]}")

status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "buildings", "classification": "EXCLUDED_SECURITY",
    "basis": "security"})
check("B8B-09 business-evidence table cannot be excluded on a generic basis",
      status == 422 and "E-CLASS-BASIS" in detail_of(body),
      f"status={status} body={str(body)[:160]}")

sql1("""INSERT INTO data_classification_registry
        (tenant_id, table_name, classification, excluded_fields, basis,
         registered_by, approved_by, status, version, created_at, updated_at)
        VALUES (1, 'stores', 'INTERNAL_ONLY', NULL,
                'self-registered fixture row for approver inequality',
                4, NULL, 'PENDING', 90, UTC_TIMESTAMP(), UTC_TIMESTAMP())""")
self_row = _int(sql1(
    "SELECT id FROM data_classification_registry WHERE tenant_id=1 "
    "AND table_name='stores' AND version=90"))
status, body = exec_c.call(
    "POST", f"{B8B}/export-classifications/{self_row}/approve", {})
check("B8B-10 approver must differ from registrar (E-CLASS-APPROVER)",
      status == 409 and "E-CLASS-APPROVER" in detail_of(body),
      f"status={status} body={str(body)[:160]}")
sql1(f"DELETE FROM data_classification_registry WHERE id={self_row}")

# versioning: a change creates a new version row; the old row is intact.
status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "stores", "classification": "INTERNAL_ONLY",
    "basis": "internal master fixture: store master is internal-only "
             "for this versioning check"})
new_row = body.get("id", -1) if isinstance(body, dict) else -1
new_ver = _int(sql1(
    f"SELECT version FROM data_classification_registry WHERE id={_int(new_row)}"))
status2, body2 = exec_c.call(
    "POST", f"{B8B}/export-classifications/{_int(new_row)}/approve", {})
latest = reg_row("stores")
v1_state = sql1(
    "SELECT CONCAT(status, ':', classification) FROM "
    "data_classification_registry WHERE tenant_id=1 AND table_name='stores' "
    "AND version=1")
check("B8B-11 change appends a new version row, old row untouched",
      status == 201 and status2 == 200 and new_ver >= 2
      and latest.endswith(":INTERNAL_ONLY")
      and v1_state == "APPROVED:RETURNABLE",
      f"new_ver={new_ver} latest={latest} v1={v1_state}")

status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "stores", "classification": "RETURNABLE",
    "basis": "business data: restore stores to RETURNABLE"})
restore_row = body.get("id", -1) if isinstance(body, dict) else -1
exec_c.call("POST",
            f"{B8B}/export-classifications/{_int(restore_row)}/approve", {})
check("B8B-12 stores restored to RETURNABLE via a further version",
      reg_row("stores").endswith(":RETURNABLE"), reg_row("stores"))

status, body = exec_c.call(
    "POST", f"{B8B}/export-classifications/{_int(restore_row)}/approve", {})
check("B8B-13 approving a non-PENDING row refused E-CLASS-STATE",
      status == 409 and "E-CLASS-STATE" in detail_of(body),
      f"status={status} body={str(body)[:160]}")

# -- package lifecycle --------------------------------------------------
status, body = manager.call("POST", f"{B8B}/export-packages", {
    "package_code": b8_code("BADROLE"), "reason": "x",
    "designated_downloader_id": 3})
check("B8B-14 package request is hq_finance only (manager 403)",
      status == 403, f"status={status}")

status, body = mk_package()
pkg1 = body.get("id", -1) if isinstance(body, dict) else -1
check("B8B-15 finance requests a package (REQUESTED)",
      status == 201 and pkg_field(pkg1, "status") == "REQUESTED",
      f"status={status} body={str(body)[:160]}")

status, body = generate_package(pkg1)
check("B8B-16 generate before approval refused E-EXPORT-TRANSITION",
      status == 409 and "E-EXPORT-TRANSITION" in detail_of(body),
      f"status={status} body={str(body)[:160]}")

status, body = finance.call(
    "POST", f"{B8B}/export-packages/{pkg1}/approve", {})
check("B8B-17 package approval is executive only (finance 403)",
      status == 403, f"status={status}")

sql1(f"""INSERT INTO export_packages
        (tenant_id, package_code, requested_by, reason, status,
         designated_downloader_id, version, created_at, updated_at)
        VALUES (1, '{esc(b8_code('SELF'))}', 4, 'self approval fixture',
                'REQUESTED', 3, 1, UTC_TIMESTAMP(), UTC_TIMESTAMP())""")
self_pkg = _int(sql1(
    "SELECT id FROM export_packages WHERE tenant_id=1 "
    "AND requested_by=4 ORDER BY id DESC LIMIT 1"))
status, body = approve_package(self_pkg)
check("B8B-18 package approver must differ from applicant "
      "(E-EXPORT-APPROVER)",
      status == 409 and "E-EXPORT-APPROVER" in detail_of(body),
      f"status={status} body={str(body)[:160]}")
sql1(f"DELETE FROM export_packages WHERE id={self_pkg}")

status, body = approve_package(pkg1)
check("B8B-19 executive approves the package",
      status == 200 and pkg_field(pkg1, "status") == "APPROVED",
      f"status={status} body={str(body)[:160]}")

# Evidence file fixture: a real stored file referenced from a
# RETURNABLE table via file_links RECORD_REF (entity IMPORT_JOB ->
# onboarding_import_jobs). (The section 21.2 FILE_ID column
# onboarding_plans.completion_report_file_id does not exist in the
# baseline schema, so the product enumeration skips it on its
# column-existence guard.)
ev_file_id, ev_digest = h.make_stored_file(
    tag="b8evidence", content=b"B8 evidence file body for export pin\n")
ev_job = mk_job("MASTER", MASTER_PLAN)
sql1(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
        entity_id, link_role, visibility_class, linked_by,
        created_by, updated_by)
        VALUES (1, {ev_file_id}, 'IMPORT_JOB', {_int(ev_job)},
                'EVIDENCE', 'INTERNAL', 4, 4, 4)""")

status, body = generate_package(pkg1)
gen = body if isinstance(body, dict) else {}
check("B8B-20 generation succeeds: GENERATED, archive+manifest stored, "
      "snapshot and pin recorded",
      status == 200 and pkg_field(pkg1, "status") == "GENERATED"
      and _int(pkg_field(pkg1, "archive_file_id")) > 0
      and _int(pkg_field(pkg1, "manifest_file_id")) > 0
      and pkg_field(pkg1, "snapshot_at") not in ("", "NULL")
      and str(ev_file_id) in (pkg_field(pkg1, "pinned_file_ids") or ""),
      f"status={status} body={str(body)[:240]}")
attempt = sql1(
    "SELECT CONCAT(status, ':', attempt_no) FROM job_executions "
    f"WHERE tenant_id=1 AND idempotency_key='export-package:{_int(pkg1)}' "
    "ORDER BY attempt_no DESC LIMIT 1")
check("B8B-21 generation recorded in job_executions (attempt SUCCEEDED)",
      attempt.startswith("SUCCEEDED"), attempt)

# Three-layer verification against the produced archive itself.
archive_id = _int(pkg_field(pkg1, "archive_file_id"))
_key, archive_bytes = (h.read_stored_file_bytes(archive_id)
                       if archive_id > 0 else (None, None))
manifest = {}
zip_names = []
users_header = ""
buildings_pks = set()
if archive_bytes:
    zf = zipfile.ZipFile(io.BytesIO(archive_bytes))
    zip_names = zf.namelist()
    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    if "tables/users.csv" in zip_names:
        users_csv = zf.read("tables/users.csv").decode("utf-8")
        users_header = users_csv.splitlines()[0] if users_csv else ""
    if "tables/buildings.csv" in zip_names:
        import csv as _csv
        rows = list(_csv.reader(io.StringIO(
            zf.read("tables/buildings.csv").decode("utf-8"))))
        if rows:
            id_idx = rows[0].index("id")
            buildings_pks = {r[id_idx] for r in rows[1:] if r}
db_buildings_pks = set(filter(None, sql1(
    "SELECT GROUP_CONCAT(id) FROM buildings WHERE tenant_id=1"
).split(","))) if sql1("SELECT COUNT(*) FROM buildings WHERE tenant_id=1") != "0" else set()
manifest_tables = {t["table"] for t in manifest.get("tables", [])}
returnable_tables = set(filter(None, sql1(
    "SET SESSION group_concat_max_len=100000; "
    "SELECT GROUP_CONCAT(table_name) FROM (SELECT table_name FROM "
    "data_classification_registry r WHERE tenant_id=1 AND status='APPROVED' "
    "AND classification='RETURNABLE' AND version=(SELECT MAX(version) FROM "
    "data_classification_registry r2 WHERE r2.tenant_id=1 AND "
    "r2.table_name=r.table_name AND r2.status='APPROVED')) x").split(",")))
returnable_tables.discard("NULL")
check("B8B-22 table layer: every RETURNABLE table is in the manifest",
      bool(manifest) and returnable_tables <= manifest_tables,
      f"missing={sorted(returnable_tables - manifest_tables)[:8]}")
check("B8B-23 row layer: buildings CSV primary-key set equals the DB set; "
      "users CSV omits password_hash",
      buildings_pks == db_buildings_pks
      and "password_hash" not in users_header
      and "totp_secret_enc" not in users_header,
      f"csv={sorted(buildings_pks)[:6]} db={sorted(db_buildings_pks)[:6]} "
      f"hdr={users_header[:120]}")
manifest_files = {f["file_id"]: f for f in manifest.get("files", [])}
ev_entry = manifest_files.get(ev_file_id, {})
check("B8B-24 file layer: pinned evidence file in manifest with matching "
      "size and SHA-256",
      ev_entry.get("sha256") == ev_digest
      and ev_entry.get("size_bytes") == len(
          b"B8 evidence file body for export pin\n"),
      f"entry={ev_entry}")

# -- IM-E11 / C-B8-1: one missing evidence file blocks delivery --------
status, body = mk_package()
pkg2 = body.get("id", -1) if isinstance(body, dict) else -1
approve_package(pkg2)
ev_key = sql1(f"SELECT storage_key FROM stored_files WHERE id={ev_file_id}")
h.delete_stored_file_physical(ev_key)
status, body = generate_package(pkg2)
check("B8B-25 IM-E11: missing evidence file body blocks generation at "
      "the file layer (FAILED, E-EXPORT-FILE-INTEGRITY, pin released)",
      status == 422 and "E-EXPORT-FILE-INTEGRITY" in detail_of(body)
      and pkg_field(pkg2, "status") == "FAILED"
      and (pkg_field(pkg2, "pinned_file_ids") or "[]") in ("[]", ""),
      f"status={status} body={str(body)[:200]} "
      f"pkg={pkg_field(pkg2, 'status')}/{pkg_field(pkg2, 'pinned_file_ids')}")
h.write_stored_file_physical(
    ev_key, b"B8 evidence file body for export pin\n")
status, body = generate_package(pkg2)
check("B8B-26 after restoring the file, regeneration passes all layers",
      status == 200 and pkg_field(pkg2, "status") == "GENERATED",
      f"status={status} body={str(body)[:200]}")

# -- reverse check: unclassified table blocks generation (C-B8-7(a)) ---
sql1("CREATE TABLE IF NOT EXISTS b8_probe_unclassified "
     "(id BIGINT PRIMARY KEY, note VARCHAR(40))")
status, body = mk_package()
pkg3 = body.get("id", -1) if isinstance(body, dict) else -1
approve_package(pkg3)
status, body = generate_package(pkg3)
attempt3 = sql1(
    "SELECT CONCAT(status, ':', COALESCE(error_detail,'')) "
    "FROM job_executions WHERE tenant_id=1 "
    f"AND idempotency_key='export-package:{_int(pkg3)}' "
    "ORDER BY attempt_no DESC LIMIT 1")
check("B8B-27 unclassified table blocks generation with E-UNCLASSIFIED; "
      "package does not advance, attempt recorded FAILED",
      status == 409 and "E-UNCLASSIFIED" in detail_of(body)
      and pkg_field(pkg3, "status") == "APPROVED"
      and attempt3.startswith("FAILED")
      and "E-UNCLASSIFIED" in attempt3,
      f"status={status} body={str(body)[:200]} attempt={attempt3[:120]}")
status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "b8_probe_unclassified", "classification": "RETURNABLE",
    "basis": "business data: probe table classified after the block"})
probe_row = body.get("id", -1) if isinstance(body, dict) else -1
exec_c.call("POST",
            f"{B8B}/export-classifications/{_int(probe_row)}/approve", {})
status, body = generate_package(pkg3)
check("B8B-28 generation succeeds once the probe table is classified",
      status == 200 and pkg_field(pkg3, "status") == "GENERATED",
      f"status={status} body={str(body)[:200]}")
sql1("DROP TABLE IF EXISTS b8_probe_unclassified")
sql1("DELETE FROM data_classification_registry "
     "WHERE table_name='b8_probe_unclassified'")

# -- download authorisation (C-B8-9) ------------------------------------
status, raw = raw_download(exec_c, pkg2)
check("B8B-29 download by a non-designated user refused "
      "E-EXPORT-DOWNLOADER",
      status == 403 and b"E-EXPORT-DOWNLOADER" in raw,
      f"status={status} raw={raw[:160]}")

clear_step_up_sql(3)
status, raw = raw_download(finance, pkg2)
check("B8B-30 download without step-up refused E-EXPORT-STEPUP",
      status == 403 and b"E-EXPORT-STEPUP" in raw,
      f"status={status} raw={raw[:160]}")

step_up_sql(3)
status, raw = raw_download(finance, pkg2)
is_zip = raw[:2] == b"PK"
check("B8B-31 designated downloader with step-up downloads the archive; "
      "package DELIVERED with delivery record",
      status == 200 and is_zip
      and pkg_field(pkg2, "status") == "DELIVERED"
      and pkg_field(pkg2, "delivered_by") == "3"
      and pkg_field(pkg2, "delivered_at") not in ("", "NULL"),
      f"status={status} zip={is_zip} pkg={pkg_field(pkg2, 'status')}")

step_up_sql(3)
status, raw = raw_download(finance, pkg2)
check("B8B-32 a DELIVERED package cannot be downloaded again "
      "(E-EXPORT-TRANSITION)",
      status == 409 and b"E-EXPORT-TRANSITION" in raw,
      f"status={status} raw={raw[:160]}")

# expiry: generated package whose deadline has passed.
status, body = mk_package()
pkg5 = body.get("id", -1) if isinstance(body, dict) else -1
approve_package(pkg5)
generate_package(pkg5)
sql1(f"UPDATE export_packages SET expires_at = '2026-01-01 00:00:00' "
     f"WHERE id={_int(pkg5)}")
step_up_sql(3)
status, raw = raw_download(finance, pkg5)
check("B8B-33 expired package: download refused E-EXPORT-EXPIRED, status "
      "EXPIRED, pin released",
      status == 409 and b"E-EXPORT-EXPIRED" in raw
      and pkg_field(pkg5, "status") == "EXPIRED"
      and (pkg_field(pkg5, "pinned_file_ids") or "[]") in ("[]", ""),
      f"status={status} raw={raw[:160]} pkg={pkg_field(pkg5, 'status')}")

# qualification re-verification at download time.
status, body = mk_package()
pkg6 = body.get("id", -1) if isinstance(body, dict) else -1
approve_package(pkg6)
generate_package(pkg6)
orig_role3 = sql1("SELECT role FROM users WHERE id=3")
sql1("UPDATE users SET role='advisor' WHERE id=3")
step_up_sql(3)
status, raw = raw_download(finance, pkg6)
check("B8B-34 download re-verifies the downloader's standing "
      "(E-EXPORT-QUALIFICATION)",
      status == 403 and b"E-EXPORT-QUALIFICATION" in raw,
      f"status={status} raw={raw[:160]}")
sql1(f"UPDATE users SET role='{esc(orig_role3)}' WHERE id=3")

# cancellation state machine.
status, body = mk_package()
pkg7 = body.get("id", -1) if isinstance(body, dict) else -1
status, body = finance.call(
    "POST", f"{B8B}/export-packages/{pkg7}/cancel", {})
first_cancel = status == 200 and pkg_field(pkg7, "status") == "CANCELLED"
status, body = finance.call(
    "POST", f"{B8B}/export-packages/{pkg7}/cancel", {})
check("B8B-35 REQUESTED package cancels; a second cancel is refused "
      "E-EXPORT-TRANSITION",
      first_cancel and status == 409
      and "E-EXPORT-TRANSITION" in detail_of(body),
      f"status={status} body={str(body)[:160]}")

# -- classification change invalidates live packages (C-B8-7) ----------
check_pkg_status_before = pkg_field(pkg1, "status")
status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "stores", "classification": "INTERNAL_ONLY",
    "basis": "internal master fixture: invalidation check change"})
chg_row = body.get("id", -1) if isinstance(body, dict) else -1
exec_c.call("POST",
            f"{B8B}/export-classifications/{_int(chg_row)}/approve", {})
check("B8B-36 classification change approval INVALIDATES the GENERATED "
      "package and releases its pin; DELIVERED history is untouched",
      check_pkg_status_before == "GENERATED"
      and pkg_field(pkg1, "status") == "INVALIDATED"
      and (pkg_field(pkg1, "pinned_file_ids") or "[]") in ("[]", "")
      and pkg_field(pkg2, "status") == "DELIVERED"
      and pkg_field(pkg2, "delivered_by") == "3",
      f"pkg1={pkg_field(pkg1, 'status')} pkg2={pkg_field(pkg2, 'status')}")
status, body = finance.call("POST", f"{B8B}/export-classifications", {
    "table_name": "stores", "classification": "RETURNABLE",
    "basis": "business data: restore stores to RETURNABLE"})
rest_row = body.get("id", -1) if isinstance(body, dict) else -1
exec_c.call("POST",
            f"{B8B}/export-classifications/{_int(rest_row)}/approve", {})
# B8 module C fragment (spec 16): bundled manual distribution, support
# tickets, incident notices. Scaffold: the v34 DDL for the three
# module-C tables is applied verbatim from the build brief section 3
# as a suite fixture only (the product migration is owned by road A).

import hashlib
import os
import subprocess
import urllib.parse

DDL_C = """
CREATE TABLE IF NOT EXISTS support_tickets (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  ticket_code VARCHAR(32) NOT NULL,
  category VARCHAR(24) NOT NULL,
  title VARCHAR(200) NOT NULL,
  body TEXT NOT NULL,
  related_refs JSON NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
  assignee INT NULL,
  customer_visibility VARCHAR(16) NOT NULL DEFAULT 'ALL',
  internal_note TEXT NULL,
  created_by INT NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_ticket_code (tenant_id, ticket_code),
  INDEX idx_ticket_status (tenant_id, status, assignee)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS support_ticket_replies (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  ticket_id BIGINT NOT NULL,
  speaker_user_id INT NOT NULL,
  speaker_role VARCHAR(40) NOT NULL,
  body TEXT NOT NULL,
  attachment_file_id INT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_reply_ticket (ticket_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS incident_notices (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  notice_key VARCHAR(64) NOT NULL,
  title VARCHAR(200) NOT NULL,
  body TEXT NOT NULL,
  severity VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL,
  effective_from DATETIME NULL,
  effective_to DATETIME NULL,
  visible_scope VARCHAR(24) NOT NULL,
  visible_tenants JSON NULL,
  source VARCHAR(16) NOT NULL,
  signature VARCHAR(512) NULL,
  supersedes_id BIGINT NULL,
  created_by INT NULL,
  created_at DATETIME NOT NULL,
  INDEX idx_notice_key (tenant_id, notice_key, id),
  INDEX idx_notice_display (tenant_id, source, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

try:
    h.sql(DDL_C)
except Exception as exc:  # noqa: BLE001
    print(f"SCAFFOLD-WARN {exc}")

MANUAL_ROOT = "/root/build/g106-b8/mod-c/repo/docs/manual"
STUB = "/root/build/g106-b8/vendor-stub/make_package.py"


def local_bytes(version, name):
    try:
        with open(os.path.join(MANUAL_ROOT, version, name), "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def manual_get(version, name, client=None):
    q = urllib.parse.urlencode({"version": version, "name": name})
    return (client or manager).call("GET", f"{G106}/manual/content?{q}")


def stub_package(spec, mode="valid"):
    proc = subprocess.run(
        ["python3", STUB, "make", "--mode", mode,
         "--spec", json.dumps(spec)],
        capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"stub failed: {proc.stderr[:300]}")
    return json.loads(proc.stdout)


# -- scaffold presence -----------------------------------------------------
tbl = sql1("SELECT COUNT(*) FROM information_schema.TABLES "
           "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
           "('support_tickets','support_ticket_replies','incident_notices')")
check("C-scaffold-tables", _int(tbl) == 3, f"tables={tbl}")

# -- C-B8-10 manual ---------------------------------------------------------
st, body = manager.call("GET", f"{G106}/manual")
check("C10-manual-list", st == 200 and body.get("current_version") == "v3.5.0"
      and "v3.5.0" in (body.get("versions") or [])
      and "v3.4.0" in (body.get("versions") or []), f"{st} {body}")

st, body = manual_get("v3.5.0", "index.md")
raw = local_bytes("v3.5.0", "index.md")
check("C10-manual-index-bytes", st == 200
      and body.get("content") == raw.decode("utf-8")
      and body.get("sha256") == hashlib.sha256(raw).hexdigest(),
      f"{st}")

st, body = manual_get("v3.5.0", "04-reversal-and-correction.md")
raw = local_bytes("v3.5.0", "04-reversal-and-correction.md")
check("C10-manual-section-bytes", st == 200
      and body.get("content") == raw.decode("utf-8")
      and body.get("sha256") == hashlib.sha256(raw).hexdigest(), f"{st}")

st, body = manual_get("v3.4.0", "index.md")
raw34 = local_bytes("v3.4.0", "index.md")
check("C10-manual-old-version", st == 200
      and body.get("content") == raw34.decode("utf-8"), f"{st}")

st, body = manual_get("v9.9.9", "index.md")
check("C10-manual-unknown-version", st == 404
      and "E-MANUAL-VERSION" in detail_of(body), f"{st} {body}")

st, body = manual_get("v3.5.0", "../CURRENT")
check("C10-manual-traversal-rejected", st in (404, 422)
      and "E-MANUAL" in detail_of(body), f"{st} {body}")

# required-content markers must be served by the distribution endpoint
REQUIRED_MARKERS = [
    ("index lists reversal section", "v3.5.0", "index.md", "04-reversal-and-correction"),
    ("reversal procedure", "v3.5.0", "04-reversal-and-correction.md", "整批衝銷の手順"),
    ("reversal impossible + formal correction", "v3.5.0",
     "04-reversal-and-correction.md", "衝銷できない場面と正式更正"),
    ("registration revocation", "v3.5.0", "04-reversal-and-correction.md", "登記撤銷"),
    ("qualification suspension 10.5", "v3.5.0",
     "05-qualification-suspension.md", "資格停止"),
    ("remittance UNKNOWN", "v3.5.0", "06-remittance-unknown.md", "UNKNOWN"),
    ("anchor alert response", "v3.5.0", "07-anchor-alerts-and-limits.md", "锚定告警"),
    ("anchor detection limit anchored interval", "v3.5.0",
     "07-anchor-alerts-and-limits.md", "已锚定区間"),
    ("anchor unanchored tail", "v3.5.0", "07-anchor-alerts-and-limits.md", "未锚定尾部"),
    ("anchor exposure window", "v3.5.0", "07-anchor-alerts-and-limits.md", "露出窓"),
    ("bank file exactly-once limit", "v3.5.0", "08-inherent-limitations.md",
     "exactly-once"),
    ("reconciliation not absolute", "v3.5.0", "08-inherent-limitations.md",
     "絶対に正しい"),
    ("invoice number not tax proof", "v3.5.0", "08-inherent-limitations.md",
     "税務資格の証明"),
    ("no legal compliance certification", "v3.5.0",
     "08-inherent-limitations.md", "法令符合性認証"),
    ("error code appendix pointer", "v3.5.0", "09-error-codes.md", "エラーコード附録"),
    ("import edition section mapping", "v3.5.0", "01-introduction-import.md",
     "§3"),
]
for label, ver, name, marker in REQUIRED_MARKERS:
    st, body = manual_get(ver, name)
    check(f"C10-required-{label}", st == 200
          and marker in str(body.get("content") or ""), f"{st} {name}")

# -- C-B8-11 support tickets -------------------------------------------------
job_id = mk_job("MASTER", MASTER_PLAN)
check("C11-fixture-job", _int(job_id) > 0, f"job={job_id}")

code1 = f"TK-{TAG}-1"
st, body = manager.call("POST", f"{G106}/support-tickets", {
    "ticket_code": code1, "category": "OPERATION",
    "title": "導入手順の確認", "body": "取込画面の手順を確認したい",
    "related_refs": [{"ref_type": "JOB", "ref_id": job_id}]})
ticket_id = body.get("id", -1) if isinstance(body, dict) else -1
refs = body.get("related_refs") or []
check("C11-create-with-verified-ref", st == 201 and _int(ticket_id) > 0
      and body.get("status") == "OPEN" and len(refs) == 1
      and refs[0].get("exists") is True and refs[0].get("label"),
      f"{st} {body}")

st, body = manager.call("POST", f"{G106}/support-tickets", {
    "ticket_code": f"TK-{TAG}-BADREF", "category": "DATA",
    "title": "x", "body": "y",
    "related_refs": [{"ref_type": "JOB", "ref_id": 99999999}]})
check("C11-nonexistent-ref-rejected", st == 422
      and "E-TICKET-REF" in detail_of(body), f"{st} {body}")
row = sql1(f"SELECT COUNT(*) FROM support_tickets WHERE ticket_code='TK-{TAG}-BADREF'")
check("C11-nonexistent-ref-no-row", _int(row) == 0, f"rows={row}")

st, body = manager.call("POST", f"{G106}/support-tickets", {
    "ticket_code": f"TK-{TAG}-BADCAT", "category": "WRONG",
    "title": "x", "body": "y"})
check("C11-invalid-category", st == 422
      and "E-TICKET-INPUT" in detail_of(body), f"{st} {body}")

st, body = manager.call("GET", f"{G106}/support-tickets/unassigned")
ids = [r.get("id") for r in (body or [])] if isinstance(body, list) else []
check("C11-unassigned-listed-for-sla", st == 200
      and _int(ticket_id) in [_int(i) for i in ids], f"{st}")

st, body = exec_c.call("POST", f"{G106}/support-tickets/{ticket_id}/transition",
                       {"to_status": "ANSWERED"})
check("C11-skip-transition-rejected", st == 409
      and "E-TICKET-TRANSITION" in detail_of(body), f"{st} {body}")

st, body = exec_c.call("POST", f"{G106}/support-tickets/{ticket_id}/assign",
                       {"assignee": 3})
check("C11-assign", st == 200 and body.get("assignee") == 3, f"{st} {body}")

st, body = manager.call("GET", f"{G106}/support-tickets/unassigned")
ids = [r.get("id") for r in (body or [])] if isinstance(body, list) else []
check("C11-assigned-leaves-unassigned", st == 200
      and _int(ticket_id) not in [_int(i) for i in ids], f"{st}")

NOTE_SECRET = f"internal-secret-{TAG}"
st, body = exec_c.call(
    "POST", f"{G106}/support-tickets/{ticket_id}/internal-note",
    {"internal_note": NOTE_SECRET})
check("C11-internal-note-set", st == 200, f"{st} {body}")

st, body = manager.call("GET", f"{G106}/support-tickets/{ticket_id}")
check("C11-internal-view-has-note", st == 200
      and body.get("internal_note") == NOTE_SECRET, f"{st}")

st, body = manager.call("GET", f"{G106}/support-tickets/{ticket_id}/customer")
blob = json.dumps(body, ensure_ascii=False)
check("C11-customer-view-never-internal-note", st == 200
      and "internal_note" not in blob and NOTE_SECRET not in blob
      and body.get("body"), f"{st}")

# attachment fixture: a stored file whose bytes live in the app volume
ATT_KEY = f"g106-support/{TAG}.txt"
ATT_TEXT = f"attachment-evidence-{TAG}"
subprocess.run(
    ["docker", "exec", h.APP_CONTAINER, "sh", "-c",
     f"mkdir -p /app/attachments/g106-support && "
     f"printf %s '{ATT_TEXT}' > /app/attachments/{ATT_KEY}"],
    capture_output=True, text=True, timeout=60)
att_sha = hashlib.sha256(ATT_TEXT.encode()).hexdigest()
sql1("INSERT INTO stored_files (tenant_id, storage_key, original_name, "
     "mime_type, size_bytes, sha256, uploaded_by, status, created_by, "
     "updated_by, created_at, updated_at) VALUES (1, '" + ATT_KEY + "', "
     "'evidence.txt', 'text/plain', " + str(len(ATT_TEXT)) + ", '" + att_sha +
     "', 2, 'ACTIVE', 2, 2, NOW(), NOW())")
att_id = _int(sql1(f"SELECT id FROM stored_files WHERE storage_key='{ATT_KEY}'"))
check("C11-attachment-fixture", att_id > 0, f"att={att_id}")

for target in ("IN_PROGRESS",):
    st, body = exec_c.call(
        "POST", f"{G106}/support-tickets/{ticket_id}/transition",
        {"to_status": target})
check("C11-transition-in-progress", st == 200
      and body.get("status") == "IN_PROGRESS", f"{st} {body}")

st, body = exec_c.call("POST", f"{G106}/support-tickets/{ticket_id}/replies",
                       {"body": "対応を開始しました",
                        "attachment_file_id": att_id})
reply_id = body.get("id", -1) if isinstance(body, dict) else -1
check("C11-reply-with-attachment", st == 201 and _int(reply_id) > 0
      and body.get("attachment_file_id") == att_id, f"{st} {body}")

st, body = manager.call(
    "GET", f"{G106}/support-tickets/{ticket_id}/replies/{reply_id}/attachment")
import base64 as _b64
got = ""
if isinstance(body, dict) and body.get("content_base64"):
    got = _b64.b64decode(body["content_base64"]).decode("utf-8", "replace")
check("C11-attachment-via-authorised-route", st == 200 and got == ATT_TEXT
      and body.get("sha256") == att_sha, f"{st} {body}")

st, body = manager.call(
    "GET", f"{G106}/support-tickets/99999999/replies/{reply_id}/attachment")
check("C11-attachment-cross-ticket-denied", st == 404, f"{st}")

for target in ("ANSWERED", "CLOSED"):
    st, body = exec_c.call(
        "POST", f"{G106}/support-tickets/{ticket_id}/transition",
        {"to_status": target})
check("C11-transition-to-closed", st == 200
      and body.get("status") == "CLOSED", f"{st} {body}")

st, body = manager.call("POST", f"{G106}/support-tickets/{ticket_id}/replies",
                        {"body": "closed ticket reply"})
check("C11-reply-on-closed-rejected", st == 409
      and "E-TICKET-STATE" in detail_of(body), f"{st} {body}")

st, body = manager.call("POST", f"{G106}/support-tickets/{ticket_id}/transition",
                        {"to_status": "REOPENED"})
check("C11-reopen", st == 200 and body.get("status") == "REOPENED",
      f"{st} {body}")
st, body = exec_c.call("POST", f"{G106}/support-tickets/{ticket_id}/transition",
                       {"to_status": "IN_PROGRESS"})
check("C11-reopened-to-in-progress", st == 200
      and body.get("status") == "IN_PROGRESS", f"{st} {body}")

code2 = f"TK-{TAG}-2"
st, body = manager.call("POST", f"{G106}/support-tickets", {
    "ticket_code": code2, "category": "BILLING", "title": "請求の確認",
    "body": "meta only body", "customer_visibility": "META_ONLY"})
ticket2 = body.get("id", -1) if isinstance(body, dict) else -1
st, body = manager.call("GET", f"{G106}/support-tickets/{ticket2}/customer")
check("C11-meta-only-customer-view", st == 200
      and body.get("title") and not body.get("body")
      and body.get("replies") == [] and "internal_note" not in
      json.dumps(body, ensure_ascii=False), f"{st} {body}")

# -- C-B8-12 incident notices -------------------------------------------------
st, body = manager.call("POST", f"{G106}/incident-notices/local", {
    "notice_key": f"LOC-{TAG}", "title": "計画メンテナンス",
    "body": "本部署内のみの告知です", "severity": "LOW", "status": "OPEN",
    "visible_scope": "ALL_TENANTS"})
local_id = body.get("id", -1) if isinstance(body, dict) else -1
check("C12-local-notice", st == 201 and body.get("source") == "LOCAL"
      and _int(local_id) > 0, f"{st} {body}")

st, body = manager.call("POST", f"{G106}/incident-notices/local", {
    "notice_key": f"LOC-{TAG}-X", "title": "x", "body": "y",
    "severity": "LOW", "status": "OPEN", "visible_scope": "TENANT_LIST",
    "visible_tenants": [999]})
check("C12-local-scope-other-tenant-rejected", st == 422
      and "E-NOTICE-SCOPE" in detail_of(body), f"{st} {body}")

VSPEC = {"notice_key": f"VEN-{TAG}", "title": "障害告知テスト",
         "body": "一部機能で障害が発生しています", "severity": "HIGH",
         "status": "OPEN", "effective_from": "2026-11-01 00:00:00",
         "effective_to": "2027-01-31 23:59:59",
         "visible_scope": "ALL_TENANTS", "visible_tenants": None}
pkg = stub_package(VSPEC, "valid")
st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import", pkg)
ven_id = body.get("id", -1) if isinstance(body, dict) else -1
check("C12-vendor-import-valid", st == 201 and _int(ven_id) > 0
      and body.get("source") == "VENDOR", f"{st} {body}")

st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import", pkg)
check("C12-vendor-import-idempotent", st == 200
      and _int(body.get("id")) == _int(ven_id), f"{st} {body}")
cnt = sql1(f"SELECT COUNT(*) FROM incident_notices WHERE notice_key='VEN-{TAG}'")
check("C12-vendor-import-single-row", _int(cnt) == 1, f"rows={cnt}")

pkg_bad = stub_package(VSPEC, "tamper")
st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import",
                       pkg_bad)
check("C12-tampered-package-rejected", st == 422
      and "E-NOTICE-SIGNATURE" in detail_of(body), f"{st} {body}")

pkg_wrong = stub_package(VSPEC, "wrongkey")
st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import",
                       pkg_wrong)
check("C12-wrong-key-rejected", st == 422
      and "E-NOTICE-SIGNATURE" in detail_of(body), f"{st} {body}")

scope_spec = dict(VSPEC, notice_key=f"VEN-{TAG}-SCOPE",
                  visible_scope="TENANT_LIST", visible_tenants=[999])
pkg_scope = stub_package(scope_spec, "valid")
st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import",
                       pkg_scope)
check("C12-out-of-scope-package-rejected", st == 422
      and "E-NOTICE-SCOPE" in detail_of(body), f"{st} {body}")
cnt = sql1("SELECT COUNT(*) FROM incident_notices "
           f"WHERE notice_key='VEN-{TAG}-SCOPE'")
check("C12-out-of-scope-no-row", _int(cnt) == 0, f"rows={cnt}")

upd_spec = dict(VSPEC, status="RESOLVED", title="障害告知テスト（復旧）",
                body="復旧しました")
pkg_upd = stub_package(upd_spec, "valid")
st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import",
                       pkg_upd)
check("C12-vendor-update-chained", st == 201
      and _int(body.get("supersedes_id")) == _int(ven_id)
      and body.get("status") == "RESOLVED", f"{st} {body}")
orig = sql1(f"SELECT status FROM incident_notices WHERE id={_int(ven_id)}")
check("C12-original-row-preserved", orig == "OPEN", f"status={orig}")

orphan_spec = dict(VSPEC, notice_key=f"VEN-{TAG}-ORPHAN", status="RESOLVED")
pkg_orphan = stub_package(orphan_spec, "valid")
st, body = exec_c.call("POST", f"{G106}/incident-notices/vendor-import",
                       pkg_orphan)
check("C12-orphan-update-rejected", st == 422
      and "E-NOTICE-CHAIN" in detail_of(body), f"{st} {body}")

st, body = manager.call("GET", f"{G106}/incident-notices/display")
keys = {}
if isinstance(body, list):
    for row in body:
        keys[row.get("notice_key")] = row.get("status")
check("C12-display-latest-state", st == 200
      and keys.get(f"VEN-{TAG}") == "RESOLVED"
      and keys.get(f"LOC-{TAG}") == "OPEN", f"{st} {keys}")
# =====================================================================
# B8 module D: section 17 external audit anchoring (C-B8-2 / C-B8-13).
# The v34 anchor tables are applied here as a fixture scaffold using
# the brief section 3 DDL verbatim (road A owns the real migration in
# rental.py; this road never touches rental.py).
# =====================================================================
import subprocess as _sp
import threading as _threading
import urllib.error as _uerr
import urllib.request as _ureq

# Coordinator integration fix (2026-12-14): module D was built against
# its road stack (sumaiboard-g106b8d-*, mod-d tokens/repo). In the
# assembled suite the stack identity comes from the harness
# environment (G104_APP_CONTAINER, set by every stack runner) and the
# tokens file / repo root can be pointed at the running stack via
# G106_B8_TOKENS_FILE / G106_B8_REPO; defaults keep the road-D values.
D_APP = os.environ.get("G104_APP_CONTAINER", "sumaiboard-g106b8d-app")
D_STORE = os.environ.get(
    "G106_B8_ANCHORSTORE_CONTAINER",
    D_APP[:-4] + "-anchorstore" if D_APP.endswith("-app")
    else "sumaiboard-g106b8d-anchorstore")
D_REPO = os.environ.get("G106_B8_REPO", "/root/build/g106-b8/mod-d/repo")
D_TOKENS_FILE = os.environ.get(
    "G106_B8_TOKENS_FILE", "/root/build/g106-b8/mod-d/stack/anchor-tokens.txt")

sql1("""CREATE TABLE IF NOT EXISTS audit_anchors (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  chain_id VARCHAR(120) NOT NULL,
  anchor_request_id VARCHAR(120) NOT NULL,
  last_event_seq BIGINT NOT NULL,
  chain_head_hash CHAR(64) NOT NULL,
  snapshot_at DATETIME NOT NULL,
  anchored_at DATETIME NULL,
  environment_id VARCHAR(120) NOT NULL,
  anchor_storage_ref VARCHAR(300) NULL,
  trigger_kind VARCHAR(24) NOT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
  failure_reason TEXT NULL,
  attempt_no INT NOT NULL DEFAULT 1,
  next_retry_at DATETIME NULL,
  channel VARCHAR(64) NOT NULL DEFAULT 'main',
  version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  UNIQUE KEY uq_anchor_request (tenant_id, anchor_request_id),
  INDEX idx_anchor_chain (tenant_id, chain_id, last_event_seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
sql1("""CREATE TABLE IF NOT EXISTS anchor_triggers (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id INT NOT NULL,
  trigger_kind VARCHAR(24) NOT NULL,
  target_ref VARCHAR(300) NULL,
  idempotency_key VARCHAR(200) NOT NULL,
  process_status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
  result_summary JSON NULL,
  created_at DATETIME NOT NULL,
  processed_at DATETIME NULL,
  UNIQUE KEY uq_anchor_trigger_key (tenant_id, idempotency_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")


def d_tokens():
    out = {}
    with open(D_TOKENS_FILE) as fh:
        for line in fh:
            if "=" in line:
                key, value = line.strip().split("=", 1)
                out[key.strip()] = value.strip()
    return out["write"], out["read"], out["store_url"]


D_WRITE_TOKEN, D_READ_TOKEN, D_STORE_URL = d_tokens()


def store_req(method, key=None, token=None, body=None):
    url = D_STORE_URL + "/objects"
    if key is not None:
        url += "/" + key
    req = _ureq.Request(url, data=body, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with _ureq.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except _uerr.HTTPError as error:
        return error.code, error.read()
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode()


def store_list(token):
    status, raw = store_req("GET", token=token)
    if status != 200:
        return status, []
    return status, json.loads(raw.decode())["objects"]


def docker(*args):
    return _sp.run(["docker", *args], capture_output=True, text=True,
                   timeout=120)


def run_anchor(request_id, client=None, **extra):
    payload = {"anchor_request_id": request_id,
               "trigger_kind": "SCHEDULED"}
    payload.update(extra)
    return (client or manager).call("POST", f"{G106}/anchors/run", payload)


def verify_anchor(client=None):
    return (client or manager).call("POST", f"{G106}/anchors/verify", {})


def anchor_row(request_id):
    raw = sql1(
        "SELECT CONCAT(id, '|', status, '|', last_event_seq, '|', "
        "chain_head_hash, '|', attempt_no, '|', channel, '|', "
        "COALESCE(anchor_storage_ref, '')) FROM audit_anchors "
        f"WHERE tenant_id=1 AND anchor_request_id='{esc(request_id)}'")
    if not raw:
        return None
    parts = raw.split("|")
    return {"id": int(parts[0]), "status": parts[1],
            "seq": int(parts[2]), "hash": parts[3],
            "attempt_no": int(parts[4]), "channel": parts[5],
            "ref": parts[6]}


def pending_suspension_id():
    raw = sql1(
        "SELECT id FROM anchor_triggers WHERE tenant_id=1 "
        "AND trigger_kind='SUSPENSION' AND process_status='PENDING' "
        "ORDER BY id DESC LIMIT 1")
    return int(raw) if raw else None


def confirm_suspension(trigger_id):
    return exec_c.call(
        "POST", f"{G106}/anchors/suspensions/{trigger_id}/confirm",
        {"note": "suite handling confirmation"})


# -- chain backup / restore / recompute-tamper tool (app container) ---
D_TOOL = r'''
import hashlib, json, os, sys
import pymysql

conn = pymysql.connect(
    host=os.environ["DB_HOST"], port=int(os.environ["DB_PORT"]),
    user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
    database=os.environ["DB_NAME"],
    cursorclass=pymysql.cursors.DictCursor, autocommit=True)
MODE = sys.argv[1]
PATH = "/tmp/d_chain_backup.json"
COLS = ("id, actor_id, actor_role, action, object_type, object_id, "
        "object_id_text, reason, event_at, previous_hash, event_hash, "
        "event_type, result, error_code, request_id, before_hash, "
        "after_hash, hash_version")

if MODE == "backup":
    cur = conn.cursor()
    cur.execute(f"SELECT {COLS} FROM audit_events ORDER BY id")
    rows = []
    for row in cur.fetchall():
        row = dict(row)
        if row["event_at"] is not None:
            row["event_at"] = row["event_at"].strftime("%Y-%m-%d %H:%M:%S")
        rows.append(row)
    cur.execute("SELECT last_hash FROM audit_chain WHERE id=1")
    head = cur.fetchone()["last_hash"]
    json.dump({"rows": rows, "head": head}, open(PATH, "w"))
    print(f"backed up {len(rows)} events")

elif MODE == "restore":
    data = json.load(open(PATH))
    cur = conn.cursor()
    cur.execute("DELETE FROM audit_events")
    names = COLS.split(", ")
    marks = ", ".join(["%s"] * len(names))
    for row in data["rows"]:
        cur.execute(
            f"INSERT INTO audit_events ({COLS}) VALUES ({marks})",
            tuple(row[name] for name in names))
    cur.execute("UPDATE audit_chain SET last_hash=%s WHERE id=1",
                (data["head"],))
    cur.execute("SELECT COALESCE(MAX(id), 0) AS m FROM audit_events")
    nxt = int(cur.fetchone()["m"]) + 1
    cur.execute(f"ALTER TABLE audit_events AUTO_INCREMENT={nxt}")
    print(f"restored {len(data['rows'])} events")

elif MODE == "tamper":
    target = int(sys.argv[2])
    cur = conn.cursor()
    cur.execute(
        "UPDATE audit_events SET reason=CONCAT(reason, ' [tampered]') "
        "WHERE id=%s", (target,))
    cur.execute(f"SELECT {COLS} FROM audit_events ORDER BY id")
    previous = "0" * 64
    for row in cur.fetchall():
        event_at = row["event_at"]
        if hasattr(event_at, "isoformat"):
            event_at = event_at.isoformat(timespec="seconds")
        event = {
            "actor_id": row["actor_id"], "actor_role": row["actor_role"],
            "action": row["action"], "object_type": row["object_type"],
            "object_id": row["object_id"], "reason": row["reason"],
            "event_at": event_at, "previous_hash": previous,
        }
        if row["object_id_text"] is not None:
            event["object_id_text"] = row["object_id_text"]
        if row["hash_version"] == 2:
            event.update(
                event_type=row["event_type"], result=row["result"],
                error_code=row["error_code"],
                request_id=row["request_id"],
                before_hash=row["before_hash"],
                after_hash=row["after_hash"], hash_version=2)
        digest = hashlib.sha256(
            (previous + json.dumps(event, ensure_ascii=False,
                                   sort_keys=True)).encode("utf-8")
        ).hexdigest()
        cur.execute(
            "UPDATE audit_events SET previous_hash=%s, event_hash=%s "
            "WHERE id=%s", (previous, digest, row["id"]))
        previous = digest
    cur.execute("UPDATE audit_chain SET last_hash=%s WHERE id=1",
                (previous,))
    print(f"tampered event {target} and recomputed the whole chain")
'''


def chain_tool(*args):
    with open("/tmp/d_chain_tool.py", "w") as fh:
        fh.write(D_TOOL)
    docker("cp", "/tmp/d_chain_tool.py", f"{D_APP}:/tmp/d_chain_tool.py")
    out = docker("exec", D_APP, "python3", "/tmp/d_chain_tool.py", *args)
    assert out.returncode == 0, (args, out.stdout, out.stderr[:300])
    return out.stdout.strip()


D_BIZ_BEFORE = {
    table: _int(sql1(f"SELECT COUNT(*) FROM {table}"))
    for table in ("onboarding_plans", "onboarding_import_jobs",
                  "parties", "management_contracts", "migration_batches")}

# =====================================================================
# S1: basic anchor run, snapshot pair, idempotency (C-B8-13(a))
# =====================================================================
RQ1 = f"D-R1-{TAG}"
st, r1 = run_anchor(RQ1)
check("D-S1: anchor run stores a checkpoint (201/STORED)",
      st == 201 and r1.get("status") == "STORED", f"{st} {r1}")
row1 = anchor_row(RQ1)
check("D-S1: (seq, hash) pair equals the audit_events row it names",
      row1 is not None
      and sql1(f"SELECT event_hash FROM audit_events WHERE id={row1['seq']}")
      == row1["hash"],
      str(row1))
check("D-S1: storage ref is the create-only key form "
      "<channel>/<chain>/<seq12>-<request>.json",
      row1 is not None and row1["ref"].startswith("main/")
      and row1["ref"].endswith(f"-{RQ1}.json")
      and f"{row1['seq']:012d}" in row1["ref"],
      str(row1))
obj_status, obj_raw = store_req("GET", row1["ref"] if row1 else "x",
                                token=D_READ_TOKEN)
obj = {}
try:
    obj = json.loads(obj_raw.decode())
except Exception:  # noqa: BLE001
    pass
check("D-S1: stored checkpoint object carries chain/seq/hash/request/"
      "trigger/environment/channel",
      obj_status == 200 and obj.get("seq") == (row1 or {}).get("seq")
      and obj.get("hash") == (row1 or {}).get("hash")
      and obj.get("request_id") == RQ1
      and obj.get("trigger_kind") == "SCHEDULED"
      and bool(obj.get("chain_id")) and bool(obj.get("environment_id"))
      and obj.get("channel") == "main",
      f"{obj_status} {obj}")
_, objs_before = store_list(D_READ_TOKEN)
st, r1b = run_anchor(RQ1)
check("D-S1: same anchor_request_id resend is idempotent (same row, "
      "no second store object)",
      st in (200, 201) and r1b.get("id") == r1.get("id")
      and _int(sql1("SELECT COUNT(*) FROM audit_anchors "
                    f"WHERE anchor_request_id='{RQ1}'")) == 1,
      f"{st} {r1b}")
_, objs_after = store_list(D_READ_TOKEN)
check("D-S1: idempotent resend wrote no new store object",
      len(objs_after) == len(objs_before),
      f"{len(objs_before)} -> {len(objs_after)}")
st, _r = run_anchor(f"D-RF-{TAG}", client=finance)
check("D-S1: hq_finance may not run an anchor (manager/executive only)",
      st == 403, f"{st}")

# =====================================================================
# S2: snapshot consistency under concurrent writes (C-B8-13(a))
# =====================================================================
_stop = []


def d_event_writer():
    n = 0
    while not _stop:
        n += 1
        manager.call("POST", f"{G106}/anchors/triggers", {
            "trigger_kind": "MANUAL",
            "idempotency_key": f"D-W-{TAG}-{n}"})
        if n > 60:
            break


writer = _threading.Thread(target=d_event_writer, daemon=True)
writer.start()
pairs_ok = True
pair_detail = ""
for i in range(3):
    st, rr = run_anchor(f"D-RC-{TAG}-{i}")
    if st != 201 or rr.get("status") != "STORED":
        pairs_ok = False
        pair_detail = f"{st} {rr}"
        break
    found = sql1(
        "SELECT COUNT(*) FROM audit_events "
        f"WHERE id={rr.get('last_event_seq')} "
        f"AND event_hash='{esc(str(rr.get('chain_head_hash')))}'")
    if found != "1":
        pairs_ok = False
        pair_detail = f"pair not in chain: {rr}"
        break
_stop.append(True)
writer.join(timeout=30)
check("D-S2: snapshots taken during concurrent event writes always "
      "return a (seq, hash) pair that exists as one chain event",
      pairs_ok, pair_detail)

# =====================================================================
# S3: credential separation at the store (C-B8-13(b))
# =====================================================================
probe_key = f"main/probe-{TAG}.json"
st_put_read, _ = store_req("PUT", probe_key, token=D_READ_TOKEN,
                           body=b"{}")
check("D-S3: read token cannot write (403)", st_put_read == 403,
      f"{st_put_read}")
st_put_none, _ = store_req("PUT", probe_key, token=None, body=b"{}")
check("D-S3: no token cannot write (401)", st_put_none == 401,
      f"{st_put_none}")
st_list_none, _ = store_req("GET", token=None)
check("D-S3: no token cannot list (401)", st_list_none == 401,
      f"{st_list_none}")
st_put_dup, _ = store_req("PUT", row1["ref"] if row1 else "x",
                          token=D_WRITE_TOKEN, body=b"{}")
check("D-S3: write token cannot overwrite an existing key (409)",
      st_put_dup == 409, f"{st_put_dup}")
st_del, _ = store_req("DELETE", row1["ref"] if row1 else "x",
                      token=D_WRITE_TOKEN)
check("D-S3: no delete operation exists (405)", st_del == 405,
      f"{st_del}")
st_patch, _ = store_req("PATCH", row1["ref"] if row1 else "x",
                        token=D_WRITE_TOKEN, body=b"{}")
check("D-S3: no update operation exists (405)", st_patch == 405,
      f"{st_patch}")

token_hits = 0
token_tables = sql1(
    "SELECT GROUP_CONCAT(CONCAT(table_name, '.', column_name) "
    "SEPARATOR ',') FROM information_schema.columns "
    "WHERE table_schema='sb_g104' AND data_type IN "
    "('varchar', 'text', 'char', 'mediumtext', 'longtext', 'json')")
for entry in (token_tables or "").split(","):
    if "." not in entry:
        continue
    table, column = entry.split(".", 1)
    for token in (D_WRITE_TOKEN, D_READ_TOKEN):
        hit = sql1(
            f"SELECT COUNT(*) FROM `{table}` "
            f"WHERE INSTR(CAST(`{column}` AS CHAR), '{esc(token)}') > 0")
        token_hits += _int(hit)
check("D-S3: anchor tokens exist nowhere in the business DB",
      token_hits == 0, f"hits={token_hits}")
grep_out = _sp.run(
    ["grep", "-r", "-F", "-e", D_WRITE_TOKEN, "-e", D_READ_TOKEN,
     "--exclude-dir=.git", D_REPO],
    capture_output=True, text=True, timeout=120)
check("D-S3: anchor tokens exist nowhere in the repo (code/compose/env)",
      grep_out.returncode == 1, grep_out.stdout[:200])

# =====================================================================
# S4: independent verification, normal append is no false alarm
# (C-B8-2(e) / C-B8-13)
# =====================================================================
st, v1 = verify_anchor()
check("D-S4: verification OK against the store as truth (DB ref not "
      "trusted)", st == 200 and v1.get("result") == "OK", f"{st} {v1}")
latest_stored_seq = _int(sql1(
    "SELECT COALESCE(MAX(last_event_seq), -1) FROM audit_anchors "
    "WHERE tenant_id=1 AND status='STORED'"))
check("D-S4: external highest checkpoint equals the latest anchored seq",
      _int(v1.get("external_highest_seq")) == latest_stored_seq
      and latest_stored_seq > 0,
      f"{v1} stored={latest_stored_seq}")
manager.call("POST", f"{G106}/anchors/triggers", {
    "trigger_kind": "MANUAL", "idempotency_key": f"D-TAIL-{TAG}-1"})
manager.call("POST", f"{G106}/anchors/triggers", {
    "trigger_kind": "MANUAL", "idempotency_key": f"D-TAIL-{TAG}-2"})
st, v2 = verify_anchor()
check("D-S4: events appended after the checkpoint verify OK "
      "(tail linkage checked, no false alarm)",
      st == 200 and v2.get("result") == "OK"
      and _int(v2.get("tail_events_checked")) >= 2,
      f"{st} {v2}")
st, ops = exec_c.call("GET", "/api/operations/status")
check("D-S4: module recompute agrees with main.py verify_audit_chain "
      "on the intact chain (operations status audit_chain=OK)",
      st == 200 and ops.get("audit_chain") == "OK", f"{st} {ops}")
trig_count = _int(sql1(
    "SELECT COUNT(*) FROM anchor_triggers WHERE tenant_id=1 "
    "AND trigger_kind='VERIFICATION' AND process_status='PROCESSED'"))
check("D-S4: verification runs are persisted in anchor_triggers",
      trig_count >= 2, f"count={trig_count}")

# trigger persistence + idempotency + processing (spec 17.4)
st, tr1 = manager.call("POST", f"{G106}/anchors/triggers", {
    "trigger_kind": "SCHEDULED", "idempotency_key": f"D-TRIG-{TAG}"})
st2, tr2 = manager.call("POST", f"{G106}/anchors/triggers", {
    "trigger_kind": "SCHEDULED", "idempotency_key": f"D-TRIG-{TAG}"})
check("D-S4: anchor triggers are persisted and idempotent by key",
      st in (200, 201) and tr1.get("id") == tr2.get("id")
      and tr1.get("process_status") == "PENDING",
      f"{st} {tr1} / {st2} {tr2}")
st, trp = manager.call(
    "POST", f"{G106}/anchors/triggers/{tr1.get('id')}/process", {})
check("D-S4: processing a trigger runs the anchor and records the "
      "outcome", st == 200 and trp.get("process_status") == "PROCESSED"
      and (trp.get("result_summary") or {}).get("status") == "STORED",
      f"{st} {trp}")
st, trp2 = manager.call(
    "POST", f"{G106}/anchors/triggers/{tr1.get('id')}/process", {})
check("D-S4: re-processing a processed trigger is refused",
      st == 409 and "E-ANCHOR-STATE" in detail_of(trp2),
      f"{st} {detail_of(trp2)}")

# =====================================================================
# S5a: anchored event deletion is detected; anchoring suspends
# (C-B8-2(a) / C-B8-13(e))
# =====================================================================
chain_tool("backup")
latest = anchor_row(f"D-RC-{TAG}-2") or row1
victim = (latest or {}).get("seq", 3) - 1
sql1(f"DELETE FROM audit_events WHERE id={victim}")
st, va = verify_anchor()
check("D-S5a: deletion of an anchored event is detected",
      st == 200 and va.get("result") == "ANOMALY", f"{st} {va}")
sid = pending_suspension_id()
check("D-S5a: anomaly raises a PENDING ANCHORING_SUSPENDED record",
      sid is not None, f"sid={sid}")
st, rb = run_anchor(f"D-RB-{TAG}")
check("D-S5a: new anchoring is refused while suspended",
      st == 409 and "E-ANCHOR-SUSPENDED" in detail_of(rb),
      f"{st} {detail_of(rb)}")
st, cf = confirm_suspension(sid)
check("D-S5a: executive confirmation closes the suspension record",
      st == 200 and cf.get("process_status") == "PROCESSED",
      f"{st} {cf}")
st, rb2 = run_anchor(f"D-RB-{TAG}")
check("D-S5a: anchoring stays refused after confirmation while the "
      "chain is still inconsistent (pre-anchor verification is "
      "mandatory on every run)",
      st == 409 and "E-ANCHOR-SUSPENDED" in detail_of(rb2),
      f"{st} {detail_of(rb2)}")
chain_tool("restore")
sid = pending_suspension_id()
if sid is not None:
    confirm_suspension(sid)
st, rr = run_anchor(f"D-RB-{TAG}")
check("D-S5a: after the chain is restored and the suspension handled, "
      "anchoring resumes", st == 201 and rr.get("status") == "STORED",
      f"{st} {rr}")
st, v = verify_anchor()
check("D-S5a: verification OK again after restore",
      st == 200 and v.get("result") == "OK", f"{st} {v}")

# =====================================================================
# S5c: old-backup restore (rollback below the checkpoint) is caught
# by the pre-anchor verification (C-B8-2(c))
# =====================================================================
st, rc = run_anchor(f"D-RR-{TAG}", trigger_kind="RECOVERY")
cp_seq = rc.get("last_event_seq") if isinstance(rc, dict) else None
chain_tool("backup")
if isinstance(cp_seq, int) and cp_seq > 2:
    sql1(f"DELETE FROM audit_events WHERE id > {cp_seq - 2}")
sql1("UPDATE audit_chain SET last_hash=(SELECT event_hash FROM "
     f"audit_events ORDER BY id DESC LIMIT 1) WHERE id=1")
st, vc = verify_anchor()
check("D-S5c: rollback below the external checkpoint is detected as "
      "regression", st == 200 and vc.get("result") == "ANOMALY"
      and vc.get("anomaly_code") == "REGRESSION", f"{st} {vc}")
st, rb3 = run_anchor(f"D-RB3-{TAG}")
check("D-S5c: no continued anchoring on a rolled-back chain",
      st == 409 and "E-ANCHOR-SUSPENDED" in detail_of(rb3),
      f"{st} {detail_of(rb3)}")
chain_tool("restore")
sid = pending_suspension_id()
if sid is not None:
    confirm_suspension(sid)
st, v = verify_anchor()
check("D-S5c: verification OK after the chain is restored",
      st == 200 and v.get("result") == "OK", f"{st} {v}")

# =====================================================================
# S5b: whole-chain recomputation is caught by the external checkpoint
# (C-B8-2(b))
# =====================================================================
chain_tool("backup")
chain_tool("tamper", "3")
st, ops2 = exec_c.call("GET", "/api/operations/status")
check("D-S5b: the recomputed chain is internally consistent "
      "(main.py verify alone cannot see this tamper)",
      st == 200 and ops2.get("audit_chain") == "OK", f"{st} {ops2}")
st, vb = verify_anchor()
check("D-S5b: external checkpoint comparison detects the recomputed "
      "chain", st == 200 and vb.get("result") == "ANOMALY"
      and vb.get("anomaly_code") == "HASH_MISMATCH", f"{st} {vb}")
chain_tool("restore")
sid = pending_suspension_id()
if sid is not None:
    confirm_suspension(sid)
st, v = verify_anchor()
check("D-S5b: verification OK after restore",
      st == 200 and v.get("result") == "OK", f"{st} {v}")

# =====================================================================
# S6: failure, retry, exhaustion, alert dual condition
# (C-B8-2(d) / C-B8-13(d))
# =====================================================================
docker("pause", D_STORE)
RQF = f"D-RFAIL-{TAG}"
st, rf = run_anchor(RQF, trigger_kind="MANUAL")
frow = anchor_row(RQF)
check("D-S6: a failed write is preserved as FAILED with its target "
      "(seq, hash) and request id",
      frow is not None and frow["status"] == "FAILED"
      and frow["seq"] > 0 and len(frow["hash"]) == 64,
      f"{st} {rf} {frow}")
fail_meta = sql1(
    "SELECT CONCAT(attempt_no, '|', COALESCE(failure_reason, ''), '|', "
    "COALESCE(DATE_FORMAT(next_retry_at, '%H:%i:%s'), 'NULL'), '|', "
    "DATE_FORMAT(created_at, '%H:%i:%s')) FROM audit_anchors "
    f"WHERE anchor_request_id='{RQF}'")
parts = (fail_meta or "").split("|")
check("D-S6: first failure schedules the base backoff (60s) and keeps "
      "the failure reason",
      len(parts) == 4 and parts[0] == "1" and parts[1] != ""
      and parts[2] != "NULL", str(fail_meta))
st, astat = manager.call("GET", f"{G106}/anchors/status")
check("D-S6: failure raises the anchoring alert (operation_cases "
      "linkage)", st == 200
      and (astat.get("alert") or {}).get("alert_active") is True,
      f"{st} {astat}")
case_open = _int(sql1(
    "SELECT COUNT(*) FROM operation_cases WHERE tenant_id=1 "
    "AND case_type='ANCHOR_FAILURE' AND status IN "
    "('OPEN', 'IN_PROGRESS', 'ESCALATED') "
    f"AND ref_object_id={frow['id'] if frow else -1}"))
check("D-S6: an ANCHOR_FAILURE operation case is open for the failed "
      "anchor", case_open == 1, f"cases={case_open}")
st, pd = manager.call("POST", f"{G106}/anchors/process-due", {})
check("D-S6: process-due does not retry before next_retry_at",
      st == 200 and pd.get("processed") == 0, f"{st} {pd}")
st, rt = manager.call("POST",
                      f"{G106}/anchors/{frow['id'] if frow else -1}/retry",
                      {})
frow2 = anchor_row(RQF)
check("D-S6: retry is a resend of the same request (attempt 2, same "
      "target)", frow2 is not None and frow2["attempt_no"] == 2
      and frow2["seq"] == frow["seq"] and frow2["hash"] == frow["hash"]
      and frow2["status"] == "FAILED",
      f"{st} {rt} {frow2}")
docker("unpause", D_STORE)
st, rt2 = manager.call("POST",
                       f"{G106}/anchors/{frow['id'] if frow else -1}/retry",
                       {})
frow3 = anchor_row(RQF)
check("D-S6: the same request succeeds on retry once the store is "
      "back (attempt 3, target unchanged)",
      frow3 is not None and frow3["status"] == "STORED"
      and frow3["attempt_no"] == 3 and frow3["seq"] == frow["seq"],
      f"{st} {rt2} {frow3}")
attempts = sql1(
    "SELECT GROUP_CONCAT(status ORDER BY attempt_no SEPARATOR ',') "
    "FROM job_executions WHERE tenant_id=1 "
    f"AND idempotency_key='anchor:{RQF}'")
check("D-S6: per-attempt execution records preserve the failure "
      "history (FAILED,FAILED,SUCCEEDED)",
      attempts == "FAILED,FAILED,SUCCEEDED", str(attempts))
st, astat = manager.call("GET", f"{G106}/anchors/status")
check("D-S6: alert is NOT cleared by the anchor success alone "
      "(verification also required)",
      st == 200 and (astat.get("alert") or {}).get("alert_active") is True,
      f"{st} {astat}")
st, v = verify_anchor()
st2, astat2 = manager.call("GET", f"{G106}/anchors/status")
check("D-S6: alert clears only when new-anchor success AND "
      "verification OK are both present",
      v.get("result") == "OK" and st2 == 200
      and (astat2.get("alert") or {}).get("alert_active") is False,
      f"{v} {astat2}")

# automatic retry through process-due once the backoff has elapsed
docker("pause", D_STORE)
RQD = f"D-RDUE-{TAG}"
run_anchor(RQD, trigger_kind="MANUAL")
docker("unpause", D_STORE)
sql1("UPDATE audit_anchors SET next_retry_at='2020-01-01 00:00:00' "
     f"WHERE anchor_request_id='{RQD}'")
st, pd2 = manager.call("POST", f"{G106}/anchors/process-due", {})
drow = anchor_row(RQD)
check("D-S6: process-due retries a due FAILED anchor automatically",
      st == 200 and pd2.get("processed") == 1
      and drow is not None and drow["status"] == "STORED",
      f"{st} {pd2} {drow}")
verify_anchor()

# exhaustion: the FAILED record is never rewritten by later success
docker("pause", D_STORE)
RQX = f"D-REXH-{TAG}"
run_anchor(RQX, trigger_kind="MANUAL")
xrow = anchor_row(RQX)
for _ in range(4):
    manager.call("POST",
                 f"{G106}/anchors/{xrow['id'] if xrow else -1}/retry",
                 {})
docker("unpause", D_STORE)
xrow = anchor_row(RQX)
exh_meta = sql1(
    "SELECT COALESCE(DATE_FORMAT(next_retry_at, '%Y'), 'NULL') "
    f"FROM audit_anchors WHERE anchor_request_id='{RQX}'")
check("D-S6: after the attempt cap the anchor is RETRY_EXHAUSTED "
      "with no further retry scheduled",
      xrow is not None and xrow["status"] == "RETRY_EXHAUSTED"
      and xrow["attempt_no"] == 5 and exh_meta == "NULL",
      f"{xrow} {exh_meta}")
st, rt3 = manager.call(
    "POST", f"{G106}/anchors/{xrow['id'] if xrow else -1}/retry", {})
check("D-S6: retrying an exhausted request is refused",
      st == 409 and "E-ANCHOR-EXHAUSTED" in detail_of(rt3),
      f"{st} {detail_of(rt3)}")
st, rx2 = run_anchor(f"D-RNEW-{TAG}", trigger_kind="RECOVERY")
xrow2 = anchor_row(RQX)
check("D-S6: a later successful anchor is a separate record "
      "(supplementary anchor); the exhausted FAILED history is not "
      "rewritten", rx2.get("status") == "STORED"
      and xrow2 is not None and xrow2["status"] == "RETRY_EXHAUSTED",
      f"{rx2} {xrow2}")
verify_anchor()

# =====================================================================
# S7: channel switch (C-B8-13(f))
# =====================================================================
st, vpre = verify_anchor()
highest_before = _int(vpre.get("external_highest_seq"))
_, objs_main = store_list(D_READ_TOKEN)
main_keys_before = [o["key"] for o in objs_main
                    if o["key"].startswith("main/")]
st, sw_bad = manager.call("POST", f"{G106}/anchors/channel-switch", {
    "new_channel": "archive-d", "anchor_request_id": f"D-SW-{TAG}"})
check("D-S7: channel switch is executive-only",
      st == 403, f"{st} {sw_bad}")
st, sw = exec_c.call("POST", f"{G106}/anchors/channel-switch", {
    "new_channel": "archive-d", "anchor_request_id": f"D-SW-{TAG}"})
check("D-S7: switch stores the old channel's last trusted checkpoint "
      "as the new channel's genesis evidence and anchors the first "
      "checkpoint there",
      st == 200 and str(sw.get("genesis_key", "")).startswith("archive-d/")
      and (sw.get("first_checkpoint") or {}).get("channel") == "archive-d"
      and (sw.get("first_checkpoint") or {}).get("status") == "STORED",
      f"{st} {sw}")
g_status, g_raw = store_req("GET", sw.get("genesis_key", "x"),
                            token=D_READ_TOKEN)
genesis = {}
try:
    genesis = json.loads(g_raw.decode())
except Exception:  # noqa: BLE001
    pass
check("D-S7: genesis object embeds the old checkpoint (seq, hash)",
      g_status == 200 and genesis.get("kind") == "CHANNEL_GENESIS"
      and (genesis.get("checkpoint") or {}).get("seq") == highest_before
      and (genesis.get("checkpoint") or {}).get("channel") == "main",
      f"{g_status} {genesis}")
st, vpost = verify_anchor()
check("D-S7: verification after the switch judges the highest "
      "checkpoint across BOTH channels",
      st == 200 and vpost.get("result") == "OK"
      and vpost.get("external_highest_channel") == "archive-d",
      f"{st} {vpost}")
_, objs_after = store_list(D_READ_TOKEN)
main_keys_after = [o["key"] for o in objs_after
                   if o["key"].startswith("main/")]
check("D-S7: old channel evidence is retained",
      main_keys_after == main_keys_before,
      f"{len(main_keys_before)} -> {len(main_keys_after)}")
st, rsw = run_anchor(f"D-RAFTER-{TAG}")
check("D-S7: subsequent anchors go to the new active channel",
      st == 201 and rsw.get("channel") == "archive-d", f"{st} {rsw}")
sw_trig = _int(sql1(
    "SELECT COUNT(*) FROM anchor_triggers WHERE tenant_id=1 "
    "AND trigger_kind='CHANNEL_SWITCH' "
    "AND process_status='PROCESSED'"))
check("D-S7: the switch is recorded in anchor_triggers",
      sw_trig >= 1, f"count={sw_trig}")

# =====================================================================
# S8: detection-limit disclosure on the operations surface
# (C-B8-13(c), operations side)
# =====================================================================
manager.call("POST", f"{G106}/anchors/triggers", {
    "trigger_kind": "MANUAL", "idempotency_key": f"D-TAIL2-{TAG}"})
st, status_body = manager.call("GET", f"{G106}/anchors/status")
limit = (status_body or {}).get("detection_limit") or {}
current_max = _int(sql1("SELECT COALESCE(MAX(id), 0) FROM audit_events"))
check("D-S8: status surface states the guarantee is the anchored "
      "range only and the unanchored tail is not guaranteed",
      st == 200 and limit.get("unanchored_tail_guaranteed") is False
      and "露出窓" in json.dumps(status_body, ensure_ascii=False),
      f"{st} {status_body}")
check("D-S8: exposure window is quantified (current seq minus last "
      "checkpoint seq)",
      _int((status_body or {}).get("unanchored_tail_events"))
      == current_max - _int((status_body or {}).get("last_checkpoint_seq")),
      f"{status_body} max={current_max}")

# =====================================================================
# S9: transcription boundary (this road's share of C-B8-14(c))
# =====================================================================
D_BIZ_AFTER = {
    table: _int(sql1(f"SELECT COUNT(*) FROM {table}"))
    for table in D_BIZ_BEFORE}
check("D-S9: anchoring / verification changed no business entity "
      "count (plans/jobs/parties/contracts/batches)",
      D_BIZ_AFTER == D_BIZ_BEFORE, f"{D_BIZ_BEFORE} -> {D_BIZ_AFTER}")
