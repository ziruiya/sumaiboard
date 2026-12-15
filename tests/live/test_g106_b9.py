"""G1-06 B9 live suite: owner portal, data-return export, manual /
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


# =====================================================================
# B9 fragment A (road A: spec 18 row 18-19 journal generation /
# confirmation authority integration, F-B7-1; row 18-18 counted by
# the B7 fragment rerun -- see REPORT.md).
# New forms proven here (not covered by the B7 suite):
#   - journal generation is hq_finance ONLY: manager and executive
#     generation attempts are refused 403 (spec 18 row 18-19,
#     generation side; F-B7-1 product fix).
#   - hq_finance generation completes and journalises the fact.
#   - the export batch generated by hq_finance is confirmed by an
#     executive (confirmation side, spec 18 row 18-19).
#   - generator-side self-confirmation is refused: hq_finance (the
#     generator role) hitting the confirm endpoint is refused 403
#     (role-side refusal), and an executive who generated a batch is
#     refused in person at confirmation (409, confirmer != generator).
#     The journal-generation-level form "executive generated, so the
#     same executive confirms" cannot be constructed after the fix
#     (executive cannot generate); it is covered by the combination
#     above and disclosed in REPORT.md.
# All top-level names carry the b9a_ prefix.
# =====================================================================

B9A_GEN = f"{G106}/journal-generations"
B9A_RULES = f"{G106}/mapping-rules"
B9A_BATCHES = f"{G106}/journal-export-batches"


def b9a_ins(statement):
    sql1("SET FOREIGN_KEY_CHECKS=0; " + statement
         + "; SET FOREIGN_KEY_CHECKS=1")


def b9a_lines(period):
    return sql1(
        "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
        f"AND DATE_FORMAT(journal_date, '%Y-%m')='{period}'")


# -- fixture: one COMPANY_FUNDS-specific RENT_RECEIPT rule (executive,
# row 18-18 actor) and one rent fact in the 2028-02 period ----------
b9a_st, b9a_body = exec_c.call("POST", B9A_RULES, {
    "rule_code": f"B9A-RR-{TAG}", "source_kind": "RENT_RECEIPT",
    "fund_category": "COMPANY_FUNDS",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "effective_from": "2026-01-01",
    "summary_template": "家賃入金 {対象月}"})
check("18-19 fixture: executive registers the mapping rule used "
      "by the generation fixture (row 18-18 actor)",
      b9a_st == 201, f"{b9a_st} {b9a_body}")

B9A_ACCT = _int(sql1(
    "SELECT id FROM fund_accounts WHERE tenant_id=1 LIMIT 1"))
b9a_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'B9A-RENT-" + TAG + "', 'b9ag-" + TAG + "', "
    f"{B9A_ACCT}, 'COMPANY_FUNDS', 'RECEIPT', 'IN', 81000, '2028-02-05', "
    "'2028-02-01', 'BANK_TXN', 910001)")
B9A_FACT_ID = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND entry_code='B9A-RENT-{TAG}'"))
check("18-19 fixture: rent fact is registered for 2028-02",
      B9A_FACT_ID > 0, f"fact_id={B9A_FACT_ID}")

# -- generation authority (row 18-19, generation side) ---------------
b9a_st, b9a_body = manager.call(
    "POST", B9A_GEN, {"period_month": "2028-04"})
check("18-19: manager generation is refused 403 (generation is "
      "hq_finance only, F-B7-1)",
      b9a_st == 403, f"{b9a_st} {b9a_body}")

b9a_st, b9a_body = exec_c.call(
    "POST", B9A_GEN, {"period_month": "2028-05"})
check("18-19: executive generation is refused 403 (generation is "
      "hq_finance only, F-B7-1)",
      b9a_st == 403, f"{b9a_st} {b9a_body}")

b9a_st, b9a_body = finance.call(
    "POST", B9A_GEN, {"period_month": "2028-02"})
check("18-19: hq_finance generation succeeds and journalises the "
      "fact (1 line for 2028-02)",
      b9a_st == 200 and _int(b9a_body.get("created")) == 1
      and b9a_lines("2028-02") == "1",
      f"{b9a_st} {b9a_body} lines={b9a_lines('2028-02')}")

# -- confirmation side (row 18-19): batch generated by hq_finance,
# confirmed by executive ---------------------------------------------
b9a_st, b9a_body = finance.call("POST", B9A_BATCHES, {
    "period_month": "2028-02", "format": "GENERIC_CSV"})
B9A_BATCH1 = _int(b9a_body.get("id"))
B9A_GEN1 = sql1("SELECT generated_by FROM journal_export_batches "
                f"WHERE tenant_id=1 AND id={B9A_BATCH1}")
check("18-19: hq_finance creates the export batch for the "
      "generated period (batch generator recorded)",
      b9a_st == 200 and B9A_BATCH1 > 0 and B9A_GEN1 not in ("", "0"),
      f"{b9a_st} {b9a_body} generated_by={B9A_GEN1}")

b9a_st, b9a_body = finance.call(
    "POST", f"{B9A_BATCHES}/{B9A_BATCH1}/confirm", {})
check("18-19: the generator (hq_finance) hitting the confirm "
      "endpoint is refused 403 (confirm is executive only; "
      "generator-side self-confirmation refusal)",
      b9a_st == 403, f"{b9a_st} {b9a_body}")

b9a_st, b9a_body = manager.call(
    "POST", f"{B9A_BATCHES}/{B9A_BATCH1}/confirm", {})
check("18-19: manager confirmation is refused 403 (confirm is "
      "executive only)",
      b9a_st == 403, f"{b9a_st} {b9a_body}")

b9a_st, b9a_body = exec_c.call(
    "POST", f"{B9A_BATCHES}/{B9A_BATCH1}/confirm", {})
check("18-19: executive distinct from the generator confirms the "
      "hq_finance-generated batch (confirmer != generator)",
      b9a_st == 200
      and sql1("SELECT status FROM journal_export_batches "
               f"WHERE tenant_id=1 AND id={B9A_BATCH1}") == "CONFIRMED",
      f"{b9a_st} {b9a_body}")

# -- self-confirmation in person: an executive-generated batch cannot
# be confirmed by that same executive --------------------------------
b9a_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'B9A-RENT3-" + TAG + "', 'b9ag3-" + TAG
    + "', "
    f"{B9A_ACCT}, 'COMPANY_FUNDS', 'RECEIPT', 'IN', 82000, '2028-03-05', "
    "'2028-03-01', 'BANK_TXN', 910002)")
b9a_st, b9a_body = finance.call(
    "POST", B9A_GEN, {"period_month": "2028-03"})
check("18-19: hq_finance generation for the self-confirm fixture "
      "period 2028-03 succeeds",
      b9a_st == 200 and _int(b9a_body.get("created")) == 1,
      f"{b9a_st} {b9a_body}")

b9a_st, b9a_body = exec_c.call("POST", B9A_BATCHES, {
    "period_month": "2028-03", "format": "GENERIC_CSV"})
B9A_BATCH2 = _int(b9a_body.get("id"))
B9A_GEN2 = sql1("SELECT generated_by FROM journal_export_batches "
                f"WHERE tenant_id=1 AND id={B9A_BATCH2}")
check("18-19 fixture: executive creates a batch (its generator "
      "differs from the hq_finance-generated batch 1) for the "
      "in-person self-confirm check",
      b9a_st == 200 and B9A_BATCH2 > 0
      and B9A_GEN2 not in ("", "0") and B9A_GEN2 != B9A_GEN1,
      f"{b9a_st} {b9a_body} generated_by={B9A_GEN2} vs {B9A_GEN1}")

b9a_st, b9a_body = exec_c.call(
    "POST", f"{B9A_BATCHES}/{B9A_BATCH2}/confirm", {})
check("18-19: confirmer equal to generator is refused in person "
      "(409 E-JOURNAL-CONFIRM, confirmer != generator)",
      b9a_st == 409 and "E-JOURNAL-CONFIRM" in detail_of(b9a_body),
      f"{b9a_st} {b9a_body}")

# -- row 18-18 unproven forms (added by the successor builder): the
# B7 fragment proved creation-side refusals (new rule_code); the
# revision side (POST with an existing rule_code) and the
# immediate-effect form are added here on this fragment's own rule --
A9_REV = {
    "rule_code": f"B9A-RR-{TAG}", "source_kind": "RENT_RECEIPT",
    "fund_category": "COMPANY_FUNDS",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "effective_from": "2026-01-01",
    "summary_template": "家賃入金 改定 {対象月}"}
a9_st, a9_body = manager.call("POST", B9A_RULES, A9_REV)
check("18-18: manager revision of an existing rule is refused 403",
      a9_st == 403, f"{a9_st} {a9_body}")

a9_st, a9_body = finance.call("POST", B9A_RULES, A9_REV)
check("18-18: hq_finance revision of an existing rule is refused 403",
      a9_st == 403, f"{a9_st} {a9_body}")

a9_st, a9_body = exec_c.call("POST", B9A_RULES, A9_REV)
a9_rows = sql1(
    "SELECT COALESCE(GROUP_CONCAT(CONCAT(version, ':', status) "
    "ORDER BY version), '') FROM account_mapping_rules "
    f"WHERE tenant_id=1 AND rule_code='B9A-RR-{TAG}'")
check("18-18: executive revision takes effect immediately as ACTIVE "
      "version 2 (versioning only, no second approval)",
      a9_st == 201 and a9_body.get("version") == 2
      and a9_body.get("status") == "ACTIVE"
      and a9_rows == "1:INACTIVE,2:ACTIVE",
      f"{a9_st} {a9_body} rows={a9_rows}")
# B9 road B fragment: spec section 18 rows 18-1..18-17, 18-25..18-28
# unproven forms + X-1 common principles (M-115 / M-116 split /
# M-119 cross-tenant) + v35 completion_report_file_id round trip.
# Runs after the shared b9 header (actors: manager=2, finance=3,
# exec_c=4 executive). Check names carry the row they evidence.

G102 = "/api/rental/g102"
G105 = "/api/rental/g105"

register_template()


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


def row_id_of(job_id, key):
    return _int(sql1(
        "SELECT id FROM import_staging_rows "
        f"WHERE job_id={job_id} AND source_record_key='{esc(key)}'"))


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


# -- base fixtures: parties / building / unit / contract ------------------
P9 = ("P9-OWN", "P9-PRI", "P9-PAY", "P9-TEN", "P9-GUA", "P9-REV")
b_job, _s, _b = None, None, None
_base_job = mk_job_as(exec_c)
upload(manager, _base_job, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9", "物件コード": "BB9",
        "物件名": "B9 Building", "住所": "Nagoya 9-9",
        "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"}) for k in P9],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U9-101", "物件キー": "BB9", "部屋番号": "101",
        "所有者キー": "P9-OWN", "募集賃料": 80000})],
}))
walk_to_approved(_base_job)
_st, _bd = execute_as(_base_job, manager)
check("B9B setup: base master job posts (parties/building/unit)",
      _st == 200 and job_status(_base_job) == "POSTED",
      f"{_st} {detail_of(_bd)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B9 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('P9-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

_c_job = mk_job_as(manager)
upload(manager, _c_job, "import.xlsx", make_xlsx({
    "M5": [M5_H, m5_row("MC-9", "MC-9", **{
        "所有者キー": "P9-OWN", "精算主体キー": "P9-PRI",
        "送金先当事者キー": "P9-PAY", "料率プランコード": f"FP-{TAG}"})],
    "M5U": [M5U_H, m5u_row("CU-9", "MC-9", "U9-101")],
    "M6": [M6_H, m6_row("L-9", "L-9", **{
        "部屋キー": "U9-101", "借主キー": "P9-TEN",
        "保証人キー": "P9-GUA"})],
    "M6P": [M6P_H, m6p_row("LP-9", "L-9", "P9-TEN", "LESSEE"),
            m6p_row("LP-9G", "L-9", "P9-GUA", "GUARANTOR",
                    **{"主担当": 0})],
}))
walk_to_approved(_c_job)
_st, _bd = execute_as(_c_job, manager)
check("B9B setup: contract/lease job posts (MC-9)",
      _st == 200 and job_status(_c_job) == "POSTED",
      f"{_st} {detail_of(_bd)}")

# ==========================================================================
# 18-1 import job creation / file reception: role denial forms
# ==========================================================================
st, body = finance.call("POST", f"{G106}/jobs", {
    "job_code": f"B9-{uuid.uuid4().hex[:8]}", "plan_id": MASTER_PLAN,
    "track": "MASTER", "source_system": SYSTEM, "source_namespace": NS,
    "source_description": "x", "template_code": TEMPLATE_CODE,
    "template_version": 1, "file_set": {"files": []}})
check("B9B 18-1: hq_finance cannot create an import job (403, "
      "implementation gate g106_write)", st == 403, f"{st}")

_j1 = mk_job_as(manager)
st, body = upload(finance, _j1, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-F", "物件コード": "BB9-F",
        "物件名": "F Building", "住所": "Nagoya 1-2",
        "建物種別": "マンション"})]}))
check("B9B 18-1: hq_finance cannot upload a source file to a job "
      "(403)", st == 403, f"{st}")

# ==========================================================================
# 18-2 / 18-3 + M-115: PRECHECK vs VALIDATED split
# ==========================================================================
_j2 = mk_job_as(manager)
upload(manager, _j2, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-V", "物件コード": "BB9-V",
        "物件名": "V Building", "住所": "Nagoya 3-4",
        "建物種別": "マンション"})]}))
check("B9B 18-3 setup: manager upload validation records "
      "validated_by=2",
      sql1("SELECT validated_by FROM onboarding_import_jobs "
           f"WHERE id={_j2}") == "2",
      sql1("SELECT CONCAT(COALESCE(validated_by,'N'),':',"
           "COALESCE(prechecked_by,'N')) FROM onboarding_import_jobs "
           f"WHERE id={_j2}"))
st, body = finance.call("POST", f"{G106}/jobs/{_j2}/validate", {})
check("B9B 18-2/M-115: an hq_finance validation run is a PRECHECK "
      "and never creates VALIDATED (validated_by stays 2, "
      "prechecked_by becomes 3)",
      st == 200 and body.get("validation_kind") == "PRECHECK"
      and sql1("SELECT validated_by FROM onboarding_import_jobs "
               f"WHERE id={_j2}") == "2"
      and sql1("SELECT prechecked_by FROM onboarding_import_jobs "
               f"WHERE id={_j2}") == "3",
      f"{st} {body.get('validation_kind')}")
st, body = exec_c.call("POST", f"{G106}/jobs/{_j2}/validate", {})
check("B9B 18-3/M-115 (implementation form): an executive validation "
      "run is recorded as VALIDATED with validated_by=4",
      st == 200 and body.get("validation_kind") == "VALIDATED"
      and sql1("SELECT validated_by FROM onboarding_import_jobs "
               f"WHERE id={_j2}") == "4",
      f"{st} {body.get('validation_kind')}")

# ==========================================================================
# 18-4 disposition (normal): role denial + amount immutability
# ==========================================================================
M2_STATE_H = M2_H + ["管理状態", "占有状態"]
_j4 = mk_job_as(exec_c)
upload(manager, _j4, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-D", "物件コード": "BB9-D",
        "物件名": "D Building", "住所": "Nagoya 5-6",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "P9-D1", "当事者コード": "P9-D1", "区分": "個人",
        "氏名／法人名": "D1 Taro"})],
    "M2": [M2_STATE_H, row(M2_H, **{
        "部屋キー": "U9-D1", "物件キー": "BB9-D", "部屋番号": "301",
        "所有者キー": "P9-D1", "募集賃料": 80000}) + ["管理中", "入居中"]],
}))
_r4 = row_id_of(_j4, "U9-D1")
check("B9B 18-4 setup: W-STATUS-REF row is HELD before disposition",
      row_of(_j4, "M2", "U9-D1") == "HELD:0"
      and "W-STATUS-REF" in errors_of(_j4, "U9-D1"),
      row_of(_j4, "M2", "U9-D1"))
_pay_before = sql1("SELECT normalized_payload FROM import_staging_rows "
                   f"WHERE id={_r4}")
st, body = finance.call(
    "POST", f"{G106}/jobs/{_j4}/rows/{_r4}/disposition",
    {"disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("B9B 18-4: disposition by hq_finance refused (403, "
      "manager-only endpoint)", st == 403, f"{st}")
st, body = exec_c.call(
    "POST", f"{G106}/jobs/{_j4}/rows/{_r4}/disposition",
    {"disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("B9B 18-4: disposition by executive refused (403, manager "
      "is the disposition role)", st == 403, f"{st}")
st, body = manager.call(
    "POST", f"{G106}/jobs/{_j4}/rows/{_r4}/disposition",
    {"disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("B9B 18-4: manager ACCEPT disposition releases the HELD row "
      "and cannot change amounts (payload rent unchanged)",
      st == 200 and row_of(_j4, "M2", "U9-D1").endswith(":1")
      and sql1("SELECT normalized_payload FROM import_staging_rows "
               f"WHERE id={_r4}") == _pay_before,
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-5 disposition (source-mapping choice): role denial
# ==========================================================================
_bld_id = _int(sql1("SELECT id FROM buildings WHERE tenant_id=1 "
                    "AND building_code='BB9'"))
_j5 = mk_job_as(exec_c)
upload(manager, _j5, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-M", "物件コード": "BB9",
        "物件名": "B9 Building", "住所": "Nagoya 9-9",
        "建物種別": "マンション"})]}))
_r5 = row_id_of(_j5, "BB9-M")
st, body = finance.call(
    "POST", f"{G106}/jobs/{_j5}/rows/{_r5}/disposition",
    {"disposition": "MAP_TO_EXISTING",
     "target_error_codes": ["E-DUP-BIZKEY"],
     "existing_entity_ref": {"entity_type": "BUILDING",
                             "entity_id": _bld_id}})
check("B9B 18-5: MAP_TO_EXISTING disposition by hq_finance refused "
      "(403)", st == 403, f"{st}")
st, body = manager.call(
    "POST", f"{G106}/jobs/{_j5}/rows/{_r5}/disposition",
    {"disposition": "MAP_TO_EXISTING",
     "target_error_codes": ["E-DUP-BIZKEY"],
     "existing_entity_ref": {"entity_type": "BUILDING",
                             "entity_id": _bld_id}})
check("B9B 18-5: manager records the mapping disposition; the row "
      "stays non-candidate until executive approval",
      st == 200 and row_of(_j5, "M1", "BB9-M") == "REJECTED:0",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-6 dry run: role denial / executive form
# ==========================================================================
st, body = finance.call("POST", f"{G106}/jobs/{_j2}/dry-run", {})
check("B9B 18-6: dry run by hq_finance refused (403, "
      "implementation gate g106_write)", st == 403, f"{st}")
st, body = exec_c.call("POST", f"{G106}/jobs/{_j2}/dry-run", {})
check("B9B 18-6: dry run by executive succeeds",
      st == 200, f"{st} {detail_of(body)}")

# ==========================================================================
# 18-7 formal import approval: role denial
# ==========================================================================
_j7 = mk_job_as(manager)
upload(manager, _j7, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-A", "物件コード": "BB9-A",
        "物件名": "A Building", "住所": "Nagoya 7-8",
        "建物種別": "マンション"})]}))
for _state in ("DRY_RUNNING", "DRY_RUN_DONE", "APPROVAL_PENDING"):
    transition(_j7, _state)
st, body = transition(_j7, "APPROVED", client=finance)
check("B9B 18-7: approval transition by hq_finance refused (403)",
      st == 403, f"{st} {detail_of(body)}")

# ==========================================================================
# 18-8 POSTED execution: role denial
# ==========================================================================
walk_to_approved(_j7)
st, body = execute_as(_j7, finance)
check("B9B 18-8: execute-posting by hq_finance refused (403)",
      st == 403, f"{st} {detail_of(body)}")
st, body = execute_as(_j7, manager)
check("B9B 18-8 setup: manager executes the approved job to POSTED",
      st == 200 and job_status(_j7) == "POSTED",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-9 OPENING correction: approver != registrar (registrar=executive
# form) + role denial
# ==========================================================================
_ac9 = f"AC9-{TAG}"
mk_account_as(_ac9, "2222222")
_j9 = mk_job_as(exec_c, track="OPENING", plan_id=OPENING_PLAN)
upload(manager, _j9, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(_ac9, 50000)]}))
declare(_j9, (("MC-9", "ITEMS_DECLARED"),))
walk_to_approved(_j9)
st, body = execute_as(_j9, manager)
_b9 = _int(batch_of(_j9))
_r9 = _int(sql1("SELECT id FROM migration_batch_items "
                "WHERE tenant_id=1 AND item_role='ROOT' "
                f"AND batch_id={_b9}"))
check("B9B 18-9 setup: OPENING job registered by executive posts",
      st == 200 and job_status(_j9) == "POSTED" and _b9 > 0,
      f"{st} {detail_of(body)}")
st, body = finance.call("POST", f"{G106}/opening-corrections", {
    "batch_id": _b9, "root_item_id": _r9, "corrected_amount": 60000,
    "reason": "b9b probe"})
check("B9B 18-9: opening correction by hq_finance refused (403, "
      "executive endpoint)", st == 403, f"{st}")
st, body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": _b9, "root_item_id": _r9, "corrected_amount": 60000,
    "reason": "b9b probe"})
check("B9B 18-9: opening correction by the job registrar himself "
      "refused (E-CORRECTION-APPROVER, approver != registrar)",
      st == 409 and "E-CORRECTION-APPROVER" in detail_of(body),
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-10 MASTER correction proposal: role denial + manager form
# ==========================================================================
_root_pay = _int(sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    "AND source_identity_key LIKE '%PARTY:P9-PAY%'"))
st, body = finance.call(
    "POST", f"{G106}/registry/roots/{_root_pay}/corrections",
    {"kind": "CORRECTION", "after_payload_hash": "b" * 64,
     "job_id": _base_job})
check("B9B 18-10: MASTER correction by hq_finance refused (403)",
      st == 403, f"{st}")
st, body = manager.call(
    "POST", f"{G106}/registry/roots/{_root_pay}/corrections",
    {"kind": "CORRECTION", "after_payload_hash": "b" * 64,
     "job_id": _base_job})
check("B9B 18-10: manager appends a MASTER correction (seq advances)",
      st in (200, 201)
      and sql1("SELECT COALESCE(MAX(correction_seq),0) "
               "FROM master_source_corrections WHERE tenant_id=1 "
               f"AND root_registry_id={_root_pay}") == "1",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-11 registration revocation: role denial forms
# ==========================================================================
_root_rev = _int(sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    "AND source_identity_key LIKE '%PARTY:P9-REV%'"))
st, body = finance.call(
    "POST", f"{G106}/registry/roots/{_root_rev}/revoke",
    {"reason": "b9b probe", "layer": "MAPPING"})
check("B9B 18-11: revocation by hq_finance refused (403)",
      st == 403, f"{st}")
st, body = manager.call(
    "POST", f"{G106}/registry/roots/{_root_rev}/revoke",
    {"reason": "b9b probe", "layer": "MAPPING"})
check("B9B 18-11: revocation by manager refused (403, executive "
      "approval role)", st == 403, f"{st}")
st, body = exec_c.call(
    "POST", f"{G106}/registry/roots/{_root_rev}/revoke",
    {"reason": "registered in error", "layer": "MAPPING"})
check("B9B 18-11: revocation approver == the job registrar himself "
      "refused (E-REVOCATION-APPROVER, approver != registrar; the "
      "P9-REV root was registered by an executive-created job)",
      st == 409 and "E-REVOCATION-APPROVER" in detail_of(body),
      f"{st} {detail_of(body)}")
_j11 = mk_job_as(manager)
upload(manager, _j11, "import.xlsx", make_xlsx({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "P9-RV2", "当事者コード": "P9-RV2",
        "区分": "個人", "氏名／法人名": "RV2 Taro"})]}))
walk_to_approved(_j11)
execute_as(_j11, manager)
_root_rev2 = _int(sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    "AND source_identity_key LIKE '%PARTY:P9-RV2%'"))
st, body = exec_c.call(
    "POST", f"{G106}/registry/roots/{_root_rev2}/revoke",
    {"reason": "registered in error", "layer": "MAPPING"})
check("B9B 18-11: executive revokes a registration whose registrar "
      "was the manager (approver != registrar satisfied)",
      st == 200
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={_root_rev2}") == "REVOKED",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-12 batch reversal: role denial forms
# ==========================================================================
st, body = manager.call(
    "POST", f"{G106}/opening-batches/{_b9}/reverse",
    {"reason": "b9b probe"})
check("B9B 18-12: batch reversal by manager refused (403, "
      "executive endpoint)", st == 403, f"{st}")
st, body = finance.call(
    "POST", f"{G106}/opening-batches/{_b9}/reverse",
    {"reason": "b9b probe"})
check("B9B 18-12: batch reversal by hq_finance refused (403)",
      st == 403, f"{st}")

# ==========================================================================
# 18-13 + M-116 split: confirmer != posted_by and != requested_by
# proven as separate conjuncts
# ==========================================================================
def opening_f1_job(creator, executor, acct_code, amount):
    mk_account_as(acct_code, "3333333")
    jid = mk_job_as(creator, track="OPENING", plan_id=OPENING_PLAN)
    upload(manager, jid, "import.xlsx", make_xlsx({
        "F1": [F1_H, f1(acct_code, amount)]}))
    declare(jid, (("MC-9", "ITEMS_DECLARED"),))
    walk_to_approved(jid)
    execute_as(jid, executor)
    return jid


def reconcile_report(jid):
    st, body = manager.call("POST", f"{G106}/jobs/{jid}/reconcile", {})
    rep = (body.get("report") or {}).get("id", -1) \
        if isinstance(body, dict) else -1
    return st, _int(rep)


# Job A: requested_by=manager(2), posted_by=executive(4).
_jA = opening_f1_job(manager, exec_c, f"ACA-{TAG}", 70000)
st, _repA = reconcile_report(_jA)
st, body = exec_c.call(
    "POST", f"{G106}/jobs/{_jA}/reconcile/confirm",
    {"report_id": _repA})
check("B9B 18-13/M-116(a): reconciliation confirm by the posting "
      "executor refused on the posted_by conjunct alone "
      "(E-RECONCILER-QUALIFICATION: posted_by)",
      st == 403 and "posted_by" in detail_of(body),
      f"{st} {detail_of(body)}")
# Job B: requested_by=executive(4), posted_by=manager(2).
_jB = opening_f1_job(exec_c, manager, f"ACB-{TAG}", 80000)
st, _repB = reconcile_report(_jB)
st, body = exec_c.call(
    "POST", f"{G106}/jobs/{_jB}/reconcile/confirm",
    {"report_id": _repB})
check("B9B 18-13/M-116(b): reconciliation confirm by the job "
      "registrar refused on the requested_by conjunct alone "
      "(E-RECONCILER-QUALIFICATION: requested_by)",
      st == 403 and "requested_by" in detail_of(body),
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-14 parallel run decision: role denial + executive form
# ==========================================================================
st, body = manager.call("POST", f"{G106}/parallel-runs", {
    "plan_id": MASTER_PLAN, "target_month": "2027-02"})
_run14 = body.get("id", -1) if isinstance(body, dict) else -1
check("B9B 18-14 setup: manager creates a parallel run",
      st == 201 and _int(_run14) > 0, f"{st} {detail_of(body)}")
st, body = manager.call(
    "POST", f"{G106}/parallel-runs/{_run14}/decisions",
    {"decision": "EXTEND"})
check("B9B 18-14: parallel-run decision by manager refused (403, "
      "executive decision role)", st == 403, f"{st}")
st, body = exec_c.call(
    "POST", f"{G106}/parallel-runs/{_run14}/decisions",
    {"decision": "EXTEND"})
check("B9B 18-14: executive records the EXTEND decision",
      st in (200, 201)
      and sql1("SELECT COUNT(*) FROM parallel_run_decisions "
               "WHERE tenant_id=1 AND decision='EXTEND' "
               f"AND parallel_run_id={_int(_run14)}") == "1",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-15 fund account registration: executive-only denial forms
# ==========================================================================
for _client, _who in ((manager, "manager"), (finance, "hq_finance")):
    st, body = _client.call("POST", f"{G103}/fund-accounts", {
        "account_code": f"ACX-{TAG}-{_who[:3]}", "account_name": "x",
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY",
        "bank_account_number": "4444444", "bank_account_holder": "X",
        "capabilities": ["CAN_COLLECT"]})
    check(f"B9B 18-15: fund account creation by {_who} refused "
          "(403, executive-only per frozen 5.5)", st == 403, f"{st}")

# ==========================================================================
# 18-16 remittance destination: register (hq_finance) / confirm
# (executive) split in the section-18 context
# ==========================================================================
_ten_id = _int(party_id("P9-TEN"))
st, body = manager.call("POST", f"{G102}/remittance-destinations", {
    "payee_party_id": _ten_id, "bank_code": "0001",
    "branch_code": "001", "bank_account_type": "ORDINARY",
    "bank_account_number": "7654321", "bank_account_holder": "Ten",
    "effective_from": "2026-01-01"})
check("B9B 18-16: destination registration by manager refused "
      "(403, hq_finance role)", st == 403, f"{st}")
st, body = finance.call("POST", f"{G102}/remittance-destinations", {
    "payee_party_id": _ten_id, "bank_code": "0001",
    "branch_code": "001", "bank_account_type": "ORDINARY",
    "bank_account_number": "7654321", "bank_account_holder": "Ten",
    "effective_from": "2026-01-01"})
_dest16 = body.get("id", -1) if isinstance(body, dict) else -1
check("B9B 18-16: hq_finance registers a destination "
      "(PENDING_CONFIRMATION)",
      st == 201 and _int(_dest16) > 0
      and sql1("SELECT status FROM remittance_destinations "
               f"WHERE id={_int(_dest16)}") == "PENDING_CONFIRMATION",
      f"{st} {detail_of(body)}")
st, body = finance.call(
    "POST", f"{G102}/remittance-destinations/{_int(_dest16)}/confirm",
    {})
check("B9B 18-16: destination confirmation by the registrar "
      "(hq_finance) refused (403, executive confirm role)",
      st == 403, f"{st}")
_dest16_ver = _int(sql1(
    "SELECT version FROM remittance_destinations "
    f"WHERE id={_int(_dest16)}"))
st, body = exec_c.call(
    "POST", f"{G102}/remittance-destinations/{_int(_dest16)}/confirm",
    {"version": _dest16_ver})
check("B9B 18-16: executive confirms the destination (ACTIVE, "
      "confirmer != registrar)",
      st == 200
      and sql1("SELECT status FROM remittance_destinations "
               f"WHERE id={_int(_dest16)}") == "ACTIVE",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-17 UNVERIFIABLE guard release: executive-only denial forms
# ==========================================================================
_ac17 = f"ACU-{TAG}"
mk_account_as(_ac17, "5555555")
_j17 = mk_job_as(manager, track="OPENING", plan_id=OPENING_PLAN)
upload(manager, _j17, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(_ac17, 100000)],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-9U", "義務連番": 1, "帰属根拠キー": "BK-9U",
        "未清償残額": 50000, "保管口座キー": _ac17,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-9U", "出金証拠状態": "UNVERIFIABLE",
        "送金先当事者キー": "P9-PAY", "目的地バージョン": 1,
        "契约キー": "MC-9", "試行金額": 50000})]}))
declare(_j17, (("MC-9", "ITEMS_DECLARED"),))
walk_to_approved(_j17)
st, body = execute_as(_j17, manager)
_blk = _int(sql1(
    "SELECT eb.id FROM execution_blocks eb "
    "JOIN remittance_obligations ro ON ro.id=eb.obligation_id "
    "JOIN owner_settlements os ON os.id=ro.settlement_id "
    "WHERE os.tenant_id=1 AND eb.status='ACTIVE' "
    f"AND os.migration_batch_id={_int(batch_of(_j17))}"))
check("B9B 18-17 setup: UNVERIFIABLE posting sets an ACTIVE "
      "execution block (7.5 guard)",
      st == 200 and _blk > 0, f"{st} block={_blk}")
for _client, _who in ((finance, "hq_finance"), (manager, "manager")):
    st, body = _client.call(
        "POST", f"{G105}/execution-blocks/{_blk}/release",
        {"reason": "b9b probe"})
    check(f"B9B 18-17: guard release by {_who} refused (403, "
          "executive-only release)", st == 403, f"{st}")

# ==========================================================================
# 18-25 plan creation / approval: role denial forms
# ==========================================================================
st, body = finance.call("POST", f"{G106}/plans", {
    "plan_code": f"PB9-{TAG}", "customer_name": "B9B KK",
    "cutoff_date": "2026-11-30", "first_open_month": "2026-12-01",
    "required_scopes": {"BUILDING": {
        "status": "REQUIRED", "identity_keys": ["BLD-1"]}}})
check("B9B 18-25: plan creation by hq_finance refused (403)",
      st == 403, f"{st}")
st, body = manager.call("POST", f"{G106}/plans", {
    "plan_code": f"PB9-{TAG}", "customer_name": "B9B KK",
    "cutoff_date": "2026-11-30", "first_open_month": "2026-12-01",
    "required_scopes": {"BUILDING": {
        "status": "REQUIRED", "identity_keys": ["BLD-1"]}}})
_plan25 = body.get("id", -1) if isinstance(body, dict) else -1
st2, body2 = manager.call(
    "POST", f"{G106}/plans/{_int(_plan25)}/approve", {})
check("B9B 18-25: plan approval by manager refused (403, "
      "executive approval role)",
      st == 201 and st2 == 403, f"create={st} approve={st2}")
st, body = exec_c.call(
    "POST", f"{G106}/plans/{_int(_plan25)}/approve", {})
check("B9B 18-25: executive approves the manager-created plan",
      st == 200
      and sql1("SELECT status FROM onboarding_plans "
               f"WHERE id={_int(_plan25)}") == "IN_PROGRESS",
      f"{st} {detail_of(body)}")

# ==========================================================================
# 18-26 scope change: the prior approval does not carry over to a
# changed plan version (approval package binds required_scopes)
# ==========================================================================
_plan26 = mk_plan(f"P26-{TAG}", "2026-03-31", "2026-04-01")
_j26 = mk_job_as(manager, plan_id=_plan26)
upload(manager, _j26, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-S", "物件コード": "BB9-S",
        "物件名": "S Building", "住所": "Nagoya 2-3",
        "建物種別": "マンション"})]}))
for _state in ("DRY_RUNNING", "DRY_RUN_DONE", "APPROVAL_PENDING"):
    transition(_j26, _state)
sql1("UPDATE onboarding_plans SET required_scopes = "
     "'{\"BUILDING\": {\"status\": \"REQUIRED\", "
     "\"identity_keys\": [\"BLD-2\"]}}' "
     f"WHERE id={_plan26}")
st, body = transition(_j26, "APPROVED", client=exec_c)
check("B9B 18-26: after a required_scopes change the pending "
      "approval does not carry over (409 E-APPROVAL-EXPIRED, job "
      "becomes APPROVAL_EXPIRED = re-approval required)",
      st == 409 and "E-APPROVAL-EXPIRED" in detail_of(body)
      and job_status(_j26) == "APPROVAL_EXPIRED",
      f"{st} {detail_of(body)} {job_status(_j26)}")

# ==========================================================================
# 18-27 qualification recovery: role denial form
# ==========================================================================
st, body = manager.call("POST", f"{G106}/plans/{_plan26}/recover",
                        {"correction_actor_id": 2})
check("B9B 18-27: plan recovery by manager refused (403, "
      "executive recovery-confirmation role)", st == 403, f"{st}")

# ==========================================================================
# 18-28 job cancellation / POST_UNKNOWN disposition: forms
# ==========================================================================
_j28 = mk_job_as(manager)
st, body = transition(_j28, "CANCELLED")
check("B9B 18-28: the registrant (manager) cancels a job before "
      "the serialisation point (RECEIVED -> CANCELLED)",
      st == 200 and job_status(_j28) == "CANCELLED",
      f"{st} {detail_of(body)}")
_j28b = mk_job_as(manager)
st, body = transition(_j28b, "CANCELLED", client=finance)
check("B9B 18-28: cancellation by hq_finance refused (403)",
      st == 403, f"{st}")
st, body = transition(_j7, "CANCELLED")
check("B9B 18-28: cancellation after POSTED is refused (no "
      "CANCELLED edge from POSTED, section 2.3)",
      st == 409 and job_status(_j7) == "POSTED",
      f"{st} {detail_of(body)}")
st, body = finance.call(
    "POST", f"{G106}/jobs/{_j7}/resolve-post-unknown", {})
check("B9B 18-28: POST_UNKNOWN disposition by hq_finance refused "
      "(403)", st == 403, f"{st}")

# ==========================================================================
# M-119 cross-tenant: tenant-2 objects are invisible to tenant-1
# actors in the section-18 surface
# ==========================================================================
sql1("INSERT INTO onboarding_plans (tenant_id, plan_code, "
     "customer_name, cutoff_date, first_open_month, required_scopes, "
     "status) VALUES (2, 'T2-B9B', 'Tenant2 KK', '2026-11-30', "
     "'2026-12-01', '{}', 'DRAFT')")
_t2plan = _int(sql1("SELECT id FROM onboarding_plans "
                    "WHERE tenant_id=2 AND plan_code='T2-B9B'"))
sql1("INSERT INTO onboarding_import_jobs (tenant_id, job_code, "
     "plan_id, track, source_system, source_namespace, "
     "source_description, template_code, template_version, file_set, "
     f"status) VALUES (2, 'T2JOB-B9B', {_t2plan}, 'MASTER', "
     f"'{SYSTEM}', '{NS}', 'tenant2 fixture', '{TEMPLATE_CODE}', 1, "
     "'{\"files\": []}', 'RECEIVED')")
_t2job = _int(sql1("SELECT id FROM onboarding_import_jobs "
                   "WHERE tenant_id=2 AND job_code='T2JOB-B9B'"))
st, body = manager.call("GET", f"{G106}/plans/{_t2plan}")
check("B9B M-119: another tenant's plan is not readable (404)",
      st == 404, f"{st}")
st, body = manager.call("GET", f"{G106}/jobs/{_t2job}")
check("B9B M-119: another tenant's job is not readable (404)",
      st == 404, f"{st}")
st, body = manager.call("POST", f"{G106}/jobs/{_t2job}/transition",
                        {"to_status": "CANCELLED"})
check("B9B M-119: another tenant's job cannot be operated (404)",
      st == 404, f"{st}")

# ==========================================================================
# v35: completion_report_file_id column + round trip through the
# authorised export path
# ==========================================================================
_col = sql1("SELECT CONCAT(COLUMN_TYPE, ':', IS_NULLABLE) "
            "FROM information_schema.COLUMNS WHERE "
            "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='onboarding_plans' "
            "AND COLUMN_NAME='completion_report_file_id'")
check("B9B v35-1: onboarding_plans.completion_report_file_id "
      "exists as BIGINT NULL (same type as the other FILE_ID "
      "columns)", _col == "bigint:YES", _col)

_j35 = mk_job_as(manager)
upload(manager, _j35, "import.xlsx", make_xlsx({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "BB9-R", "物件コード": "BB9-R",
        "物件名": "R Building", "住所": "Nagoya 4-5",
        "建物種別": "マンション"})]}))
_file35 = _int(sql1(
    "SELECT file_id FROM file_links WHERE tenant_id=1 "
    "AND entity_type='IMPORT_JOB' "
    f"AND entity_id={_j35} ORDER BY id LIMIT 1"))
sql1("UPDATE onboarding_plans SET completion_report_file_id="
     f"{_file35} WHERE id={_plan26}")
check("B9B v35-2 setup: a stored file is registered as the plan "
      "completion report (column accepts the FILE_ID value)",
      _file35 > 0
      and sql1("SELECT completion_report_file_id FROM "
               f"onboarding_plans WHERE id={_plan26}") == str(_file35),
      f"file={_file35}")

finance.call("POST", f"{G106}/export-classifications/seed", {})
exec_c.call("POST", f"{G106}/export-classifications/bulk-approve", {})
st, body = finance.call("POST", f"{G106}/export-packages", {
    "package_code": f"B9B-{TAG}-RT", "reason": "b9b v35 round trip",
    "designated_downloader_id": 3})
_pkg35 = body.get("id", -1) if isinstance(body, dict) else -1
exec_c.call("POST", f"{G106}/export-packages/{_int(_pkg35)}/approve",
            {})
st, body = finance.call(
    "POST", f"{G106}/export-packages/{_int(_pkg35)}/generate", {})
_pinned = sql1("SELECT pinned_file_ids FROM export_packages "
               f"WHERE id={_int(_pkg35)}") or ""
check("B9B v35-2: the completion report file is collected into "
      "the return package through EXPORT_FILE_ID_COLUMNS "
      "(onboarding_plans row of the section 21.2 registry)",
      st == 200 and str(_file35) in _pinned,
      f"{st} pinned={_pinned[:120]}")


def raw_download35(client, pkg_id):
    req = urllib.request.Request(
        h.BASE + f"{G106}/export-packages/{pkg_id}/download",
        data=b"{}", method="POST")
    req.add_header("X-Requested-With", "XMLHttpRequest")
    req.add_header("Origin", h.BASE)
    req.add_header("Content-Type", "application/json")
    try:
        with client.opener.open(req, timeout=h.HTTP_TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


st, raw = raw_download35(exec_c, _int(_pkg35))
check("B9B v35-2: download of the package by a non-designated "
      "user refused (E-EXPORT-DOWNLOADER)",
      st == 403 and b"E-EXPORT-DOWNLOADER" in raw, f"{st}")
sql1("UPDATE auth_sessions SET step_up_at = "
     "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR) "
     "WHERE user_id=3 AND revoked_at IS NULL")
st, raw = raw_download35(finance, _int(_pkg35))
_csv_ok = False
if st == 200 and raw[:2] == b"PK":
    _zf = __import__("zipfile").ZipFile(io.BytesIO(raw))
    _names = _zf.namelist()
    _csv_name = [n for n in _names if n.endswith("onboarding_plans.csv")]
    if _csv_name:
        _csv_ok = str(_file35) in _zf.read(_csv_name[0]).decode(
            "utf-8", "replace")
check("B9B v35-2: the designated downloader retrieves the package "
      "through the authorised path and the archived "
      "onboarding_plans.csv carries the completion_report_file_id",
      st == 200 and _csv_ok, f"{st} csv_ok={_csv_ok}")

# ==========================================================================
# 18-27 separation forms (appendix): recovery confirmer != correction
# performer, and the zero-difference re-reconciliation precondition,
# proven as separate gates on a SUSPENDED plan
# ==========================================================================
_plan27 = mk_plan(f"P27-{TAG}", "2026-03-31", "2026-04-01")
sql1("UPDATE onboarding_plans SET status='SUSPENDED' "
     f"WHERE id={_plan27}")
st, body = exec_c.call("POST", f"{G106}/plans/{_plan27}/recover",
                       {"correction_actor_id": 4})
check("B9B 18-27/M-116-form: recovery confirmer == correction "
      "performer refused (E-RECOVERY-QUALIFICATION)",
      st == 403 and "E-RECOVERY-QUALIFICATION" in detail_of(body),
      f"{st} {detail_of(body)}")
st, body = exec_c.call("POST", f"{G106}/plans/{_plan27}/recover",
                       {"correction_actor_id": 2})
check("B9B 18-27: recovery without a confirmed zero-difference "
      "re-reconciliation refused (E-RECOVERY-PRECONDITION)",
      st == 422 and "E-RECOVERY-PRECONDITION" in detail_of(body),
      f"{st} {detail_of(body)}")
check("B9B 18-27: plan remains SUSPENDED after both refusals",
      sql1("SELECT status FROM onboarding_plans "
           f"WHERE id={_plan27}") == "SUSPENDED",
      sql1("SELECT status FROM onboarding_plans "
           f"WHERE id={_plan27}"))
st, body = manager.call("GET", f"{G106}/plans/{_plan26}")
check("B9B v35-2: the plan surface reads back "
      "completion_report_file_id (API readback, not only SQL)",
      st == 200 and str(body.get("completion_report_file_id"))
      == str(_file35),
      f"{st} value={body.get('completion_report_file_id')}")
# =====================================================================
# B9 fragment C (spec 18 rows 18-20..18-24, 18-29, 18-30 + 19-7, 19-8).
# New unproven forms only; forms already proven by the B8 suite are
# counted by rerunning the B8 fragment, not rewritten here.
# All top-level names carry the c9_ prefix. Header provides:
# manager (user 2), finance (user 3, hq_finance), exec_c (guest,
# executive), check/sql1/esc/_int/detail_of, G106, TAG, mk_job,
# MASTER_PLAN.
# =====================================================================
import subprocess as _c9_sp
import urllib.request as _c9_req
import urllib.error as _c9_err

C9_PORTAL = f"{G106}/portal"
C9_STORE_CONTAINER = h.APP_CONTAINER.replace(
    "-app", "-anchorstore") if h.APP_CONTAINER.endswith("-app") \
    else "sumaiboard-g106b9c-anchorstore"


def c9_ins(statement):
    sql1("SET FOREIGN_KEY_CHECKS=0; " + statement
         + "; SET FOREIGN_KEY_CHECKS=1")


def c9_docker(*args):
    return _c9_sp.run(["docker", *args], capture_output=True, text=True,
                      timeout=120)


# ---------------------------------------------------------------------
# Fixtures: two fictional landlords + contracts (B8 fragment A form).
# ---------------------------------------------------------------------
C9_P1_CODE = f"C9P1-{TAG}"
C9_P2_CODE = f"C9P2-{TAG}"
c9_ins(f"""INSERT INTO parties (tenant_id, party_code, party_type,
         display_name, status, created_by, updated_by)
         VALUES (1, '{C9_P1_CODE}', 'INDIVIDUAL', 'C9 Fictional Owner 1',
                 'ACTIVE', 4, 4),
                (1, '{C9_P2_CODE}', 'INDIVIDUAL', 'C9 Fictional Owner 2',
                 'ACTIVE', 4, 4)""")
C9_P1 = _int(sql1(f"SELECT id FROM parties WHERE party_code='{C9_P1_CODE}'"))
C9_P2 = _int(sql1(f"SELECT id FROM parties WHERE party_code='{C9_P2_CODE}'"))
check("C9-FIX: fictional landlord parties exist", C9_P1 > 0 and C9_P2 > 0,
      f"{C9_P1} {C9_P2}")

C9_C1_CODE = f"C9C1-{TAG}"
C9_C2_CODE = f"C9C2-{TAG}"
c9_ins(f"""INSERT INTO management_contracts (tenant_id, contract_code,
         owner_party_id, principal_party_id, payee_party_id,
         acquisition_channel, accepted_date, start_date,
         assigned_user_id, fee_plan_id, fee_plan_version,
         fee_plan_snapshot, charge_rule_snapshot, settlement_cutoff_day,
         remittance_day, deposit_custodian, status, created_by, updated_by)
         VALUES (1, '{C9_C1_CODE}', {C9_P1}, {C9_P1}, {C9_P1}, 'DIRECT',
                 '2026-01-01', '2026-01-01', 2, 1, 1, '{{}}', '{{}}',
                 25, 10, 'COMPANY', 'ACTIVE', 4, 4),
                (1, '{C9_C2_CODE}', {C9_P2}, {C9_P2}, {C9_P2}, 'DIRECT',
                 '2026-01-01', '2026-01-01', 2, 1, 1, '{{}}', '{{}}',
                 25, 10, 'COMPANY', 'ACTIVE', 4, 4)""")
C9_C1 = _int(sql1(
    f"SELECT id FROM management_contracts WHERE contract_code='{C9_C1_CODE}'"))
C9_C2 = _int(sql1(
    f"SELECT id FROM management_contracts WHERE contract_code='{C9_C2_CODE}'"))
check("C9-FIX: fictional management contracts exist",
      C9_C1 > 0 and C9_C2 > 0, f"{C9_C1} {C9_C2}")

C9_EVID, _ = h.make_stored_file(f"c9-evid-{TAG}")


def c9_checklist():
    return [
        {"key": "auth_config", "evidence_file_id": C9_EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:00:00"},
        {"key": "visibility_classification", "evidence_file_id": C9_EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:05:00"},
        {"key": "delivery_path", "evidence_file_id": C9_EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:10:00"},
    ]


# ---------------------------------------------------------------------
# 18-20: portal_enablement judgement = executive only, evidence
# mandatory (B8 proved manager 403 + evidence-less 422; new form here:
# hq_finance is also refused).
# ---------------------------------------------------------------------
c9_st, c9_body = finance.call("POST", f"{C9_PORTAL}/enablement/decide", {
    "decision": "ENABLED", "checklist": c9_checklist()})
check("C9-20a: hq_finance cannot decide portal enablement "
      "(executive only)", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call("POST", f"{C9_PORTAL}/enablement/decide", {
    "decision": "ENABLED", "checklist": c9_checklist()})
check("C9-20b: executive ENABLED decision with full evidence succeeds",
      c9_st in (200, 201) and c9_body.get("decision") == "ENABLED",
      f"{c9_st} {c9_body}")

# ---------------------------------------------------------------------
# 18-21: invitation issue / revoke = manager (new forms: hq_finance
# refused on both endpoints).
# ---------------------------------------------------------------------
c9_st, c9_body = finance.call("POST", f"{C9_PORTAL}/invitations", {
    "party_id": C9_P1, "contract_id": C9_C1})
check("C9-21a: hq_finance cannot issue a portal invitation",
      c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call("POST", f"{C9_PORTAL}/invitations", {
    "party_id": C9_P1, "contract_id": C9_C1})
C9_INV1 = _int(c9_body.get("id"))
check("C9-21b: manager issues an invitation (positive form)",
      c9_st == 201 and C9_INV1 > 0, f"{c9_st} {c9_body}")

c9_st, c9_body = finance.call(
    "POST", f"{C9_PORTAL}/invitations/{C9_INV1}/revoke", {})
check("C9-21c: hq_finance cannot revoke an invitation",
      c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call(
    "POST", f"{C9_PORTAL}/invitations/{C9_INV1}/revoke", {})
c9_inv1_status = sql1("SELECT invitation_status FROM portal_enablement "
                      f"WHERE id={C9_INV1}")
check("C9-21d: manager revokes the invitation (positive form)",
      c9_st == 200 and c9_inv1_status == "REVOKED",
      f"{c9_st} status={c9_inv1_status}")

# ---------------------------------------------------------------------
# Export helpers (B8 fragment B forms, re-declared with c9_ prefix).
# ---------------------------------------------------------------------
C9_PKG_SEQ = [0]


def c9_pkg_code(name):
    C9_PKG_SEQ[0] += 1
    return f"C9-{TAG}-{C9_PKG_SEQ[0]:02d}-{name}"


def c9_pkg_field(pkg_id, field):
    return sql1(f"SELECT {field} FROM export_packages WHERE id={int(pkg_id)}")


def c9_mk_package(downloader=3):
    c9_status, c9_body = finance.call(
        "POST", f"{G106}/export-packages",
        {"package_code": c9_pkg_code("PKG"), "reason": "b9 fixture",
         "designated_downloader_id": downloader})
    return c9_status, c9_body


def c9_step_up(user_id):
    sql1(f"""UPDATE auth_sessions SET step_up_at =
           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
           WHERE user_id={int(user_id)} AND revoked_at IS NULL""")


def c9_raw_download(client, pkg_id):
    req = _c9_req.Request(
        h.BASE + f"{G106}/export-packages/{pkg_id}/download",
        data=b"{}", method="POST")
    req.add_header("X-Requested-With", "XMLHttpRequest")
    req.add_header("Origin", h.BASE)
    req.add_header("Content-Type", "application/json")
    try:
        with client.opener.open(req, timeout=h.HTTP_TIMEOUT) as resp:
            return resp.status, resp.read()
    except _c9_err.HTTPError as error:
        return error.code, error.read()
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode()


# Classification seed + bulk approve (self-sufficient on a fresh stack;
# B8 fragment B proves the seed contents themselves).
c9_st, c9_body = finance.call(
    "POST", f"{G106}/export-classifications/seed", {})
c9_st2, c9_body2 = exec_c.call(
    "POST", f"{G106}/export-classifications/bulk-approve", {})
c9_approved = _int(sql1(
    "SELECT COUNT(*) FROM data_classification_registry "
    "WHERE tenant_id=1 AND status='APPROVED'"))
check("C9-FIX: classification seed + executive bulk-approve in place",
      c9_approved >= 250,
      f"seed={c9_st} bulk={c9_st2} approved={c9_approved}")

# Evidence file referenced from a RETURNABLE table via file_links
# RECORD_REF (entity IMPORT_JOB), as in B8 fragment B.
C9_EV_FILE, C9_EV_DIGEST = h.make_stored_file(
    tag="c9evidence", content=b"C9 evidence file body for export pin\n")
C9_EV_JOB = mk_job("MASTER", MASTER_PLAN)
sql1(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
        entity_id, link_role, visibility_class, linked_by,
        created_by, updated_by)
        VALUES (1, {C9_EV_FILE}, 'IMPORT_JOB', {_int(C9_EV_JOB)},
                'EVIDENCE', 'INTERNAL', 4, 4, 4)""")

