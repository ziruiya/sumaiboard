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
exec_c = h.guest()           # user 4, executive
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


# -- fund accounts (real g103 API) ------------------------------------------
def mk_account(code, bank_code="0010", number="7654321"):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": bank_code, "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    return body.get("id", -1) if isinstance(body, dict) else -1


ACCTS = {}
for suffix in ("A", "B", "C", "D", "D2", "E", "E2", "F", "G", "H", "I",
               "J", "J2", "J3", "J4", "J5", "K"):
    code = f"B4{TAG[:4]}-{suffix}"
    ACCTS[suffix] = (code, mk_account(code, number=str(
        7000000 + sum(ord(c) for c in suffix) * 137 % 899999)))

# ==========================================================================
# INV-A part 1 (IM-E04): an account with NO opening posting behaves
# exactly as before -- this runs before any OPENING posting exists.
# ==========================================================================
acct_b_id = ACCTS["B"][1]
sql1(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, bank_transaction_ref,
         transaction_date, direction, amount, counterparty_name,
         dedup_status, status, created_by, updated_by)
        VALUES (1, {acct_b_id}, 'B4B-PRE', '2026-11-10', 'IN', 5000,
                'B4', 'CLEAN', 'IMPORTED', 4, 4)""")
txn_b = _int(sql1("SELECT MAX(id) FROM bank_transactions "
                  f"WHERE fund_account_id={acct_b_id}"))
st, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_b}/isolate", {})
check("IM-E04: account without opening posting isolates a November "
      "arrival normally (no boundary)",
      st == 200 and sql1(
          "SELECT COUNT(*) FROM fund_ledger_entries "
          f"WHERE source_type='BANK_TXN' AND source_id={txn_b}") == "1",
      f"{st} {detail_of(body)}")

# ==========================================================================
# F1: main posting + INV-A part 2 + duplicates + zero balance.
# ==========================================================================
A_CODE, A_ID = ACCTS["A"]
bal_before = _int(sql1("SELECT balance_amount FROM fund_accounts "
                       f"WHERE id={A_ID}"))
job_f1, res = opening_job({"F1": [F1_H, f1(A_CODE, 200000, 30000)]})
check("F1: row is a VALID candidate",
      row_of(job_f1, "F1", A_CODE) == "VALID:1",
      row_of(job_f1, "F1", A_CODE))
check("F1: job POSTED", job_status(job_f1) == "POSTED",
      job_status(job_f1))
entry_a = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={A_ID} AND source_type='OPENING_BALANCE'"))
check("F1: opening ledger entry of 200000 booked",
      entry_a > 0 and sql1(
          "SELECT amount FROM fund_ledger_entries "
          f"WHERE id={entry_a}") == "200000", str(entry_a))
check("F1: account balance increased by the proven amount",
      _int(sql1("SELECT balance_amount FROM fund_accounts "
                f"WHERE id={A_ID}")) == bal_before + 200000)
check("F1: per-account cutoff fixed on the account (INV-A binding)",
      sql1("SELECT migration_cutoff_date FROM fund_accounts "
           f"WHERE id={A_ID}") == CUTOFF
      and _int(sql1("SELECT migration_cutoff_batch_id FROM "
                    f"fund_accounts WHERE id={A_ID}")) > 0)
check("F1: batch is a POSTED OPENING batch",
      sql1("SELECT CONCAT(migration_kind, ':', status) FROM "
           f"migration_batches WHERE id={batch_of(job_f1)}")
      == "INITIAL_ONBOARDING:POSTED")
check("F1/IM-E07: UNIDENTIFIED segment 30000 + residual "
      "UNATTRIBUTED_FREE segment, sum == root amount",
      sql1("SELECT amount FROM opening_fund_segments WHERE "
           f"fund_entry_id={entry_a} AND purpose='UNIDENTIFIED'")
      == "30000"
      and sql1("SELECT amount FROM opening_fund_segments WHERE "
               f"fund_entry_id={entry_a} "
               "AND purpose='UNATTRIBUTED_FREE'") == "170000"
      and sql1("SELECT COALESCE(SUM(amount),0) FROM "
               "opening_fund_segments WHERE "
               f"fund_entry_id={entry_a} AND status='ACTIVE'")
      == "200000")

# --- INV-A part 2 (IM-E04): the real g103 CSV import route on the
# F1-bound account. Pre-cutoff arrival = historical evidence only;
# post-cutoff arrival books normally.
status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
    "bank_code": "0010", "profile_name": f"B4-{TAG}",
    "encoding": "UTF-8", "header_row_index": 0,
    "column_mapping": {
        "transaction_date": "取引日", "amount_in": "入金額",
        "amount_out": "出金額", "balance_after": "残高",
        "counterparty_name": "名義", "description": "摘要",
        "bank_transaction_ref": "取引ID"},
    "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
profile_id = body.get("id", -1) if isinstance(body, dict) else -1
CSV_HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"
csv_a = "\n".join([
    CSV_HEADER,
    "2026/11/10,5000,,5000,テスト,家賃,B4A-PRE",
    "2026/12/05,7000,,12000,テスト,家賃,B4A-POST"])
status, body = finance.call("POST", f"{G103}/bank-imports", {
    "fund_account_id": A_ID, "profile_id": profile_id,
    "filename": "b4a.csv",
    "content_base64": base64.b64encode(csv_a.encode()).decode(),
    "coverage_from": "2026-11-01", "coverage_to": "2026-12-31",
    "balance_as_of_date": "2026-12-05", "closing_balance": 12000})
file_a = body.get("file", {}).get("id", -1) if isinstance(
    body, dict) else -1
finance.call("POST", f"{G103}/bank-imports/{file_a}/precheck", {})
st_conf, body_conf = finance.call(
    "POST", f"{G103}/bank-imports/{file_a}/confirm", {})
check("IM-E04: import on the bound account confirms",
      st_conf == 200, f"{st_conf} {detail_of(body_conf)}")
txn_pre = _int(sql1("SELECT id FROM bank_transactions WHERE "
                    "bank_transaction_ref='B4A-PRE'"))
txn_post = _int(sql1("SELECT id FROM bank_transactions WHERE "
                     "bank_transaction_ref='B4A-POST'"))
st, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_pre}/isolate", {})
check("IM-E04: pre-cutoff arrival is HELD as historical evidence "
      "and books no cash fact",
      sql1(f"SELECT status FROM bank_transactions WHERE id={txn_pre}")
      == "HELD"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
               "source_type='BANK_TXN' "
               f"AND source_id={txn_pre}") == "0",
      f"{st} {detail_of(body)}")
st, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_post}/isolate", {})
check("IM-E04: post-cutoff arrival isolates normally (cash booked)",
      st == 200 and sql1(
          "SELECT COUNT(*) FROM fund_ledger_entries WHERE "
          f"source_type='BANK_TXN' AND source_id={txn_post}") == "1",
      f"{st} {detail_of(body)}")

# --- F1 duplicate root: identical re-post is idempotent, a changed
# payload is E-DUP-ROOT.
job_dup, res = opening_job({"F1": [F1_H, f1(A_CODE, 200000, 30000)]})
check("F1: identical re-post is idempotent (no second entry)",
      job_status(job_dup) == "POSTED"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
               "tenant_id=1 AND source_type='OPENING_BALANCE' "
               f"AND fund_account_id={A_ID}") == "1",
      job_status(job_dup))
job_chg, res = opening_job({"F1": [F1_H, f1(A_CODE, 200001, 30000)]})
check("F1: changed payload on the same root is E-DUP-ROOT / "
      "POST_FAILED",
      job_status(job_chg) == "POST_FAILED"
      and "E-DUP-ROOT" in errors_of(job_chg),
      f"{job_status(job_chg)} {errors_of(job_chg)}")

# --- F1 evidence missing -> HELD; the job posts nothing for it.
K_CODE, K_ID = ACCTS["K"]
job_noev = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_noev, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(K_CODE, 50000, evidence=None)]}))
declare(job_noev, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_noev)
check("F1: missing bank evidence is HELD (W-EVIDENCE-MISSING)",
      row_of(job_noev, "F1", K_CODE).startswith("HELD")
      and "W-EVIDENCE-MISSING" in errors_of(job_noev, K_CODE),
      f"{row_of(job_noev, 'F1', K_CODE)} {errors_of(job_noev, K_CODE)}")
st, body = execute(job_noev)
check("F1: zero-candidate OPENING job still posts (B1 behaviour, "
      "no batch, no entry)",
      job_status(job_noev) == "POSTED"
      and batch_of(job_noev) == ""
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
               f"fund_account_id={K_ID}") == "0",
      job_status(job_noev))

# --- F1 zero balance: root + cutoff only, never a fictional entry.
C_CODE, C_ID = ACCTS["C"]
job_zero, res = opening_job({"F1": [F1_H, f1(C_CODE, 0, 0)]})
check("F1: zero-balance confirmation posts root + cutoff with no "
      "cash entry and no segment",
      job_status(job_zero) == "POSTED"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
               f"fund_account_id={C_ID}") == "0"
      and sql1("SELECT migration_cutoff_date FROM fund_accounts "
               f"WHERE id={C_ID}") == CUTOFF
      and "POSTED" in root_by_key(f"OPENING_BALANCE:F1:{C_CODE}"),
      f"{job_status(job_zero)} {root_by_key('OPENING_BALANCE')}")

# ==========================================================================
# F2 + segment layer (IM-E07), F2 without its F1 root.
# ==========================================================================
D_CODE, D_ID = ACCTS["D"]
job_f2, res = opening_job({
    "F1": [F1_H, f1(D_CODE, 100000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-D1", "入金日": "2026-11-15",
        "支払人名義": "テストタロウ", "金額": 40000,
        "保管口座キー": D_CODE, "銀行明細参照": "REF-D1",
        "帰属契约キー": "MC-1"})],
})
entry_d = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={D_ID} AND source_type='OPENING_BALANCE'"))
check("F2: unallocated payment lands UNALLOCATED (source OPENING)",
      sql1("SELECT CONCAT(status, ':', amount, ':', source_type) "
           "FROM payments WHERE tenant_id=1 AND "
           "idempotency_key LIKE 'g106-opening:%' "
           f"AND fund_account_id={D_ID}") == "UNALLOCATED:40000:OPENING")
check("F2/IM-E07: payment segment declared from its basis and bound "
      "to the payment; residual stays UNATTRIBUTED_FREE; sum == root",
      sql1("SELECT amount FROM opening_fund_segments WHERE "
           f"fund_entry_id={entry_d} AND purpose='UNALLOCATED_POOL'")
      == "40000"
      and sql1("SELECT COUNT(*) FROM opening_allocations oa JOIN "
               "opening_fund_segments s ON s.id=oa.segment_id WHERE "
               f"s.fund_entry_id={entry_d} "
               "AND oa.ref_object_type='payment'") == "1"
      and sql1("SELECT amount FROM opening_fund_segments WHERE "
               f"fund_entry_id={entry_d} "
               "AND purpose='UNATTRIBUTED_FREE'") == "60000"
      and sql1("SELECT COALESCE(SUM(amount),0) FROM "
               "opening_fund_segments WHERE "
               f"fund_entry_id={entry_d} AND status='ACTIVE'")
      == "100000")
job_f2_rt, res = opening_job({
    "F1": [F1_H, f1(D_CODE, 100000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-D1", "入金日": "2026-11-15",
        "支払人名義": "テストタロウ", "金額": 40000,
        "保管口座キー": D_CODE, "銀行明細参照": "REF-D1",
        "帰属契约キー": "MC-1"})],
})
check("F2: round-trip re-import creates no second payment / root",
      job_status(job_f2_rt) == "POSTED"
      and sql1("SELECT COUNT(*) FROM payments WHERE tenant_id=1 "
               f"AND fund_account_id={D_ID} "
               "AND source_type='OPENING'") == "1",
      job_status(job_f2_rt))

D2_CODE, D2_ID = ACCTS["D2"]
job_f2solo = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_f2solo, "import.xlsx", make_xlsx({
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-D2", "入金日": "2026-11-15",
        "支払人名義": "テストジロウ", "金額": 10000,
        "保管口座キー": D2_CODE, "銀行明細参照": "REF-D2"})]}))
declare(job_f2solo, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_f2solo)
check("F2: no F1 root for the account in the job -> HELD "
      "(W-OPENING-REF)",
      row_of(job_f2solo, "F2", "PAY-D2").startswith("HELD")
      and "W-OPENING-REF" in errors_of(job_f2solo, "PAY-D2"),
      f"{row_of(job_f2solo, 'F2', 'PAY-D2')} "
      f"{errors_of(job_f2solo, 'PAY-D2')}")

# ==========================================================================
# F3 receivable / F4 deposit (IM-E05 amounts) / custodian rules.
# ==========================================================================
job_f3, res = opening_job({
    "F3": [F3_H, row(F3_H, **{
        "請求キー": "CHG-1", "賃貸契約キー": "L-1",
        "所属月": "2026-11-01", "費目コード": "RENT", "未収額": 85000,
        "支払期限": "2026-12-10", "賃料スナップショット額": 80000})],
})
check("F3: opening receivable lands as an UNPAID rent charge on the "
      "covering contract",
      sql1("SELECT CONCAT(status, ':', amount) FROM rent_charges "
           "WHERE tenant_id=1 AND source_reference='CHG-1'")
      == "UNPAID:85000"
      and sql1("SELECT management_contract_id FROM rent_charges "
               "WHERE tenant_id=1 AND source_reference='CHG-1'")
      == str(MC1_ID),
      sql1("SELECT CONCAT(status, ':', amount) FROM rent_charges "
           "WHERE tenant_id=1 AND source_reference='CHG-1'"))

E2_CODE, E2_ID = ACCTS["E2"]
job_f4, res = opening_job({
    "F1": [F1_H, f1(E2_CODE, 120000)],
    "F4": [F4_H, row(F4_H, **{
        "敷金キー": "DEP-1", "賃貸契約キー": "L-1", "保管主体": "COMPANY",
        "保管口座キー": E2_CODE, "約定額": 160000, "受入累計": 160000,
        "返還累計": 20000, "振替累計": 20000})],
})
entry_e2 = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={E2_ID} AND source_type='OPENING_BALANCE'"))
check("F4/IM-E05: deposit lands HELD; its segment is the 120,000 "
      "balance actually held -- never topped up to the 160,000 "
      "agreed amount",
      sql1("SELECT CONCAT(status, ':', custodian_type) FROM deposits "
           "WHERE tenant_id=1 AND migration_batch_id="
           f"{batch_of(job_f4)}") == "HELD:COMPANY"
      and sql1("SELECT amount FROM opening_fund_segments WHERE "
               f"fund_entry_id={entry_e2} AND purpose='DEPOSIT'")
      == "120000"
      and sql1("SELECT COALESCE(SUM(amount),0) FROM "
               "opening_fund_segments WHERE "
               f"fund_entry_id={entry_e2} AND status='ACTIVE'")
      == "120000",
      sql1("SELECT amount FROM opening_fund_segments WHERE "
           f"fund_entry_id={entry_e2} AND purpose='DEPOSIT'"))
job_f4mm = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_f4mm, "import.xlsx", make_xlsx({
    "F4": [F4_H, row(F4_H, **{
        "敷金キー": "DEP-2", "賃貸契約キー": "L-1", "保管主体": "OWNER",
        "約定額": 160000, "受入累計": 160000, "返還累計": 0})]}))
declare(job_f4mm, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_f4mm)
check("F4: custodian contradicting the contract is HELD "
      "(W-CUSTODIAN-MISMATCH)",
      row_of(job_f4mm, "F4", "DEP-2").startswith("HELD")
      and "W-CUSTODIAN-MISMATCH" in errors_of(job_f4mm, "DEP-2"),
      f"{row_of(job_f4mm, 'F4', 'DEP-2')} {errors_of(job_f4mm, 'DEP-2')}")
job_f4own, res = opening_job({
    "F4": [F4_H, row(F4_H, **{
        "敷金キー": "DEP-3", "賃貸契約キー": "L-2", "保管主体": "OWNER",
        "約定額": 100000, "受入累計": 100000, "返還累計": 0})],
})
check("F4: owner-held deposit posts without any account segment",
      job_status(job_f4own) == "POSTED"
      and sql1("SELECT CONCAT(status, ':', custodian_type) FROM "
               "deposits WHERE tenant_id=1 AND migration_batch_id="
               f"{batch_of(job_f4own)}") == "HELD:OWNER",
      job_status(job_f4own))

# ==========================================================================
# F5 advance / F6 fee carryover / F7 repair unreserved.
# ==========================================================================
job_f5, res = opening_job({
    "F5": [F5_H, row(F5_H, **{
        "立替キー": "ADV-1", "業者キー": "PA-VEN",
        "費用発生月": "2026-10-01", "費用内容": "水道修繕立替",
        "歴史的支払額": 50000, "期初債権額": 20000,
        "証拠参照": "EV-ADV-1", "費用請求キー": "EXPCLM-1",
        "契约キー": "MC-1"})],
})
check("F5: advance lands expense + owner liability of the opening "
      "receivable + OPENING_TAKEN_OVER payment record",
      sql1("SELECT CONCAT(source_type, ':', amount) FROM "
           "expense_items WHERE tenant_id=1 AND "
           "source_reference='EXPCLM-1'") == "OPENING_ADVANCE:50000"
      and sql1("SELECT amount FROM expense_liabilities WHERE "
               "tenant_id=1 AND expense_item_id=(SELECT id FROM "
               "expense_items WHERE tenant_id=1 AND "
               "source_reference='EXPCLM-1')") == "20000"
      and sql1("SELECT CONCAT(entry_kind, ':', historical_paid_amount,"
               " ':', opening_receivable_amount) FROM "
               "expense_payments WHERE tenant_id=1 AND "
               "expense_item_id=(SELECT id FROM expense_items WHERE "
               "tenant_id=1 AND source_reference='EXPCLM-1')")
      == "OPENING_TAKEN_OVER:50000:20000")
job_f5dup, res = opening_job({
    "F5": [F5_H, row(F5_H, **{
        "立替キー": "ADV-2", "業者キー": "PA-VEN",
        "費用発生月": "2026-10-01", "費用内容": "水道修繕立替",
        "歴史的支払額": 51000, "期初債権額": 20000,
        "証拠参照": "EV-ADV-1", "費用請求キー": "EXPCLM-1",
        "契约キー": "MC-1"})],
})
check("F5: the same expense claim key under a second root is "
      "refused (cross-batch uniqueness, E-DUP-ROOT)",
      job_status(job_f5dup) == "POST_FAILED"
      and "E-DUP-ROOT" in errors_of(job_f5dup),
      f"{job_status(job_f5dup)} {errors_of(job_f5dup)}")

job_f6, res = opening_job({
    "F6": [F6_H, row(F6_H, **{
        "結転キー": "FEE-1", "契约キー": "MC-1",
        "対象月": "2026-11-01", "費目コード": "管理費",
        "結転額": 12000})],
})
check("F6: fee carryover lands in the first open month with the "
      "source label mapped to the frozen fee item",
      sql1("SELECT CONCAT(fee_item, ':', accrued_amount, ':', "
           "posted_month) FROM management_fee_accruals WHERE "
           "tenant_id=1 AND migration_batch_id="
           f"{batch_of(job_f6)}") == "MANAGEMENT_FEE:12000:2026-12-01",
      sql1("SELECT CONCAT(fee_item, ':', accrued_amount) FROM "
           "management_fee_accruals WHERE tenant_id=1 AND "
           f"migration_batch_id={batch_of(job_f6)}"))
job_f6bad = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_f6bad, "import.xlsx", make_xlsx({
    "F6": [F6_H, row(F6_H, **{
        "結転キー": "FEE-2", "契约キー": "MC-1",
        "対象月": "2026-11-01", "費目コード": "未知費目",
        "結転額": 1000})]}))
declare(job_f6bad, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_f6bad)
check("F6: an unmappable fee label is HELD (W-OPENING-REF)",
      row_of(job_f6bad, "F6", "FEE-2").startswith("HELD")
      and "W-OPENING-REF" in errors_of(job_f6bad, "FEE-2"),
      f"{row_of(job_f6bad, 'F6', 'FEE-2')} {errors_of(job_f6bad, 'FEE-2')}")

job_f7, res = opening_job({
    "F7": [F7_H, row(F7_H, **{
        "修繕キー": "REP-1", "業者キー": "PA-VEN",
        "費用確定日": "2026-11-20", "金額": 30000,
        "費用キー": "EXP-7", "内容": "給湯器修繕",
        "契约キー": "MC-1"})],
})
check("F7: unreserved repair lands expense + liability, no payment",
      sql1("SELECT CONCAT(source_type, ':', amount) FROM "
           "expense_items WHERE tenant_id=1 AND "
           "source_reference='EXP-7'") == "OPENING_REPAIR:30000"
      and sql1("SELECT COUNT(*) FROM expense_payments WHERE "
               "tenant_id=1 AND expense_item_id=(SELECT id FROM "
               "expense_items WHERE tenant_id=1 AND "
               "source_reference='EXP-7')") == "0")

# ==========================================================================
# F8 reserved repair / four-amount equality.
# ==========================================================================
I_CODE, I_ID = ACCTS["I"]
job_f8, res = opening_job({
    "F1": [F1_H, f1(I_CODE, 100000)],
    "F8": [F8_H, row(F8_H, **{
        "修繕キー": "REP-8", "業者キー": "PA-VEN", "費用キー": "EXP-8",
        "精算キー": "STL-8", "控除確定額": 100000, "既払額": 60000,
        "手続中額": 25000, "未払残額": 15000, "対象口座キー": I_CODE,
        "帰属根拠キー": "BK-RES-1", "内容": "外壁修繕",
        "契约キー": "MC-1"})],
})
entry_i = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={I_ID} AND source_type='OPENING_BALANCE'"))
check("F8: reserved repair lands expense(deduction) + paid record + "
      "ACTIVE reservation; the reserved sum occupies its segment",
      sql1("SELECT CONCAT(source_type, ':', amount) FROM "
           "expense_items WHERE tenant_id=1 AND "
           "source_reference='EXP-8'") == "OPENING_REPAIR:100000"
      and sql1("SELECT reserved_amount FROM expense_reservations "
               "WHERE tenant_id=1 AND status='ACTIVE' AND "
               "migration_item_id=(SELECT id FROM "
               "migration_batch_items WHERE tenant_id=1 AND "
               "source_identity_key LIKE "
               "'%REPAIR_PAYABLE_RESERVED:REP-8%')") == "40000"
      and sql1("SELECT amount FROM opening_fund_segments WHERE "
               f"fund_entry_id={entry_i} AND purpose='RESERVATION'")
      == "40000"
      and sql1("SELECT COALESCE(SUM(amount),0) FROM "
               "opening_fund_segments WHERE "
               f"fund_entry_id={entry_i} AND status='ACTIVE'")
      == "100000",
      sql1("SELECT amount FROM opening_fund_segments WHERE "
           f"fund_entry_id={entry_i} AND purpose='RESERVATION'"))
job_f8bad = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_f8bad, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(I_CODE, 100000)],
    "F8": [F8_H, row(F8_H, **{
        "修繕キー": "REP-8B", "業者キー": "PA-VEN",
        "費用キー": "EXP-8B", "精算キー": "STL-8B",
        "控除確定額": 90000, "既払額": 60000, "手続中額": 25000,
        "未払残額": 15000, "対象口座キー": I_CODE,
        "帰属根拠キー": "BK-RES-2", "内容": "外壁修繕",
        "契约キー": "MC-1"})]}))
declare(job_f8bad, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_f8bad)
check("F8: four-amount inequality is REJECTED (E-VALUE)",
      row_of(job_f8bad, "F8", "REP-8B").startswith("REJECTED")
      and "E-VALUE" in errors_of(job_f8bad, "REP-8B"),
      f"{row_of(job_f8bad, 'F8', 'REP-8B')} "
      f"{errors_of(job_f8bad, 'REP-8B')}")

# ==========================================================================
# F9 settled-unremitted + destination discipline + IM-E05 overflow.
# ==========================================================================
J_CODE, J_ID = ACCTS["J"]
job_f9, res = opening_job({
    "F1": [F1_H, f1(J_CODE, 200000)],
    "F9": [F9_H, row(F9_H, **{
        "精算キー": "STL-1", "義務連番": 1, "帰属根拠キー": "BK-R-1",
        "精算月": "2026-11-01", "未清償残額": 80000,
        "送金先当事者キー": "PA-PAY", "対象口座キー": J_CODE,
        "目的地バージョン": 1, "契约キー": "MC-1"})],
})
entry_j = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={J_ID} AND source_type='OPENING_BALANCE'"))
check("F9: settled-unremitted lands an OPEN obligation on an "
      "OPENING settlement shell; its segment is bound to the "
      "obligation",
      sql1("SELECT ro.status FROM remittance_obligations ro JOIN "
           "owner_settlements os ON os.id=ro.settlement_id WHERE "
           "os.tenant_id=1 AND os.migration_batch_id="
           f"{batch_of(job_f9)}") == "OPEN"
      and sql1("SELECT amount FROM opening_fund_segments WHERE "
               f"fund_entry_id={entry_j} AND purpose='REMITTANCE'")
      == "80000"
      and sql1("SELECT COUNT(*) FROM opening_allocations oa JOIN "
               "opening_fund_segments s ON s.id=oa.segment_id WHERE "
               f"s.fund_entry_id={entry_j} AND "
               "oa.ref_object_type='obligation'") == "1",
      sql1("SELECT ro.status FROM remittance_obligations ro JOIN "
           "owner_settlements os ON os.id=ro.settlement_id WHERE "
           "os.tenant_id=1 AND os.migration_batch_id="
           f"{batch_of(job_f9)}"))


def f9_probe(key, **over):
    base = {"精算キー": key, "義務連番": 1, "帰属根拠キー": f"BK-{key}",
            "精算月": "2026-11-01", "未清償残額": 10000,
            "送金先当事者キー": "PA-PAY", "対象口座キー": J_CODE,
            "目的地バージョン": 1, "契约キー": "MC-1"}
    base.update(over)
    job_id = mk_job("OPENING", OPENING_PLAN)
    upload(manager, job_id, "import.xlsx", make_xlsx({
        "F1": [F1_H, f1(J_CODE, 200000)],
        "F9": [F9_H, row(F9_H, **base)]}))
    declare(job_id, (("MC-1", "ITEMS_DECLARED"),))
    walk_to_approved(job_id)
    return job_id


job_unreg = f9_probe("STL-U1", **{"目的地バージョン": 99})
check("F9: unregistered destination version is HELD "
      "(W-DESTINATION-UNREGISTERED)",
      row_of(job_unreg, "F9", "STL-U1").startswith("HELD")
      and "W-DESTINATION-UNREGISTERED" in errors_of(job_unreg, "STL-U1"),
      f"{row_of(job_unreg, 'F9', 'STL-U1')} "
      f"{errors_of(job_unreg, 'STL-U1')}")
job_unconf = f9_probe("STL-U2", **{"目的地バージョン": 2})
check("F9: unconfirmed destination is HELD "
      "(W-DESTINATION-UNCONFIRMED)",
      row_of(job_unconf, "F9", "STL-U2").startswith("HELD")
      and "W-DESTINATION-UNCONFIRMED" in errors_of(job_unconf, "STL-U2"),
      f"{row_of(job_unconf, 'F9', 'STL-U2')} "
      f"{errors_of(job_unconf, 'STL-U2')}")
job_mismatch = f9_probe("STL-U3", **{"目的地バージョン": 7})
check("F9: a destination version owned by another payee is "
      "REJECTED (E-VALUE)",
      row_of(job_mismatch, "F9", "STL-U3").startswith("REJECTED")
      and "E-VALUE" in errors_of(job_mismatch, "STL-U3"),
      f"{row_of(job_mismatch, 'F9', 'STL-U3')} "
      f"{errors_of(job_mismatch, 'STL-U3')}")

E_CODE, E_ID = ACCTS["E"]
job_e05 = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_e05, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(E_CODE, 120000)],
    "F9": [F9_H, row(F9_H, **{
        "精算キー": "STL-E5", "義務連番": 1, "帰属根拠キー": "BK-E5",
        "精算月": "2026-11-01", "未清償残額": 160000,
        "送金先当事者キー": "PA-PAY", "対象口座キー": E_CODE,
        "目的地バージョン": 1, "契约キー": "MC-1"})]}))
declare(job_e05, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_e05)
check("IM-E05: a 160,000 obligation against a 120,000 root is HELD "
      "(W-SEGMENT-OVERFLOW) -- the missing 40,000 is never invented",
      row_of(job_e05, "F9", "STL-E5").startswith("HELD")
      and "W-SEGMENT-OVERFLOW" in errors_of(job_e05, "STL-E5"),
      f"{row_of(job_e05, 'F9', 'STL-E5')} {errors_of(job_e05, 'STL-E5')}")
st, body = execute(job_e05)
check("IM-E05: after posting, no obligation and no segment exist "
      "for the overflow item",
      job_status(job_e05) == "POSTED"
      and sql1("SELECT COUNT(*) FROM remittance_obligations ro JOIN "
               "owner_settlements os ON os.id=ro.settlement_id WHERE "
               "os.tenant_id=1 AND os.migration_batch_id="
               f"{batch_of(job_e05)}") == "0",
      job_status(job_e05))

# --- IM-E07 double occupation on one basis -------------------------
D2B_CODE = ACCTS["D2"][0]
# (ACCTS['D2'] was already used above for the no-F1 probe; use K's
# neighbour account J2 for the double-bind scenario instead.)
J2_CODE, J2_ID = ACCTS["J2"]
job_dbl = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_dbl, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(J2_CODE, 80000)],
    "F9": [F9_H,
           row(F9_H, **{
               "精算キー": "STL-D1", "義務連番": 1,
               "帰属根拠キー": "BK-DBL", "精算月": "2026-11-01",
               "未清償残額": 80000, "送金先当事者キー": "PA-PAY",
               "対象口座キー": J2_CODE, "目的地バージョン": 1,
               "契约キー": "MC-1"}),
           row(F9_H, **{
               "精算キー": "STL-D2", "義務連番": 1,
               "帰属根拠キー": "BK-DBL", "精算月": "2026-11-01",
               "未清償残額": 80000, "送金先当事者キー": "PA-PAY",
               "対象口座キー": J2_CODE, "目的地バージョン": 1,
               "契约キー": "MC-1"})]}))
declare(job_dbl, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_dbl)
check("IM-E07: the same 80,000 segment cannot be occupied twice -- "
      "the second bind on one basis is HELD (W-SEGMENT-OCCUPIED)",
      row_of(job_dbl, "F9", "STL-D1") == "VALID:1"
      and row_of(job_dbl, "F9", "STL-D2").startswith("HELD")
      and "W-SEGMENT-OCCUPIED" in errors_of(job_dbl, "STL-D2"),
      f"{row_of(job_dbl, 'F9', 'STL-D1')} / "
      f"{row_of(job_dbl, 'F9', 'STL-D2')} {errors_of(job_dbl, 'STL-D2')}")
st, body = execute(job_dbl)
entry_j2 = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={J2_ID} AND source_type='OPENING_BALANCE'"))
check("IM-E07: exactly one segment exists for the shared basis and "
      "the segment sum still equals the root amount",
      job_status(job_dbl) == "POSTED"
      and sql1("SELECT COUNT(*) FROM opening_fund_segments WHERE "
               f"fund_entry_id={entry_j2} AND "
               "basis_key='BK-DBL'") == "1"
      and sql1("SELECT COALESCE(SUM(amount),0) FROM "
               "opening_fund_segments WHERE "
               f"fund_entry_id={entry_j2} AND status='ACTIVE'")
      == "80000",
      job_status(job_dbl))

# ==========================================================================
# F10 remittance-unknown: three debit-evidence states.
# ==========================================================================
def f10_job(acct_code, key, status_value, basis):
    job_id = mk_job("OPENING", OPENING_PLAN)
    upload(manager, job_id, "import.xlsx", make_xlsx({
        "F1": [F1_H, f1(acct_code, 100000)],
        "F10": [F10_H, row(F10_H, **{
            "精算キー": key, "義務連番": 1, "帰属根拠キー": basis,
            "未清償残額": 50000, "保管口座キー": acct_code,
            "実行主体": "旧管理会社", "試行日": "2026-11-20",
            "銀行証拠参照": "EV-10", "出金証拠状態": status_value,
            "送金先当事者キー": "PA-PAY", "目的地バージョン": 1,
            "契约キー": "MC-1", "試行金額": 50000})]}))
    declare(job_id, (("MC-1", "ITEMS_DECLARED"),))
    walk_to_approved(job_id)
    st, body = execute(job_id)
    return job_id


def obligation_of(job_id):
    return sql1(
        "SELECT CONCAT(ro.status, ':', "
        "COALESCE(ro.debit_evidence_status, ''), ':', "
        "(ro.frozen_at IS NOT NULL)) FROM remittance_obligations ro "
        "JOIN owner_settlements os ON os.id=ro.settlement_id WHERE "
        "os.tenant_id=1 AND os.migration_batch_id="
        f"{batch_of(job_id)}")


job_f10a = f10_job(ACCTS["J3"][0], "STL-10A", "DEBIT_CONFIRMED", "BK-U-A")
check("F10: DEBIT_CONFIRMED lands an UNKNOWN obligation (frozen) "
      "with its segment declared but unbound, plus the attempt "
      "history row",
      obligation_of(job_f10a).startswith("UNKNOWN:DEBIT_CONFIRMED:1")
      and sql1("SELECT COUNT(*) FROM remittance_attempts ra JOIN "
               "remittance_obligations ro ON ro.id=ra.obligation_id "
               "JOIN owner_settlements os "
               "ON os.id=ro.settlement_id WHERE os.tenant_id=1 AND "
               f"os.migration_batch_id={batch_of(job_f10a)}") == "1"
      and sql1("SELECT COUNT(*) FROM opening_allocations oa JOIN "
               "opening_fund_segments s ON s.id=oa.segment_id JOIN "
               "fund_ledger_entries e ON e.id=s.fund_entry_id WHERE "
               f"e.fund_account_id={ACCTS['J3'][1]} AND s.basis_key='BK-U-A'")
      == "0",
      obligation_of(job_f10a))
job_f10b = f10_job(ACCTS["J4"][0], "STL-10B", "DEBIT_NOT_CONFIRMED", "BK-U-B")
check("F10: DEBIT_NOT_CONFIRMED lands UNKNOWN with the segment "
      "bound to the obligation",
      obligation_of(job_f10b).startswith("UNKNOWN:DEBIT_NOT_CONFIRMED")
      and sql1("SELECT COUNT(*) FROM opening_allocations oa JOIN "
               "opening_fund_segments s ON s.id=oa.segment_id JOIN "
               "fund_ledger_entries e ON e.id=s.fund_entry_id WHERE "
               f"e.fund_account_id={ACCTS['J4'][1]} AND s.basis_key='BK-U-B'")
      == "1",
      obligation_of(job_f10b))
job_f10c = f10_job(ACCTS["J5"][0], "STL-10C", "UNVERIFIABLE", "BK-U-C")
obl_c = sql1(
    "SELECT ro.id FROM remittance_obligations ro JOIN "
    "owner_settlements os ON os.id=ro.settlement_id WHERE "
    "os.tenant_id=1 AND os.migration_batch_id="
    f"{batch_of(job_f10c)}")
check("F10: UNVERIFIABLE lands UNKNOWN and sets the execution "
      "block (7.5 guard) in the same posting",
      obligation_of(job_f10c).startswith("UNKNOWN:UNVERIFIABLE")
      and sql1("SELECT CONCAT(reason, ':', status) FROM "
               "execution_blocks WHERE tenant_id=1 AND "
               f"obligation_id={obl_c}")
      == "REMITTANCE_UNKNOWN_UNVERIFIED:ACTIVE",
      obligation_of(job_f10c))

# ==========================================================================
# F11 unresolved matters.
# ==========================================================================
job_f11, res = opening_job({
    "F11": [F11_H, row(F11_H, **{
        "事項キー": "MT-1", "事項種別": "OTHER",
        "内容": "旧管理会社の精算書未着", "処置期限": "2027-01-31",
        "処置状態": "OPEN", "責任者キー": "2", "金額": 15000})],
})
check("F11: unresolved matter posts as a root only -- ledger "
      "amount 0, posted_amount NULL, amount_applicable=false, no "
      "cash fact",
      "POSTED|NULL|migration_batch_items|0"
      in root_by_key("UNRESOLVED:MT-1")
      and sql1("SELECT source_payload FROM migration_batch_items "
               "WHERE tenant_id=1 AND source_identity_key LIKE "
               "'%UNRESOLVED:MT-1%'").find("amount_applicable") >= 0,
      root_by_key("UNRESOLVED:MT-1"))
job_f11bad = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_f11bad, "import.xlsx", make_xlsx({
    "F11": [F11_H, row(F11_H, **{
        "事項キー": "MT-2", "事項種別": "OTHER", "内容": "担当不明事項",
        "処置期限": "2027-01-31", "処置状態": "OPEN",
        "責任者キー": "NO-SUCH-USER"})]}))
declare(job_f11bad, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_f11bad)
check("F11: an unresolvable assignee is HELD "
      "(W-ASSIGNEE-UNRESOLVED)",
      row_of(job_f11bad, "F11", "MT-2").startswith("HELD")
      and "W-ASSIGNEE-UNRESOLVED" in errors_of(job_f11bad, "MT-2"),
      f"{row_of(job_f11bad, 'F11', 'MT-2')} "
      f"{errors_of(job_f11bad, 'MT-2')}")

# ==========================================================================
# Section 7.6: declaration gate + UNKNOWN contracts.
# ==========================================================================
job_nodecl = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_nodecl, "import.xlsx", make_xlsx({
    "F3": [F3_H, row(F3_H, **{
        "請求キー": "CHG-ND", "賃貸契約キー": "L-1",
        "所属月": "2026-11-01", "費目コード": "RENT", "未収額": 1000,
        "支払期限": "2026-12-10"})]}))
walk_to_approved(job_nodecl)
st, body = execute(job_nodecl)
check("7.6: posting without the completeness declaration is "
      "refused (E-DECLARATION-MISSING) and the job stays APPROVED",
      st == 422 and "E-DECLARATION-MISSING" in detail_of(body)
      and job_status(job_nodecl) == "APPROVED",
      f"{st} {detail_of(body)} {job_status(job_nodecl)}")
declare(job_nodecl, (("MC-1", "ITEMS_DECLARED"),))
st, body = execute(job_nodecl)
check("7.6: after the declaration is registered the same job posts",
      job_status(job_nodecl) == "POSTED", job_status(job_nodecl))

H_CODE, H_ID = ACCTS["H"]
job_unk = mk_job("OPENING", OPENING_PLAN)
# The declaration precedes the upload: validation runs inside the
# upload phase, and the section 7.6 UNKNOWN rule applies there.
declare(job_unk, (("MC-1", "UNKNOWN"),))
upload(manager, job_unk, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(H_CODE, 50000)],
    "F4": [F4_H, row(F4_H, **{
        "敷金キー": "DEP-U", "賃貸契約キー": "L-1",
        "保管主体": "COMPANY", "保管口座キー": H_CODE,
        "約定額": 50000, "受入累計": 50000, "返還累計": 0})]}))
walk_to_approved(job_unk)
check("7.6: an item of a contract declared UNKNOWN is HELD "
      "(W-DECLARATION-UNKNOWN) while the F1 root stays a candidate",
      row_of(job_unk, "F4", "DEP-U").startswith("HELD")
      and "W-DECLARATION-UNKNOWN" in errors_of(job_unk, "DEP-U")
      and row_of(job_unk, "F1", H_CODE) == "VALID:1",
      f"{row_of(job_unk, 'F4', 'DEP-U')} {errors_of(job_unk, 'DEP-U')}")

# ==========================================================================
# Posting-time revalidation + INV-D atomicity.
# ==========================================================================
G_CODE, G_ID = ACCTS["G"]
job_reval = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_reval, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(G_CODE, 50000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-G1", "入金日": "2026-11-15",
        "支払人名義": "テスト", "金額": 10000, "保管口座キー": G_CODE,
        "銀行明細参照": "REF-G1"})]}))
declare(job_reval, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_reval)
sql1(f"UPDATE fund_accounts SET is_simulated=1 WHERE id={G_ID}")
st, body = execute(job_reval)
check("7.6 revalidation: an account turned simulated after "
      "validation sends the whole posting back (E-REVALIDATION)",
      job_status(job_reval) == "POST_FAILED"
      and "E-REVALIDATION" in errors_of(job_reval),
      f"{job_status(job_reval)} {errors_of(job_reval)}")
sql1(f"UPDATE fund_accounts SET is_simulated=0 WHERE id={G_ID}")

F_CODE, F_ID = ACCTS["F"]
bal_f_before = _int(sql1("SELECT balance_amount FROM fund_accounts "
                         f"WHERE id={F_ID}"))
job_atom = mk_job("OPENING", OPENING_PLAN)
upload(manager, job_atom, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(F_CODE, 100000)],
    "F9": [F9_H, row(F9_H, **{
        "精算キー": "STL-AT", "義務連番": 1, "帰属根拠キー": "BK-AT",
        "精算月": "2026-11-01", "未清償残額": 50000,
        "送金先当事者キー": "PA-PAY", "対象口座キー": F_CODE,
        "目的地バージョン": 1, "契约キー": "MC-1"})]}))
declare(job_atom, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(job_atom)
sql1(f"UPDATE remittance_destinations SET "
     f"status='PENDING_CONFIRMATION' WHERE id={DEST1_ID}")
st, body = execute(job_atom)
check("7.6 revalidation + INV-D: a destination deactivated after "
      "validation fails the posting and NOTHING lands (no entry, "
      "no balance change, no posted batch)",
      job_status(job_atom) == "POST_FAILED"
      and "E-REVALIDATION" in errors_of(job_atom)
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE "
               f"fund_account_id={F_ID}") == "0"
      and _int(sql1("SELECT balance_amount FROM fund_accounts "
                    f"WHERE id={F_ID}")) == bal_f_before
      and sql1("SELECT COUNT(*) FROM migration_batches WHERE "
               "tenant_id=1 AND status='POSTED' AND id="
               f"{batch_of(job_atom) or -1}") == "0",
      f"{job_status(job_atom)} {errors_of(job_atom)}")
sql1(f"UPDATE remittance_destinations SET status='ACTIVE' "
     f"WHERE id={DEST1_ID}")

# ==========================================================================
# Track mixing is refused at parse time.
# ==========================================================================
job_mix1 = mk_job("MASTER", MASTER_PLAN)
st, body = upload(manager, job_mix1, "import.xlsx",
                  make_xlsx({"F1": [F1_H, f1(A_CODE, 1000)]}))
check("track mix: an F sheet in a MASTER job fails the parse "
      "(E-TRACK-MIX)",
      job_status(job_mix1) == "PARSE_FAILED"
      and "E-TRACK-MIX" in errors_of(job_mix1),
      f"{job_status(job_mix1)} {errors_of(job_mix1)}")
job_mix2 = mk_job("OPENING", OPENING_PLAN)
st, body = upload(manager, job_mix2, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-9", "物件コード": "B-9", "物件名": "Mix",
        "住所": "Nagoya", "建物種別": "マンション"})]}))
check("track mix: an M sheet in an OPENING job fails the parse "
      "(E-TRACK-MIX)",
      job_status(job_mix2) == "PARSE_FAILED"
      and "E-TRACK-MIX" in errors_of(job_mix2),
      f"{job_status(job_mix2)} {errors_of(job_mix2)}")

print("B4 suite done")