# ---------------------------------------------------------------------
# 18-22 role forms: request = hq_finance only (executive refused is
# the new form), approval = executive only (manager refused is the
# new form), generation refuses manager, DL = designated person only
# (positive form for a second designated identity: the executive).
# ---------------------------------------------------------------------
c9_st, c9_body = exec_c.call("POST", f"{G106}/export-packages", {
    "package_code": c9_pkg_code("BADROLE"), "reason": "x",
    "designated_downloader_id": 3})
check("C9-22a: executive cannot request an export package "
      "(hq_finance only)", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = c9_mk_package(downloader=4)
C9_PKGC = _int(c9_body.get("id"))
check("C9-22b: finance requests a package designating the executive "
      "as downloader", c9_st == 201 and C9_PKGC > 0,
      f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call(
    "POST", f"{G106}/export-packages/{C9_PKGC}/approve", {})
check("C9-22c: manager cannot approve an export package "
      "(executive only)", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call(
    "POST", f"{G106}/export-packages/{C9_PKGC}/approve", {})
check("C9-22d: executive approves (approver != applicant)",
      c9_st == 200 and c9_pkg_field(C9_PKGC, "status") == "APPROVED",
      f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call(
    "POST", f"{G106}/export-packages/{C9_PKGC}/generate", {})
check("C9-22e: manager cannot generate an export package",
      c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = finance.call(
    "POST", f"{G106}/export-packages/{C9_PKGC}/generate", {})
check("C9-22f: finance generates the package",
      c9_st == 200 and c9_pkg_field(C9_PKGC, "status") == "GENERATED",
      f"{c9_st} {c9_body}")

c9_step_up(3)
c9_st, c9_raw = c9_raw_download(finance, C9_PKGC)
check("C9-22g: the applicant (not the designated downloader) is "
      "refused download even with step-up (E-EXPORT-DOWNLOADER)",
      c9_st == 403 and b"E-EXPORT-DOWNLOADER" in c9_raw,
      f"{c9_st} {c9_raw[:120]}")

c9_step_up(4)
c9_st, c9_raw = c9_raw_download(exec_c, C9_PKGC)
check("C9-22h: the designated downloader (executive) downloads; "
      "package DELIVERED with delivered_by = the designated user",
      c9_st == 200 and c9_raw[:2] == b"PK"
      and c9_pkg_field(C9_PKGC, "status") == "DELIVERED"
      and c9_pkg_field(C9_PKGC, "delivered_by") == "4",
      f"{c9_st} pkg={c9_pkg_field(C9_PKGC, 'status')}")

# ---------------------------------------------------------------------
# 18-29: classification registration = hq_finance, approval =
# executive, approver != registrar (new role forms), and an approved
# classification change INVALIDATES a live GENERATED package.
# ---------------------------------------------------------------------
c9_st, c9_body = manager.call("POST", f"{G106}/export-classifications", {
    "table_name": "units", "classification": "RETURNABLE",
    "basis": "business data"})
check("C9-29a: manager cannot register a data classification "
      "(hq_finance only)", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call("POST", f"{G106}/export-classifications", {
    "table_name": "units", "classification": "RETURNABLE",
    "basis": "business data"})
check("C9-29b: executive cannot register a data classification "
      "(hq_finance only; approval is a separate act)",
      c9_st == 403, f"{c9_st} {c9_body}")

# Live GENERATED package for the invalidation check.
c9_st, c9_body = c9_mk_package()
C9_PKGA = _int(c9_body.get("id"))
exec_c.call("POST", f"{G106}/export-packages/{C9_PKGA}/approve", {})
c9_st, c9_body = finance.call(
    "POST", f"{G106}/export-packages/{C9_PKGA}/generate", {})
check("C9-29c: fixture package GENERATED before the classification "
      "change", c9_st == 200
      and c9_pkg_field(C9_PKGA, "status") == "GENERATED",
      f"{c9_st} {c9_body}")

c9_st, c9_body = finance.call("POST", f"{G106}/export-classifications", {
    "table_name": "units", "classification": "INTERNAL_ONLY",
    "basis": "internal master fixture: b9 invalidation check"})
C9_CHG_ROW = _int(c9_body.get("id"))
check("C9-29d: finance registers a classification change (PENDING)",
      c9_st == 201 and C9_CHG_ROW > 0, f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call(
    "POST", f"{G106}/export-classifications/{C9_CHG_ROW}/approve", {})
check("C9-29e: manager cannot approve a classification change "
      "(executive only)", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call(
    "POST", f"{G106}/export-classifications/{C9_CHG_ROW}/approve", {})
check("C9-29f: executive approval of the classification change "
      "INVALIDATES the live GENERATED package and releases its pin",
      c9_st == 200 and c9_pkg_field(C9_PKGA, "status") == "INVALIDATED"
      and (c9_pkg_field(C9_PKGA, "pinned_file_ids") or "[]")
      in ("[]", ""),
      f"{c9_st} pkg={c9_pkg_field(C9_PKGA, 'status')}")

c9_st, c9_body = finance.call("POST", f"{G106}/export-classifications", {
    "table_name": "units", "classification": "RETURNABLE",
    "basis": "business data: restore units to RETURNABLE"})
C9_REST_ROW = _int(c9_body.get("id"))
exec_c.call(
    "POST", f"{G106}/export-classifications/{C9_REST_ROW}/approve", {})

# ---------------------------------------------------------------------
# 19-8: return-export generation failure -> FAILED (spec 15.3);
# no partial package is deliverable.
# ---------------------------------------------------------------------
c9_st, c9_body = c9_mk_package()
C9_PKGB = _int(c9_body.get("id"))
exec_c.call("POST", f"{G106}/export-packages/{C9_PKGB}/approve", {})
C9_EV_KEY = sql1(f"SELECT storage_key FROM stored_files "
                 f"WHERE id={C9_EV_FILE}")
h.delete_stored_file_physical(C9_EV_KEY)
c9_st, c9_body = finance.call(
    "POST", f"{G106}/export-packages/{C9_PKGB}/generate", {})
check("C9-19-8a: generation with a missing pinned evidence file "
      "fails with E-EXPORT-FILE-INTEGRITY and the package is FAILED",
      c9_st == 422 and "E-EXPORT-FILE-INTEGRITY" in detail_of(c9_body)
      and c9_pkg_field(C9_PKGB, "status") == "FAILED",
      f"{c9_st} {c9_body} pkg={c9_pkg_field(C9_PKGB, 'status')}")
check("C9-19-8b: a FAILED package holds no partial archive/manifest "
      "(archive_file_id and manifest_file_id stay NULL, pin released)",
      c9_pkg_field(C9_PKGB, "archive_file_id") in ("", "NULL")
      and c9_pkg_field(C9_PKGB, "manifest_file_id") in ("", "NULL")
      and (c9_pkg_field(C9_PKGB, "pinned_file_ids") or "[]")
      in ("[]", ""),
      f"archive={c9_pkg_field(C9_PKGB, 'archive_file_id')} "
      f"manifest={c9_pkg_field(C9_PKGB, 'manifest_file_id')}")
c9_step_up(3)
c9_st, c9_raw = c9_raw_download(finance, C9_PKGB)
check("C9-19-8c: a FAILED package cannot be downloaded "
      "(no partial package delivery)",
      c9_st != 200 and c9_raw[:2] != b"PK"
      and c9_pkg_field(C9_PKGB, "status") == "FAILED",
      f"{c9_st} {c9_raw[:120]}")
h.write_stored_file_physical(
    C9_EV_KEY, b"C9 evidence file body for export pin\n")
c9_st, c9_body = finance.call(
    "POST", f"{G106}/export-packages/{C9_PKGB}/generate", {})
check("C9-19-8d: after restoring the file, regeneration of the "
      "FAILED package succeeds (failure preserved as an attempt, "
      "not rewritten silently)",
      c9_st == 200 and c9_pkg_field(C9_PKGB, "status") == "GENERATED",
      f"{c9_st} {c9_body}")

# ---------------------------------------------------------------------
# 18-23: anchor manual run / verification-failure handling
# confirmation = executive (new forms: executive manual run positive;
# suspension confirmation refused for manager and hq_finance at the
# role gate).
# ---------------------------------------------------------------------
c9_st, c9_body = exec_c.call("POST", f"{G106}/anchors/run", {
    "anchor_request_id": f"C9-RUN-{TAG}", "trigger_kind": "MANUAL"})
check("C9-23a: executive can run an anchor manually (positive form)",
      c9_st == 201 and c9_body.get("status") == "STORED",
      f"{c9_st} {c9_body}")

c9_st, c9_trig = manager.call("POST", f"{G106}/anchors/triggers", {
    "trigger_kind": "SCHEDULED", "idempotency_key": f"C9-TRIG-{TAG}"})
C9_TRIG_ID = _int(c9_trig.get("id"))
c9_st, c9_body = finance.call(
    "POST", f"{G106}/anchors/suspensions/{C9_TRIG_ID}/confirm",
    {"note": "x"})
check("C9-23b: hq_finance cannot confirm anchor-failure handling "
      "(executive only)", c9_st == 403, f"{c9_st} {c9_body}")
c9_st, c9_body = manager.call(
    "POST", f"{G106}/anchors/suspensions/{C9_TRIG_ID}/confirm",
    {"note": "x"})
check("C9-23c: manager cannot confirm anchor-failure handling "
      "(executive only)", c9_st == 403, f"{c9_st} {c9_body}")

# ---------------------------------------------------------------------
# 18-24: incident notice (VENDOR) -- vendor distribution route only;
# the customer side can only import/display. New forms: customer-side
# actors are refused on the vendor-import route, and a VENDOR source
# cannot be forged through the local route.
# ---------------------------------------------------------------------
c9_st, c9_body = manager.call("POST", f"{G106}/incident-notices/vendor-import",
                              {"notice_key": f"C9-FORGE-{TAG}"})
check("C9-24a: manager (customer side) cannot use the vendor-import "
      "route", c9_st == 403, f"{c9_st} {c9_body}")
c9_st, c9_body = finance.call("POST", f"{G106}/incident-notices/vendor-import",
                              {"notice_key": f"C9-FORGE-{TAG}"})
check("C9-24b: hq_finance (customer side) cannot use the "
      "vendor-import route", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call("POST", f"{G106}/incident-notices/local", {
    "notice_key": f"C9-LOC-{TAG}", "title": "ローカル告知",
    "body": "顧客側から登録した告知です", "severity": "LOW",
    "status": "OPEN", "visible_scope": "ALL_TENANTS",
    "source": "VENDOR"})
check("C9-24c: a VENDOR source cannot be forged via the local "
      "route (the source field itself is refused with 422, or the "
      "created row is LOCAL)",
      (c9_st == 422 and "source" in detail_of(c9_body))
      or (c9_st == 201 and c9_body.get("source") == "LOCAL"),
      f"{c9_st} {c9_body}")
c9_forged = _int(sql1(
    "SELECT COUNT(*) FROM incident_notices WHERE tenant_id=1 "
    f"AND notice_key='C9-LOC-{TAG}' AND source='VENDOR'"))
check("C9-24d: no VENDOR-source row exists for the forged attempt",
      c9_forged == 0, f"rows={c9_forged}")

c9_st, c9_body = finance.call("POST", f"{G106}/incident-notices/local", {
    "notice_key": f"C9-LOC2-{TAG}", "title": "x", "body": "y",
    "severity": "LOW", "status": "OPEN", "visible_scope": "ALL_TENANTS"})
check("C9-24e: hq_finance cannot create a local notice either "
      "(g106_write only)", c9_st == 403, f"{c9_st} {c9_body}")

# ---------------------------------------------------------------------
# 18-30: support tickets -- customer side (manager etc.) opens,
# vendor side handles; attachments follow file authorisation.
# New forms: hq_finance cannot open or reply; assignment is
# executive-only; a reply attachment must reference a real file.
# ---------------------------------------------------------------------
c9_st, c9_body = finance.call("POST", f"{G106}/support-tickets", {
    "ticket_code": f"C9TK-{TAG}-F", "category": "OPERATION",
    "title": "x", "body": "y"})
check("C9-30a: hq_finance cannot open a support ticket "
      "(customer-side manager etc. only)", c9_st == 403,
      f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call("POST", f"{G106}/support-tickets", {
    "ticket_code": f"C9TK-{TAG}-1", "category": "OPERATION",
    "title": "導入手順の確認", "body": "手順を確認したい"})
C9_TK1 = _int(c9_body.get("id"))
check("C9-30b: manager opens a support ticket (positive form)",
      c9_st == 201 and C9_TK1 > 0 and c9_body.get("status") == "OPEN",
      f"{c9_st} {c9_body}")

c9_st, c9_body = manager.call(
    "POST", f"{G106}/support-tickets/{C9_TK1}/assign", {"assignee": 3})
check("C9-30c: manager cannot assign a ticket (vendor-side "
      "executive only)", c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call(
    "POST", f"{G106}/support-tickets/{C9_TK1}/assign", {"assignee": 3})
check("C9-30d: executive assigns the ticket to the vendor-side "
      "handler", c9_st == 200 and _int(c9_body.get("assignee")) == 3,
      f"{c9_st} {c9_body}")

c9_st, c9_body = finance.call(
    "POST", f"{G106}/support-tickets/{C9_TK1}/replies",
    {"body": "finance reply"})
check("C9-30e: hq_finance cannot reply to a ticket (g106_write only)",
      c9_st == 403, f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call(
    "POST", f"{G106}/support-tickets/{C9_TK1}/replies",
    {"body": "対応を開始しました", "attachment_file_id": 99999999})
check("C9-30f: a reply attachment must reference a real stored file "
      "(E-TICKET-REF, file authorisation gate)",
      c9_st == 422 and "E-TICKET-REF" in detail_of(c9_body),
      f"{c9_st} {c9_body}")

c9_st, c9_body = exec_c.call(
    "POST", f"{G106}/support-tickets/{C9_TK1}/replies",
    {"body": "対応を開始しました"})
check("C9-30g: vendor-side reply is recorded with the executive "
      "speaker role", c9_st == 201
      and c9_body.get("speaker_role") == "executive",
      f"{c9_st} {c9_body}")

# ---------------------------------------------------------------------
# 19-7: anchor channel long failure (>72h) -> the operation matter
# is escalated and a factual notice goes to customer managers
# (never worded as data loss). The failure is produced through the
# real anchor path (store paused), then its timestamps are
# backdated past 72h by fixture (B9-C-5(a)).
# ---------------------------------------------------------------------
c9_docker("pause", C9_STORE_CONTAINER)
C9_RQF = f"C9-RFAIL-{TAG}"
manager.call("POST", f"{G106}/anchors/run", {
    "anchor_request_id": C9_RQF, "trigger_kind": "MANUAL"})
c9_docker("unpause", C9_STORE_CONTAINER)
C9_FAIL_ROW = sql1(
    "SELECT CONCAT(id, ':', status) FROM audit_anchors "
    f"WHERE tenant_id=1 AND anchor_request_id='{C9_RQF}'")
C9_FAIL_ID = _int((C9_FAIL_ROW or "0:").split(":")[0])
check("C9-19-7a: a real anchor failure is preserved as FAILED with "
      "its target (the failure itself is not silently skipped)",
      C9_FAIL_ROW.endswith(":FAILED"), f"{C9_FAIL_ROW}")
C9_CASE_ID = _int(sql1(
    "SELECT id FROM operation_cases WHERE tenant_id=1 "
    "AND case_type='ANCHOR_FAILURE' AND ref_object_type='audit_anchors' "
    f"AND ref_object_id={C9_FAIL_ID} ORDER BY id DESC LIMIT 1"))
c9_case_status = sql1(
    f"SELECT status FROM operation_cases WHERE id={C9_CASE_ID}")
check("C9-19-7b: the failure opens an ANCHOR_FAILURE operation "
      "matter (operation-case linkage)",
      C9_CASE_ID > 0 and c9_case_status == "OPEN",
      f"case={C9_CASE_ID} status={c9_case_status}")

# Fixture backdate: failure record and its operation matter are now
# more than 72 hours old.
sql1(f"""UPDATE audit_anchors
         SET created_at = DATE_SUB(created_at, INTERVAL 73 HOUR),
             updated_at = DATE_SUB(updated_at, INTERVAL 73 HOUR)
         WHERE id={C9_FAIL_ID}""")
sql1(f"""UPDATE operation_cases
         SET created_at = DATE_SUB(created_at, INTERVAL 73 HOUR),
             updated_at = DATE_SUB(updated_at, INTERVAL 73 HOUR)
         WHERE id={C9_CASE_ID}""")
c9_age = sql1(
    "SELECT TIMESTAMPDIFF(HOUR, created_at, NOW()) FROM audit_anchors "
    f"WHERE id={C9_FAIL_ID}")
check("C9-19-7c: fixture backdate puts the failure beyond 72h",
      _int(c9_age) >= 72, f"age_h={c9_age}")

# Drive the real escalation judgement path that exists for overdue
# operation matters.
c9_st, c9_body = manager.call(
    "POST", f"{G106}/operation-cases/escalate-overdue", {})
c9_case_status = sql1(
    f"SELECT status FROM operation_cases WHERE id={C9_CASE_ID}")
check("C9-19-7d: a >72h anchor failure is escalated by the system's "
      "escalation judgement (operation matter becomes ESCALATED)",
      c9_case_status == "ESCALATED",
      f"sweep={c9_st} {c9_body} case_status={c9_case_status}")

# A factual customer notice must be generated by the system for the
# long failure (import/display surface is the customer-visible one).
c9_notice_rows = _int(sql1(
    "SELECT COUNT(*) FROM incident_notices WHERE tenant_id=1 "
    f"AND (title LIKE '%{esc(C9_RQF)}%' OR body LIKE '%{esc(C9_RQF)}%' "
    f"OR notice_key LIKE '%{esc(C9_RQF)}%')"))
check("C9-19-7e: the system generates a factual customer notice "
      "for the >72h anchor failure", c9_notice_rows >= 1,
      f"rows={c9_notice_rows}")

# Manual real paths that DO exist (recorded separately so the gap
# above is precise): the matter can be escalated by hand, and a
# factual notice can be issued on the customer-visible display
# surface with fact-only wording.
if c9_case_status != "ESCALATED":
    c9_st, c9_body = manager.call(
        "POST", f"{G106}/operation-cases/{C9_CASE_ID}/transition",
        {"to_status": "ESCALATED"})
    c9_case_status = sql1(
        f"SELECT status FROM operation_cases WHERE id={C9_CASE_ID}")
    check("C9-19-7f: manual escalation of the operation matter "
          "through the real transition path works (OPEN -> ESCALATED)",
          c9_st == 200 and c9_case_status == "ESCALATED",
          f"{c9_st} {c9_body} status={c9_case_status}")

C9_NOTICE_BODY = ("锚定通道の障害が継続しており、外部锚定が完了して"
                  "いません。再試行と復旧作業を継続しています。")
c9_st, c9_body = manager.call("POST", f"{G106}/incident-notices/local", {
    "notice_key": f"C9-ANCH-{TAG}", "title": "锚定通道障害のお知らせ",
    "body": C9_NOTICE_BODY, "severity": "HIGH", "status": "OPEN",
    "visible_scope": "ALL_TENANTS"})
c9_st2, c9_disp = manager.call("GET", f"{G106}/incident-notices/display")
c9_disp_keys = {}
if isinstance(c9_disp, list):
    for c9_row in c9_disp:
        c9_disp_keys[c9_row.get("notice_key")] = c9_row
c9_shown = c9_disp_keys.get(f"C9-ANCH-{TAG}") or {}
check("C9-19-7g: a factual notice (no data-loss wording) is visible "
      "on the customer display surface",
      c9_st == 201 and c9_st2 == 200
      and c9_shown.get("title") == "锚定通道障害のお知らせ"
      and "データ喪失" not in str(c9_shown.get("body") or "")
      and "データ損失" not in str(c9_shown.get("body") or "")
      and "データ喪失" not in C9_NOTICE_BODY
      and "データ損失" not in C9_NOTICE_BODY,
      f"create={c9_st} display={c9_st2} shown={c9_shown}")


# ---------------------------------------------------------------------
# 19-7 extra forms (B9 rework, after the mechanism was built):
# a fresh (<72h) anchor failure is NOT escalated by the sweep, and a
# second sweep after an escalation creates no duplicate notice.
# ---------------------------------------------------------------------
c9_notice_rows_7e = _int(sql1(
    "SELECT COUNT(*) FROM incident_notices WHERE tenant_id=1 "
    f"AND (title LIKE '%{esc(C9_RQF)}%' OR body LIKE '%{esc(C9_RQF)}%' "
    f"OR notice_key LIKE '%{esc(C9_RQF)}%')"))
C9_RQF2 = f"C9-RFAIL2-{TAG}"
c9_docker("pause", C9_STORE_CONTAINER)
manager.call("POST", f"{G106}/anchors/run", {
    "anchor_request_id": C9_RQF2, "trigger_kind": "MANUAL"})
c9_docker("unpause", C9_STORE_CONTAINER)
C9_FAIL2_ROW = sql1(
    "SELECT CONCAT(id, ':', status) FROM audit_anchors "
    f"WHERE tenant_id=1 AND anchor_request_id='{C9_RQF2}'")
C9_FAIL2_ID = _int((C9_FAIL2_ROW or "0:").split(":")[0])
C9_CASE2_ID = _int(sql1(
    "SELECT id FROM operation_cases WHERE tenant_id=1 "
    "AND case_type='ANCHOR_FAILURE' AND ref_object_type='audit_anchors' "
    f"AND ref_object_id={C9_FAIL2_ID} ORDER BY id DESC LIMIT 1"))
check("C9-19-7h0: fixture - a fresh anchor failure opens its own "
      "ANCHOR_FAILURE matter", C9_FAIL2_ROW.endswith(":FAILED")
      and C9_CASE2_ID > 0, f"{C9_FAIL2_ROW} case={C9_CASE2_ID}")

c9_st, c9_body = manager.call(
    "POST", f"{G106}/operation-cases/escalate-overdue", {})
c9_case2_status = sql1(
    f"SELECT status FROM operation_cases WHERE id={C9_CASE2_ID}")
c9_notice2_rows = _int(sql1(
    "SELECT COUNT(*) FROM incident_notices WHERE tenant_id=1 "
    f"AND (title LIKE '%{esc(C9_RQF2)}%' OR body LIKE '%{esc(C9_RQF2)}%' "
    f"OR notice_key LIKE '%{esc(C9_RQF2)}%')"))
check("C9-19-7h: a fresh (<72h) anchor failure is NOT escalated by "
      "the sweep and gets no notice", c9_case2_status == "OPEN"
      and c9_notice2_rows == 0,
      f"sweep={c9_st} case2={c9_case2_status} notices2={c9_notice2_rows}")

c9_notice_rows_after = _int(sql1(
    "SELECT COUNT(*) FROM incident_notices WHERE tenant_id=1 "
    f"AND (title LIKE '%{esc(C9_RQF)}%' OR body LIKE '%{esc(C9_RQF)}%' "
    f"OR notice_key LIKE '%{esc(C9_RQF)}%')"))
c9_case1_status = sql1(
    f"SELECT status FROM operation_cases WHERE id={C9_CASE_ID}")
check("C9-19-7i: re-running the sweep after the escalation creates "
      "no duplicate notice and leaves the matter ESCALATED",
      c9_case1_status == "ESCALATED"
      and c9_notice_rows_after == c9_notice_rows_7e
      and c9_notice_rows_after >= 1,
      f"case1={c9_case1_status} notices {c9_notice_rows_7e}"
      f"->{c9_notice_rows_after}")
# -*- coding: utf-8 -*-
# =====================================================================
# B9 fragment D (road D: spec 19 residual forms + F-B7-4).
# F-B7-4 (B9-C-2(b)): journal correction idempotency must compare the
# payload content (amount / rule_id / rule_version / target line):
# same key + same content -> idempotent replay; same key + different
# content -> conflict refusal 409 E-JOURNAL-CORRECTION, no new rows.
# Section 19 residual unproven forms: 19-2 (no automatic re-execution
# of a failed / POST_UNKNOWN job), 19-5 (UNVERIFIABLE remittance:
# new execution refused by the guard, bank-result registration NOT
# refused -- the two-sided form), 19-6 (contract re-import after share
# dissolution registers anew; the original REJECTED row never revives),
# 19-9 (premise change after approval -> approval expires, re-approval
# required), 19-10 (old-side business during parallel running enters
# the incremental takeover delta; old-side total not absorbed in the
# delta -> CUTOVER refused).
# All top-level names carry the d9_ prefix. Header provides manager /
# exec_c / finance(=hq_finance), check/sql1/esc/_int/detail_of, G106 /
# G103, TAG, mk_plan / mk_job / transition / walk_to_approved / execute
# / declare / upload / make_xlsx / opening_job / run_job / row_of /
# errors_of / party_id / contract_id / batch_of / register_template,
# sheet headers and row builders, JOB_CODES.
# =====================================================================

register_template()


def d9_ins(statement):
    sql1("SET FOREIGN_KEY_CHECKS=0; " + statement
         + "; SET FOREIGN_KEY_CHECKS=1")


def d9_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ディーナイン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    return body.get("id", -1) if isinstance(body, dict) else -1


D9_ACCT_A = f"D9A{TAG[:4]}-A"
D9_ACCT_B = f"D9B{TAG[:4]}-B"
D9_ACCT_C = f"D9C{TAG[:4]}-C"
d9_acct_a_id = d9_mk_account(D9_ACCT_A, "7650011")
d9_acct_b_id = d9_mk_account(D9_ACCT_B, "7650022")
d9_acct_c_id = d9_mk_account(D9_ACCT_C, "7650033")
check("d9_fixture: three fictional fund accounts exist",
      d9_acct_a_id > 0 and d9_acct_b_id > 0 and d9_acct_c_id > 0,
      f"{d9_acct_a_id} {d9_acct_b_id} {d9_acct_c_id}")

# =====================================================================
# F-B7-4: correction content-comparison (journal fixtures via SQL,
# the B7 fragment B form; an isolated source_kind and a 2029-03
# period keep these rows out of every other suite's generation set)
# =====================================================================
def d9_rule(code, source_kind, debit_name, credit_name, version=1):
    sql1(
        "INSERT INTO account_mapping_rules (tenant_id, rule_code, "
        "version, source_kind, fund_category, "
        "applies_to_all_fund_categories, debit_account_code, "
        "debit_account_name, credit_account_code, credit_account_name, "
        "status, effective_from, created_by) VALUES (1, "
        f"'{esc(code)}', {version}, '{esc(source_kind)}', NULL, 1, "
        f"'D{code[:6]}', '{esc(debit_name)}', 'C{code[:6]}', "
        f"'{esc(credit_name)}', 'ACTIVE', '2026-01-01', 3)")
    return _int(sql1(
        "SELECT id FROM account_mapping_rules WHERE tenant_id=1 "
        f"AND rule_code='{esc(code)}' AND version={version}"))


def d9_gen(entity, source_id, source_kind, amount, journal_date,
           debit_name, credit_name, rule_id, rule_version=1):
    fact_key = f"{entity}:{source_id}"
    canonical = f"{fact_key}:STANDARD"
    sql1(
        "INSERT INTO journal_lines (tenant_id, canonical_fact_key, "
        "fact_key, source_entity, source_id, presentation_kind, "
        "source_kind, correction_seq, correction_event_key, rule_id, "
        "rule_version, journal_date, debit_account_code, "
        "debit_account_name, credit_account_code, credit_account_name, "
        "amount, summary, export_batch_id, reversal_of_line_id, "
        "created_by) VALUES (1, "
        f"'{esc(canonical)}', '{esc(fact_key)}', '{esc(entity)}', "
        f"{source_id}, 'STANDARD', '{esc(source_kind)}', "
        f"0, NULL, {rule_id}, {rule_version}, '{journal_date}', "
        f"'D001', '{esc(debit_name)}', 'C001', '{esc(credit_name)}', "
        f"{amount}, 'd9 fixture', NULL, NULL, 3)")
    return _int(sql1(
        "SELECT id FROM journal_lines WHERE tenant_id=1 "
        f"AND canonical_fact_key='{esc(canonical)}'"))


def d9_count(fact_key):
    return _int(sql1(
        "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
        f"AND fact_key='{esc(fact_key)}'"))


def d9_correct(line_id, **payload):
    return finance.call(
        "POST", f"{G106}/journal-lines/{line_id}/corrections", payload)


d9_rule1 = d9_rule(f"RD9-{TAG[:6]}", "OTHER_ADJUSTMENT", "普通預金", "預り金")
d9_rule2 = d9_rule(f"RD9B-{TAG[:5]}", "OTHER_ADJUSTMENT", "普通預金", "預り金",
                   version=2)
d9_l1 = d9_gen("fund_ledger_entries", 9201, "OTHER_ADJUSTMENT", 100,
               "2029-03-05", "普通預金", "預り金", d9_rule1)
d9_fact1 = "fund_ledger_entries:9201"
check("d9_fb74_setup: original journal line generated",
      d9_l1 > 0 and d9_rule1 > 0 and d9_rule2 > 0,
      f"line={d9_l1} rule1={d9_rule1} rule2={d9_rule2}")

d9_st, d9_bd = d9_correct(d9_l1, correction_event_key=f"EVD9-1-{TAG}",
                          amount=120, rule_id=d9_rule1, rule_version=1)
d9_rev1 = d9_bd.get("reversal_line") or {}
d9_cor1 = d9_bd.get("correction_line") or {}
check("d9_fb74_first: first correction succeeds (REV+COR pair)",
      d9_st == 200 and d9_rev1.get("id") and d9_cor1.get("id")
      and d9_cor1.get("amount") == 120,
      f"st={d9_st} body={d9_bd}")

# Same key + same content -> idempotent replay (unchanged semantics).
d9_st, d9_bd = d9_correct(d9_l1, correction_event_key=f"EVD9-1-{TAG}",
                          amount=120, rule_id=d9_rule1, rule_version=1)
d9_cor1b = d9_bd.get("correction_line") or {}
check("d9_fb74_same: same key + same content replays the existing "
      "pair (idempotent_replay, no new rows)",
      d9_st == 200 and d9_bd.get("idempotent_replay") is True
      and d9_cor1b.get("id") == d9_cor1.get("id")
      and d9_count(d9_fact1) == 3,
      f"st={d9_st} body={d9_bd} count={d9_count(d9_fact1)}")

# Same key + different amount -> conflict refusal.
d9_st, d9_bd = d9_correct(d9_l1, correction_event_key=f"EVD9-1-{TAG}",
                          amount=999, rule_id=d9_rule1, rule_version=1)
check("d9_fb74_diff_amount: same key + different amount is refused "
      "409 E-JOURNAL-CORRECTION and adds no rows",
      d9_st == 409 and "E-JOURNAL-CORRECTION" in detail_of(d9_bd)
      and d9_count(d9_fact1) == 3,
      f"st={d9_st} body={d9_bd} count={d9_count(d9_fact1)}")

# Same key + different rule_id -> conflict refusal.
d9_st, d9_bd = d9_correct(d9_l1, correction_event_key=f"EVD9-1-{TAG}",
                          amount=120, rule_id=d9_rule2, rule_version=1)
check("d9_fb74_diff_rule: same key + different rule_id is refused "
      "409 E-JOURNAL-CORRECTION and adds no rows",
      d9_st == 409 and "E-JOURNAL-CORRECTION" in detail_of(d9_bd)
      and d9_count(d9_fact1) == 3,
      f"st={d9_st} body={d9_bd} count={d9_count(d9_fact1)}")

# Same key + different rule_version -> conflict refusal.
d9_st, d9_bd = d9_correct(d9_l1, correction_event_key=f"EVD9-1-{TAG}",
                          amount=120, rule_id=d9_rule1, rule_version=2)
check("d9_fb74_diff_version: same key + different rule_version is "
      "refused 409 E-JOURNAL-CORRECTION and adds no rows",
      d9_st == 409 and "E-JOURNAL-CORRECTION" in detail_of(d9_bd)
      and d9_count(d9_fact1) == 3,
      f"st={d9_st} body={d9_bd} count={d9_count(d9_fact1)}")

# Same key reused against a DIFFERENT target line -> conflict refusal.
d9_l2 = d9_gen("fund_ledger_entries", 9202, "OTHER_ADJUSTMENT", 500,
               "2029-03-06", "普通預金", "預り金", d9_rule1)
d9_fact2 = "fund_ledger_entries:9202"
d9_st, d9_bd = d9_correct(d9_l2, correction_event_key=f"EVD9-1-{TAG}",
                          amount=120, rule_id=d9_rule1, rule_version=1)
check("d9_fb74_diff_target: same key aimed at a different target "
      "line is refused 409 E-JOURNAL-CORRECTION and adds no rows "
      "on either chain",
      d9_st == 409 and "E-JOURNAL-CORRECTION" in detail_of(d9_bd)
      and d9_count(d9_fact2) == 1 and d9_count(d9_fact1) == 3,
      f"st={d9_st} body={d9_bd} c1={d9_count(d9_fact1)} "
      f"c2={d9_count(d9_fact2)}")

check("d9_fb74_intact: after all refusals the existing COR line is "
      "unchanged (amount 120, seq 1)",
      sql1("SELECT CONCAT(amount, ':', correction_seq) FROM "
           f"journal_lines WHERE id={_int(d9_cor1.get('id'))}") == "120:1",
      sql1("SELECT CONCAT(amount, ':', correction_seq) FROM "
           f"journal_lines WHERE id={_int(d9_cor1.get('id'))}"))

# =====================================================================
# Shared master fixture (parties / building / units / fee plan /
# destinations / one posted contract MC-1) -- needed by 19-5 (the
# F10 row references PA-D9PAY and D9C-1) and by 19-6.
# =====================================================================
D9_M4_H = ["持分キー", "部屋キー", "所有者キー", "持分分子", "持分分母",
           "効力開始日", "効力終了日", "取得事由", "備考"]
d9_base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-D9", "物件コード": "B-D9", "物件名": "D9 Building",
        "住所": "Nagoya 9-9", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-D9OWN", "PA-D9PRI", "PA-D9PAY", "PA-D9OW2")],
    "M2": [M2_H,
           row(M2_H, **{"部屋キー": "U-D91", "物件キー": "B-D9",
                        "部屋番号": "U-D91", "所有者キー": "PA-D9OW2",
                        "募集賃料": 80000}),
           row(M2_H, **{"部屋キー": "U-D92", "物件キー": "B-D9",
                        "部屋番号": "U-D92", "所有者キー": "PA-D9OWN",
                        "募集賃料": 80000})],
})
walk_to_approved(d9_base_job)
d9_st, d9_bd = execute(d9_base_job)
check("d9_base_setup: master data (building/parties/units) posts",
      d9_st == 200 and job_status(d9_base_job) == "POSTED",
      f"{d9_st} {detail_of(d9_bd)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'D9 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-D9PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
d9_mc1_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("D9C-1", "D9C-1", 所有者キー="PA-D9OWN", 精算主体キー="PA-D9PRI", 送金先当事者キー="PA-D9PAY")],
    "M5U": [M5U_H, m5u_row("CU-D92", "D9C-1", "U-D92")],
})
walk_to_approved(d9_mc1_job)
d9_st, d9_bd = execute(d9_mc1_job)
check("d9_base_setup: contract D9C-1 posts over U-D92",
      d9_st == 200 and job_status(d9_mc1_job) == "POSTED"
      and _int(contract_id("D9C-1")) > 0,
      f"{d9_st} {detail_of(d9_bd)}")

# =====================================================================
# 19-2: no automatic re-execution -- a job whose posting outcome is
# unknown (POST_UNKNOWN) and whose latest execution record is still
# RUNNING yields proof_pending on resolve; neither time passing nor
# further calls re-run the posting (the B1 u3 form, extended with
# the no-auto-retry observation).
# =====================================================================
d9_job_192 = mk_job("OPENING", OPENING_PLAN)
upload(manager, d9_job_192, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(D9_ACCT_A, 100000)]}))
declare(d9_job_192, (("D9C-1", "ITEMS_DECLARED"),))
walk_to_approved(d9_job_192)
d9_code_192 = JOB_CODES.get(d9_job_192, "")
d9_hash_192 = sql1("SELECT approval_package_hash FROM "
                   f"onboarding_import_jobs WHERE id={d9_job_192}")
check("d9_192_setup: job is APPROVED (never posted, no receipt)",
      job_status(d9_job_192) == "APPROVED"
      and sql1("SELECT COUNT(*) FROM posting_receipts WHERE "
               f"tenant_id=1 AND job_id={d9_job_192}") == "0",
      f"status={job_status(d9_job_192)}")
sql1("UPDATE onboarding_import_jobs SET status='POST_UNKNOWN' "
     f"WHERE id={d9_job_192}")
sql1("INSERT INTO job_executions (tenant_id, execution_id, job_kind, "
     "job_ref, idempotency_key, attempt_no, status, started_at, "
     "posting_generation, worker_connection_id) VALUES "
     f"(1, UUID(), 'IMPORT_POSTING', '{esc(d9_code_192)}', "
     f"'{esc(d9_code_192)}:{esc(d9_hash_192)}', 1, 'RUNNING', "
     "UTC_TIMESTAMP(), 1, 999999101)")
d9_st, d9_bd = manager.call(
    "POST", f"{G106}/jobs/{d9_job_192}/resolve-post-unknown", {})
check("d9_192_resolve: RUNNING execution means proof_pending -- "
      "the job stays POST_UNKNOWN and is NOT auto re-executed",
      d9_st == 200 and d9_bd.get("result") == "proof_pending"
      and job_status(d9_job_192) == "POST_UNKNOWN",
      f"{d9_st} {d9_bd}")
time.sleep(3)
d9_st, d9_bd = manager.call(
    "POST", f"{G106}/jobs/{d9_job_192}/resolve-post-unknown", {})
d9_st2, d9_bd2 = execute(d9_job_192)
check("d9_192_noauto: after waiting and further calls the job is "
      "still POST_UNKNOWN, the only execution record is the fixture "
      "RUNNING one and no receipt / posting appeared (no automatic "
      "retry)",
      d9_bd.get("result") == "proof_pending"
      and job_status(d9_job_192) == "POST_UNKNOWN"
      and d9_st2 != 200
      and _int(sql1("SELECT COUNT(*) FROM job_executions WHERE "
                    "tenant_id=1 AND "
                    f"job_ref='{esc(d9_code_192)}'")) == 1
      and sql1("SELECT COUNT(*) FROM posting_receipts WHERE "
               f"tenant_id=1 AND job_id={d9_job_192}") == "0",
      f"resolve={d9_bd} execute={d9_st2} {d9_bd2}")

# =====================================================================
# 19-5: UNVERIFIABLE contract -- new remittance execution is refused
# by the guard, while registration of an actual bank result for the
# same obligation is NOT refused (two-sided form, spec 7.5).
# =====================================================================
d9_job_195 = mk_job("OPENING", OPENING_PLAN)
upload(manager, d9_job_195, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(D9_ACCT_B, 100000)],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-D9", "義務連番": 1, "帰属根拠キー": "BK-D9",
        "未清償残額": 50000, "保管口座キー": D9_ACCT_B,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-D9", "出金証拠状態": "UNVERIFIABLE",
        "送金先当事者キー": "PA-D9PAY", "目的地バージョン": 1,
        "契约キー": "D9C-1", "試行金額": 50000})]}))
declare(d9_job_195, (("D9C-1", "ITEMS_DECLARED"),))
walk_to_approved(d9_job_195)
d9_st, d9_bd = execute(d9_job_195)
d9_obl_195 = _int(sql1(
    "SELECT ro.id FROM remittance_obligations ro JOIN "
    "owner_settlements os ON os.id=ro.settlement_id WHERE "
    "os.tenant_id=1 AND os.migration_batch_id="
    f"{batch_of(d9_job_195)}"))
d9_attempt_195 = _int(sql1(
    "SELECT id FROM remittance_attempts WHERE tenant_id=1 "
    f"AND obligation_id={d9_obl_195}"))
check("d9_195_setup: UNVERIFIABLE posting lands an UNKNOWN "
      "obligation with an ACTIVE execution block",
      d9_st == 200 and d9_obl_195 > 0 and d9_attempt_195 > 0
      and sql1("SELECT CONCAT(reason, ':', status) FROM "
               "execution_blocks WHERE tenant_id=1 AND "
               f"obligation_id={d9_obl_195}")
      == "REMITTANCE_UNKNOWN_UNVERIFIED:ACTIVE",
      f"st={d9_st} obl={d9_obl_195} attempt={d9_attempt_195} "
      f"row={row_of(d9_job_195, 'F10', 'STL-D9')} "
      f"errors={errors_of(d9_job_195, 'STL-D9')}")
# Open the cutover domains for the remittance entrance (the B5
# fixture form), restoring the original values afterwards, so the
# refusal observed is the obligation's own guard, not the domain
# linkage block.
d9_cutover_orig = {}
for d9_row_cfg in (sql1(
        "SELECT GROUP_CONCAT(CONCAT(config_key, '=', value_json) "
        "SEPARATOR '||') FROM system_configs WHERE config_key IN "
        "('cutover_state:management_fee','cutover_state:expenses',"
        "'cutover_state:remittance')") or "").split("||"):
    if "=" in d9_row_cfg:
        d9_k, d9_v = d9_row_cfg.split("=", 1)
        d9_cutover_orig[d9_k] = d9_v
for d9_key in ("cutover_state:management_fee", "cutover_state:expenses",
               "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, "
         "updated_at) "
         f"VALUES ('{d9_key}', '\"ACTIVATED\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\"ACTIVATED\"'")
d9_st, d9_bd = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": d9_acct_b_id, "transfer_date": "2026-12-20",
    "obligation_ids": [d9_obl_195]})
check("d9_195_blocked: a NEW remittance execution (batch draft / "
      "INSTRUCT entrance) for the UNVERIFIABLE obligation is refused "
      "by the execution guard and creates no new attempt",
      d9_st in (409, 422)
      and ("実行阻断" in detail_of(d9_bd)
           or "凍結" in detail_of(d9_bd)
           or "状態" in detail_of(d9_bd))
      and _int(sql1("SELECT COUNT(*) FROM remittance_attempts WHERE "
                    "tenant_id=1 AND "
                    f"obligation_id={d9_obl_195}")) == 1,
      f"st={d9_st} body={d9_bd}")
for d9_key, d9_val in d9_cutover_orig.items():
    sql1("UPDATE system_configs SET value_json='"
         + d9_val.replace("'", "''") + "' "
         f"WHERE config_key='{d9_key}'")
# Fixture: drop any PREPARED month-close row for the current month
# (2026-11) so the result registration meets the open-month gate
# (the g103 rework suites use the same fixture form).
sql1("DELETE FROM month_closes WHERE period='2026-11'")
d9_st, d9_bd = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [{"attempt_id": d9_attempt_195, "result": "UNKNOWN",
               "actual_amount": 0, "debit_confirmed": False,
               "bank_reference": "D9BANKREF1",
               "bank_value_date": "2026-11-25"}]})
check("d9_195_result_ok: registration of the actual bank result "
      "for the same blocked obligation is NOT refused (201, result "
      "recorded on the attempt)",
      d9_st == 201
      and sql1("SELECT result FROM remittance_attempts WHERE "
               f"id={d9_attempt_195}") == "UNKNOWN",
      f"st={d9_st} body={d9_bd}")

# =====================================================================
# 19-5b (G1-07 P2-1): result registration for batch-less (migration
# F10) attempts -- the SUCCEEDED form, the executive qualification
# path, and a mixed batch + batch-less import. On the pre-fix code
# every import touching a batch_id NULL attempt died with a 500 in
# the batch-state derivation (int(None)) and rolled the whole import
# back; the frozen spec (19-5 / 7.5) requires registration of an
# actual bank result to never be blocked.
# =====================================================================
d9_job_195b = mk_job("OPENING", OPENING_PLAN)
upload(manager, d9_job_195b, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(D9_ACCT_B, 100000)],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-D92", "義務連番": 1, "帰属根拠キー": "BK-D92",
        "未清償残額": 30000, "保管口座キー": D9_ACCT_B,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-D92", "出金証拠状態": "UNVERIFIABLE",
        "送金先当事者キー": "PA-D9PAY", "目的地バージョン": 1,
        "契约キー": "D9C-1", "試行金額": 30000})]}))
declare(d9_job_195b, (("D9C-1", "ITEMS_DECLARED"),))
walk_to_approved(d9_job_195b)
d9_st, d9_bd = execute(d9_job_195b)
d9_obl_195b = _int(sql1(
    "SELECT ro.id FROM remittance_obligations ro JOIN "
    "owner_settlements os ON os.id=ro.settlement_id WHERE "
    "os.tenant_id=1 AND os.migration_batch_id="
    f"{batch_of(d9_job_195b)}"))
d9_attempt_195b = _int(sql1(
    "SELECT id FROM remittance_attempts WHERE tenant_id=1 "
    f"AND obligation_id={d9_obl_195b}"))
check("d9_195b_setup: a second migration (F10) attempt exists with "
      "batch_id NULL (it belongs to a migration batch, not to a "
      "remittance batch)",
      d9_st == 200 and d9_attempt_195b > 0
      and sql1("SELECT COUNT(*) FROM remittance_attempts WHERE "
               f"id={d9_attempt_195b} AND batch_id IS NULL") == "1",
      f"st={d9_st} attempt={d9_attempt_195b}")
d9_st, d9_bd = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [{"attempt_id": d9_attempt_195b, "result": "UNKNOWN",
               "actual_amount": 0, "debit_confirmed": False,
               "bank_reference": "D9BANKREF2",
               "bank_value_date": "2026-11-25"}]})
check("d9_195b_unknown_ok: UNKNOWN registration for the batch-less "
      "attempt succeeds (201) and is recorded",
      d9_st == 201
      and sql1("SELECT result FROM remittance_attempts WHERE "
               f"id={d9_attempt_195b}") == "UNKNOWN",
      f"st={d9_st} body={d9_bd}")
d9_st, d9_bd = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [{"attempt_id": d9_attempt_195b, "result": "SUCCEEDED",
               "actual_amount": 30000, "debit_confirmed": True,
               "bank_reference": "D9BANKREF3",
               "bank_value_date": "2026-11-25"}]})
check("d9_195b_qualify_guard: finance-side qualification of the "
      "batch-less attempt's UNKNOWN result is refused by the "
      "transition matrix (never a 500) and the result stays UNKNOWN",
      d9_st in (400, 409, 422)
      and sql1("SELECT result FROM remittance_attempts WHERE "
               f"id={d9_attempt_195b}") == "UNKNOWN",
      f"st={d9_st} body={d9_bd}")
d9_st, d9_bd = exec_c.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [{"attempt_id": d9_attempt_195b, "result": "SUCCEEDED",
               "actual_amount": 30000, "debit_confirmed": True,
               "bank_reference": "D9BANKREF3",
               "bank_value_date": "2026-11-25"}]})
check("d9_195b_succeeded_ok: executive qualification UNKNOWN -> "
      "SUCCEEDED on final evidence registers for the batch-less "
      "attempt (201, the SUCCEEDED form of spec 19-5)",
      d9_st == 201
      and sql1("SELECT result FROM remittance_attempts WHERE "
               f"id={d9_attempt_195b}") == "SUCCEEDED",
      f"st={d9_st} body={d9_bd}")

# -- mixed import: one batch-less line + one batch-bound line -------
d9_job_195c = mk_job("OPENING", OPENING_PLAN)
upload(manager, d9_job_195c, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(D9_ACCT_B, 100000)],
    "F9": [F9_H, row(F9_H, **{
        "精算キー": "STL-D93", "義務連番": 1, "帰属根拠キー": "BK-D93",
        "精算月": "2026-11-01", "未清償残額": 40000,
        "送金先当事者キー": "PA-D9PAY", "対象口座キー": D9_ACCT_B,
        "目的地バージョン": 1, "契约キー": "D9C-1"})],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-D94", "義務連番": 1, "帰属根拠キー": "BK-D94",
        "未清償残額": 20000, "保管口座キー": D9_ACCT_B,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-D94", "出金証拠状態": "UNVERIFIABLE",
        "送金先当事者キー": "PA-D9PAY", "目的地バージョン": 1,
        "契约キー": "D9C-1", "試行金額": 20000})]}))
declare(d9_job_195c, (("D9C-1", "ITEMS_DECLARED"),))
walk_to_approved(d9_job_195c)
d9_st, d9_bd = execute(d9_job_195c)
d9_batch195c = batch_of(d9_job_195c)
d9_obl_195c_open = _int(sql1(
    "SELECT ro.id FROM remittance_obligations ro JOIN "
    "owner_settlements os ON os.id=ro.settlement_id WHERE "
    "os.tenant_id=1 AND os.migration_batch_id="
    f"{d9_batch195c} AND ro.status='OPEN'"))
d9_obl_195c_unk = _int(sql1(
    "SELECT ro.id FROM remittance_obligations ro JOIN "
    "owner_settlements os ON os.id=ro.settlement_id WHERE "
    "os.tenant_id=1 AND os.migration_batch_id="
    f"{d9_batch195c} AND ro.status='UNKNOWN'"))
d9_attempt_195c_null = _int(sql1(
    "SELECT id FROM remittance_attempts WHERE tenant_id=1 "
    f"AND obligation_id={d9_obl_195c_unk}"))
check("d9_195c_setup: the mixed job lands an OPEN obligation (F9, "
      "no attempt yet) and a batch-less attempt (F10)",
      d9_st == 200 and d9_obl_195c_open > 0
      and d9_attempt_195c_null > 0
      and sql1("SELECT COUNT(*) FROM remittance_attempts WHERE "
               f"id={d9_attempt_195c_null} AND batch_id IS NULL") == "1",
      f"st={d9_st} open_obl={d9_obl_195c_open} "
      f"null_attempt={d9_attempt_195c_null}")
# Open the cutover domains for the remittance entrance (the same
# fixture form as d9_195_blocked), draft a batch over the OPEN
# obligation so it gains a batch-bound attempt, then restore the
# original config values.
d9_cutover_orig_c = {}
for d9_row_cfg in (sql1(
        "SELECT GROUP_CONCAT(CONCAT(config_key, '=', value_json) "
        "SEPARATOR '||') FROM system_configs WHERE config_key IN "
        "('cutover_state:management_fee','cutover_state:expenses',"
        "'cutover_state:remittance')") or "").split("||"):
    if "=" in d9_row_cfg:
        d9_k, d9_v = d9_row_cfg.split("=", 1)
        d9_cutover_orig_c[d9_k] = d9_v
for d9_key in ("cutover_state:management_fee", "cutover_state:expenses",
               "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, "
         "updated_at) "
         f"VALUES ('{d9_key}', '\\\"ACTIVATED\\\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\\\"ACTIVATED\\\"'")
d9_batches_before = _int(sql1(
    "SELECT COUNT(*) FROM remittance_batches WHERE tenant_id=1"))
d9_st, d9_bd = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": d9_acct_b_id, "transfer_date": "2026-12-20",
    "obligation_ids": [d9_obl_195c_open]})
d9_batch_195c = _int(d9_bd.get("id")) if isinstance(d9_bd, dict) else -1
d9_attempt_195c_batch = _int(sql1(
    "SELECT id FROM remittance_attempts WHERE tenant_id=1 "
    f"AND obligation_id={d9_obl_195c_open}"))
for d9_key, d9_val in d9_cutover_orig_c.items():
    sql1("UPDATE system_configs SET value_json='"
         + d9_val.replace("'", "''") + "' "
         f"WHERE config_key='{d9_key}'")
check("d9_195c_draft: drafting a batch over the OPEN obligation "
      "creates a batch-bound attempt",
      d9_st == 201 and d9_batch_195c > 0
      and d9_attempt_195c_batch > 0
      and sql1("SELECT batch_id FROM remittance_attempts WHERE "
               f"id={d9_attempt_195c_batch}") == str(d9_batch_195c),
      f"st={d9_st} body={d9_bd} batch={d9_batch_195c} "
      f"attempt={d9_attempt_195c_batch}")
d9_st, d9_bd = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [
        {"attempt_id": d9_attempt_195c_null, "result": "UNKNOWN",
         "actual_amount": 0, "debit_confirmed": False,
         "bank_reference": "D9BANKREF5",
         "bank_value_date": "2026-11-25"},
        {"attempt_id": d9_attempt_195c_batch, "result": "SUCCEEDED",
         "actual_amount": 40000, "debit_confirmed": True,
         "bank_reference": "D9BANKREF6",
         "bank_value_date": "2026-11-25"}]})
check("d9_195c_mixed_ok: one import carrying a batch-less line "
      "FIRST and a batch-bound line second commits as a whole "
      "(201): both results are recorded, neither line rolls the "
      "other back",
      d9_st == 201
      and sql1("SELECT result FROM remittance_attempts WHERE "
               f"id={d9_attempt_195c_null}") == "UNKNOWN"
      and sql1("SELECT result FROM remittance_attempts WHERE "
               f"id={d9_attempt_195c_batch}") == "SUCCEEDED",
      f"st={d9_st} body={d9_bd}")
check("d9_195c_batch_state: the batch derives RESULT_RECORDED "
      "from its lines, the batch-less attempt still belongs to no "
      "batch, and no phantom batch was created for it",
      sql1("SELECT batch_status FROM remittance_batches WHERE "
           f"id={d9_batch_195c}") == "RESULT_RECORDED"
      and sql1("SELECT COUNT(*) FROM remittance_attempts WHERE "
               f"id={d9_attempt_195c_null} AND batch_id IS NULL") == "1"
      and _int(sql1("SELECT COUNT(*) FROM remittance_batches "
                    "WHERE tenant_id=1")) == d9_batches_before + 1,
      f"batch_status={sql1('SELECT batch_status FROM remittance_batches WHERE id=' + str(d9_batch_195c))} "
      f"batches={sql1('SELECT COUNT(*) FROM remittance_batches WHERE tenant_id=1')} "
      f"before={d9_batches_before}")

# =====================================================================
# 19-6: after share dissolution, re-importing the contract in a NEW
# job registers it anew; the original REJECTED staging row of the
# first job never revives.
# =====================================================================
d9_shares_job, _s, _b = run_job({
    "M4": [D9_M4_H,
           row(D9_M4_H, **{"持分キー": "SH-D91", "部屋キー": "U-D91",
                           "所有者キー": "PA-D9OWN", "持分分子": 1,
                           "持分分母": 2, "効力開始日": "2026-01-01",
                           "取得事由": "期初"}),
           row(D9_M4_H, **{"持分キー": "SH-D92", "部屋キー": "U-D91",
                           "所有者キー": "PA-D9OW2", "持分分子": 1,
                           "持分分母": 2, "効力開始日": "2026-01-01",
                           "取得事由": "期初"})],
})
walk_to_approved(d9_shares_job)
d9_st, d9_bd = execute(d9_shares_job)
check("d9_196_setup_shares: complete share group for U-D91 posts",
      d9_st == 200 and job_status(d9_shares_job) == "POSTED",
      f"{d9_st} {detail_of(d9_bd)}")
d9_rej_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-D9", "MC-D9", 所有者キー="PA-D9OWN", 精算主体キー="PA-D9PRI", 送金先当事者キー="PA-D9PAY")],
    "M5U": [M5U_H, m5u_row("CU-D9", "MC-D9", "U-D91")],
})
check("d9_196_rejected: contract over the shared interval is "
      "REJECTED at validation with E-SHARE-GATE",
      row_of(d9_rej_job, "M5", "MC-D9") == "REJECTED:0"
      and "E-SHARE-GATE" in (errors_of(d9_rej_job, "MC-D9") or ""),
      f"{row_of(d9_rej_job, 'M5', 'MC-D9')} / "
      f"{errors_of(d9_rej_job, 'MC-D9')}")
# Fixture: the shares are dissolved (the section 9.4 MASTER
# correction path is the product route; here the dissolved state is
# what the re-import must observe).
sql1("DELETE FROM ownership_shares WHERE tenant_id=1 AND unit_id="
     "(SELECT id FROM units WHERE tenant_id=1 AND "
     "unit_number='U-D91')")
d9_new_sheets = {
    "M5": [M5_H, m5_row("MC-D9", "MC-D9", 所有者キー="PA-D9OWN", 精算主体キー="PA-D9PRI", 送金先当事者キー="PA-D9PAY")],
    "M5U": [M5U_H, m5u_row("CU-D9", "MC-D9", "U-D91")],
}
d9_new_job, _s, _b = run_job(d9_new_sheets)
# H-3/P3-F1: run_job now uploads via upload_until_landed (bounded
# retry until staging rows land, UPLOAD-STATUS log lines), which
# supersedes the former one-shot re-upload that used to sit here.
# T-14 protection condition (unchanged): before treating any future
# d9_196 rows=0 failure as a product defect, first confirm whether
# the staging rows actually exist -- a failure WITH rows present is
# returned to the reviewer; a failure with rows absent is the known
# upload-loss artifact (see EXPECTED_ARTIFACTS.md).
d9_new_valid = row_of(d9_new_job, "M5", "MC-D9")
walk_to_approved(d9_new_job)
d9_st, d9_bd = execute(d9_new_job)
check("d9_196_reimport: after dissolution the same contract "
      "registers anew in a new job and posts",
      d9_new_valid == "VALID:1" and d9_st == 200
      and job_status(d9_new_job) == "POSTED"
      and _int(contract_id("MC-D9")) > 0,
      f"valid={d9_new_valid} st={d9_st} {detail_of(d9_bd)} "
      f"rows={sql1('SELECT COUNT(*) FROM import_staging_rows WHERE job_id=' + str(d9_new_job))} "
      f"errors={errors_of(d9_new_job, 'MC-D9')}")
check("d9_196_norevival: the original REJECTED staging row stays "
      "REJECTED (never revived) and exactly one contract exists",
      row_of(d9_rej_job, "M5", "MC-D9") == "REJECTED:0"
      and sql1("SELECT COUNT(*) FROM management_contracts WHERE "
               "tenant_id=1 AND contract_code='MC-D9'") == "1",
      f"orig={row_of(d9_rej_job, 'M5', 'MC-D9')}")

# =====================================================================
# 19-9: premise change after approval submission -> the approval
# expires (APPROVAL_EXPIRED) and a fresh approval package is
# required before the job can be approved again (spec 9.2).
# =====================================================================
d9_plan_199 = mk_plan(f"D9P-{TAG}", CUTOFF, FIRST_OPEN)
d9_job_199 = mk_job("OPENING", d9_plan_199)
upload(manager, d9_job_199, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(D9_ACCT_A, 50000)]}))
declare(d9_job_199, (("D9C-1", "ITEMS_DECLARED"),))
for d9_state in ("PARSING", "VALIDATING", "VALIDATION_DONE",
                 "DRY_RUNNING", "DRY_RUN_DONE", "APPROVAL_PENDING"):
    transition(d9_job_199, d9_state)
check("d9_199_setup: job reaches APPROVAL_PENDING with the "
      "approval package bound",
      job_status(d9_job_199) == "APPROVAL_PENDING"
      and sql1("SELECT approval_package_hash IS NOT NULL FROM "
               f"onboarding_import_jobs WHERE id={d9_job_199}") == "1",
      job_status(d9_job_199))
# Fixture premise change: the plan's required scopes change after
# the approval package was bound (spec 9.2 lists mapping / template
# / adjudication changes; the plan scope is a bound component of
# the package hash).
sql1("UPDATE onboarding_plans SET required_scopes = "
     "'{\"BUILDING\": {\"status\": \"REQUIRED\", \"identity_keys\": "
     "[\"BLD-1\", \"BLD-D9X\"]}, \"OPENING_ACCOUNTS\": {\"status\": "
     "\"NOT_APPLICABLE\", \"reason\": \"no opening balances\"}}' "
     f"WHERE id={d9_plan_199}")
d9_st, d9_bd = transition(d9_job_199, "APPROVED")
check("d9_199_expire: approving after the premise change expires "
      "the approval instead of approving (APPROVAL_EXPIRED)",
      job_status(d9_job_199) == "APPROVAL_EXPIRED",
      f"st={d9_st} body={d9_bd} status={job_status(d9_job_199)}")
d9_st, d9_bd = execute(d9_job_199)
check("d9_199_blocked: execute-posting on the expired job is "
      "refused (re-approval required)",
      d9_st == 409 and job_status(d9_job_199) == "APPROVAL_EXPIRED",
      f"{d9_st} {detail_of(d9_bd)}")
for d9_state in ("DRY_RUN_DONE", "APPROVAL_PENDING", "APPROVED"):
    d9_st, d9_bd = transition(d9_job_199, d9_state)
check("d9_199_reapprove: a fresh approval package + re-approval "
      "restores APPROVED under the changed premise",
      d9_st == 200 and job_status(d9_job_199) == "APPROVED",
      f"st={d9_st} body={d9_bd} status={job_status(d9_job_199)}")

# =====================================================================
# 19-10: old-side business arising during parallel running is
# included in the final incremental takeover delta; an old-side
# total that contains business NOT absorbed in the delta makes
# CUTOVER fail (spec 11.3).
# =====================================================================
d9_st, d9_bd = exec_c.call("POST", f"{G106}/plans", {
    "plan_code": f"PLD9-F1-{TAG}", "customer_name": "D9 Fixture KK",
    "cutoff_date": CUTOFF, "first_open_month": FIRST_OPEN,
    "required_scopes": {
        "OPENING_BALANCE": {"status": "REQUIRED",
                            "identity_keys": [D9_ACCT_C]}}})
d9_f1_plan = d9_bd.get("id", -1) if isinstance(d9_bd, dict) else -1
if d9_f1_plan > 0:
    exec_c.call("POST", f"{G106}/plans/{d9_f1_plan}/approve", {})
d9_f1_job = mk_job("OPENING", d9_f1_plan)
upload(manager, d9_f1_job, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(D9_ACCT_C, 1000000)]}))
declare(d9_f1_job, (("D9C-1", "ITEMS_DECLARED"),))
walk_to_approved(d9_f1_job)
d9_f1_res = execute(d9_f1_job)
d9_root_key = sql1(
    "SELECT source_identity_key FROM migration_batch_items "
    f"WHERE batch_id={batch_of(d9_f1_job)} AND "
    "object_category='OPENING_BALANCE' AND item_role='ROOT' LIMIT 1")
check("d9_1910_setup: F1 root posted for the takeover plan",
      (d9_f1_res[0] if d9_f1_res else 0) == 200 and bool(d9_root_key),
      f"root={d9_root_key}")
d9_st, d9_bd = manager.call("POST", f"{G106}/parallel-runs", {
    "plan_id": d9_f1_plan, "target_month": "2026-11"})
d9_run = d9_bd.get("id", -1) if isinstance(d9_bd, dict) else -1
d9_st_r, d9_bd_r = manager.call(
    "POST", f"{G106}/parallel-runs/{d9_run}/transition",
    {"to_status": "RUNNING"})
check("d9_1910_run: parallel run created and RUNNING",
      d9_run > 0 and d9_st_r == 200
      and (d9_bd_r.get("status") == "RUNNING"),
      f"run={d9_run} st={d9_st_r} {d9_bd_r}")


def d9_bank_fact(date, amount, ref):
    return {"kind": "BANK_FACT", "account_ref": "7650033",
            "txn_date": date, "amount": amount,
            "counterparty": "テスト ハナコ", "bank_ref": ref,
            "root_identity_key": d9_root_key}


def d9_takeover(facts):
    return manager.call(
        "POST", f"{G106}/parallel-runs/{d9_run}/takeover",
        {"boundary_at": "2026-11-30T23:59:59", "facts": facts})


d9_st, d9_bd = d9_takeover([d9_bank_fact("2026-11-10", 50000,
                                         "REF-D9-1")])
d9_wl = d9_bd.get("waterline") or {}
check("d9_1910_delta1: first incremental takeover absorbs the "
      "old-side fact (absorbed_total 50000)",
      d9_st == 200 and len(d9_bd.get("absorbed") or []) == 1
      and _int(d9_wl.get("absorbed_total")) == 50000,
      f"{d9_st} {detail_of(d9_bd)} wl={d9_wl}")
# New old-side business arising while the run is in flight.
d9_st, d9_bd = d9_takeover([d9_bank_fact("2026-11-20", 20000,
                                         "REF-D9-2")])
d9_wl = d9_bd.get("waterline") or {}
check("d9_1910_delta2: old-side business arising during parallel "
      "running is included in the final incremental delta "
      "(absorbed_total 70000)",
      d9_st == 200 and len(d9_bd.get("absorbed") or []) == 1
      and _int(d9_wl.get("absorbed_total")) == 70000,
      f"{d9_st} {detail_of(d9_bd)} wl={d9_wl}")
d9_st, d9_bd = manager.call(
    "POST", f"{G106}/parallel-runs/{d9_run}/transition",
    {"to_status": "COMPARED",
     "comparison_summary": {"old_side_total": 70000,
                            "parallel_month": "2026-11"},
     "diff_items": [{"kind": "BANK_FACT", "amount": 50000},
                    {"kind": "BANK_FACT", "amount": 20000}]})
check("d9_1910_compare: run reaches COMPARED",
      d9_st == 200 and d9_bd.get("status") == "COMPARED",
      f"{d9_st} {d9_bd}")
d9_st, d9_bd = exec_c.call(
    "POST", f"{G106}/parallel-runs/{d9_run}/decisions", {
        "decision": "CUTOVER", "effective_date": "2026-12-01",
        "old_side_total": 777777,
        "qualification_snapshot": {"plan_completeness_ok": True,
                                   "cutover_domains_ok": True}})
d9_run_state = sql1("SELECT status FROM parallel_runs "
                    f"WHERE id={d9_run}")
check("d9_1910_cutover_block: CUTOVER is refused when the "
      "old-side total contains business not absorbed in the delta "
      "(E-CUTOVER-FUND-DIFF, run stays COMPARED)",
      d9_st == 409 and "E-CUTOVER" in detail_of(d9_bd)
      and d9_run_state == "COMPARED",
      f"{d9_st} {detail_of(d9_bd)} run={d9_run_state}")
d9_st, d9_bd = exec_c.call(
    "POST", f"{G106}/parallel-runs/{d9_run}/decisions", {
        "decision": "CUTOVER", "effective_date": "2026-12-01",
        "old_side_total": 70000,
        "qualification_snapshot": {"plan_completeness_ok": True,
                                   "cutover_domains_ok": True}})
check("d9_1910_cutover_ok: with the old-side total fully absorbed "
      "in the delta, CUTOVER stands",
      d9_st == 200 and d9_bd.get("decision") == "CUTOVER",
      f"{d9_st} {d9_bd}")
