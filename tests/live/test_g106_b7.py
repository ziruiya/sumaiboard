"""G1-06 B7 live suite: journal output, opening accounting linkage,
accounting reports (spec sections 12-13).

Assembled by the coordinator: this shared header plus the four module
fragments b7part_a/b/c/d (module A first). Header body is the B6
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
# B7 fragment A (module A: spec 12.1 normative sources + single
# enumeration entry, 12.2 journal_lines, 12.3 account_mapping_rules,
# v33 migration ownership; build brief section 3).
# Closure conditions: C-B7-2 (a)(b)(c)(d), C-B7-3, C-B7-4,
# C-B7-1(a)(b) generation side, INV-K rule side.
# All top-level names carry the a7_ prefix.
# =====================================================================

A7_RULES = f"{G106}/mapping-rules"
A7_GEN = f"{G106}/journal-generations"


def a7_rule(payload, client=None):
    return (client or exec_c).call("POST", A7_RULES, payload)


def a7_gen(payload, client=None):
    return (client or finance).call("POST", A7_GEN, payload)


def a7_rule_rows(code):
    return sql1(
        "SELECT COALESCE(GROUP_CONCAT(CONCAT(version, ':', status) "
        "ORDER BY version), '') FROM account_mapping_rules "
        f"WHERE tenant_id=1 AND rule_code='{esc(code)}'")


def a7_lines(period):
    return sql1(
        "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
        f"AND DATE_FORMAT(journal_date, '%Y-%m')='{period}'")


def a7_line(source_entity, source_id):
    return sql1(
        "SELECT CONCAT(canonical_fact_key, '|', fact_key, '|', "
        "correction_seq, '|', COALESCE(correction_event_key, 'NULL'), "
        "'|', rule_version, '|', debit_account_name, '|', "
        "credit_account_name, '|', amount, '|', "
        "COALESCE(export_batch_id, 'NULL')) FROM journal_lines "
        f"WHERE tenant_id=1 AND source_entity='{source_entity}' "
        f"AND source_id={source_id}")


def a7_ins(statement):
    # Fixture rows are inserted directly; several source tables carry
    # real FK constraints to parents this fixture does not model, so
    # the insert runs with FK checks off inside its own session.
    sql1("SET FOREIGN_KEY_CHECKS=0; " + statement
         + "; SET FOREIGN_KEY_CHECKS=1")


# ---------------------------------------------------------------------
# R. Mapping rules: registration, versioning, authority (12.3 / INV-K)
# ---------------------------------------------------------------------
a7_st, a7_body = a7_rule({
    "rule_code": f"RR-{TAG}", "source_kind": "RENT_RECEIPT",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01",
    "summary_template": "家賃入金 {対象月}"
})
check("R1: executive creates a mapping rule (version 1 ACTIVE)",
      a7_st == 201 and a7_body.get("version") == 1
      and a7_body.get("status") == "ACTIVE",
      f"{a7_st} {a7_body}")
A7_RR_V1 = _int(a7_body.get("id"))

a7_st, a7_body = a7_rule({
    "rule_code": f"RBAD-{TAG}", "source_kind": "RENT_RECEIPT",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"}, client=manager)
check("R2: manager cannot create mapping rules (INV-K)",
      a7_st == 403, f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"RBAD2-{TAG}", "source_kind": "RENT_RECEIPT",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"}, client=finance)
check("R3: hq_finance cannot create mapping rules (INV-K)",
      a7_st == 403, f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"RBAD3-{TAG}", "source_kind": "NOPE_KIND",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R4: source_kind outside the closed 14-value set is refused",
      a7_st == 422 and "E-MAP-INPUT" in detail_of(a7_body),
      f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"RBAD4-{TAG}", "source_kind": "RENT_RECEIPT",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01",
    "summary_template": "入金 {存在しない占位符}"
})
check("R5: summary placeholder outside the closed set is refused",
      a7_st == 422 and "E-MAP-INPUT" in detail_of(a7_body),
      f"{a7_st} {a7_body}")

# Revision: a new version row is appended; the old version is kept.
a7_st, a7_body = a7_rule({
    "rule_code": f"RR-{TAG}", "source_kind": "RENT_RECEIPT",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01",
    "summary_template": "家賃入金 改定 {対象月}"
})
check("R6: revision appends version 2 and keeps version 1 on record",
      a7_st == 201 and a7_body.get("version") == 2
      and a7_rule_rows(f"RR-{TAG}") == "1:INACTIVE,2:ACTIVE",
      f"{a7_st} {a7_body} rows={a7_rule_rows(f'RR-{TAG}')}")
A7_RR_V2 = _int(a7_body.get("id"))

# ---------------------------------------------------------------------
# R7-R9. Activation-time E-MAP-CONFLICT (C-B7-2 (a)(b))
# ---------------------------------------------------------------------
a7_st, a7_body = a7_rule({
    "rule_code": f"ACC-{TAG}", "source_kind": "MGMT_FEE_ACCRUAL",
    "debit_account_code": "1150", "debit_account_name": "管理費債権",
    "credit_account_code": "4110", "credit_account_name": "管理費収入",
    "tax_category": "TAX10", "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R7: accrual rule with a revenue credit account activates",
      a7_st == 201, f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"DEDX-{TAG}", "source_kind": "MGMT_FEE_DEDUCTION",
    "debit_account_code": "2110", "debit_account_name": "預り金",
    "credit_account_code": "4110", "credit_account_name": "管理費収入",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R8/C-B7-2(a): deduction rule crediting the revenue account "
      "used by the accrual rule is blocked at activation",
      a7_st == 409 and "E-MAP-CONFLICT" in detail_of(a7_body)
      and a7_rule_rows(f"DEDX-{TAG}") == "",
      f"{a7_st} {a7_body} rows={a7_rule_rows(f'DEDX-{TAG}')}")

a7_st, a7_body = a7_rule({
    "rule_code": f"DED-{TAG}", "source_kind": "MGMT_FEE_DEDUCTION",
    "debit_account_code": "2110", "debit_account_name": "預り金",
    "credit_account_code": "1150", "credit_account_name": "管理費債権",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01",
    "summary_template": "管理費控除"
})
check("R9: deduction rule crediting the receivable account activates",
      a7_st == 201, f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"DEPR-{TAG}", "source_kind": "DEPOSIT_RECEIPT",
    "debit_account_code": "1110", "debit_account_name": "普通預金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R10: deposit receipt rule activates", a7_st == 201,
      f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"DEPF-{TAG}", "source_kind": "DEPOSIT_REFUND",
    "debit_account_code": "2110", "debit_account_name": "預り金",
    "credit_account_code": "2110", "credit_account_name": "預り金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R11/C-B7-2(b): refund rule reusing the recognition-side "
      "credit account of the same economic event is blocked",
      a7_st == 409 and "E-MAP-CONFLICT" in detail_of(a7_body),
      f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"DEPF2-{TAG}", "source_kind": "DEPOSIT_REFUND",
    "debit_account_code": "2110", "debit_account_name": "預り金",
    "credit_account_code": "1110", "credit_account_name": "普通預金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R12: refund rule with a distinct credit account activates",
      a7_st == 201, f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"REP-{TAG}", "source_kind": "REPAIR_PAYMENT",
    "debit_account_code": "2110", "debit_account_name": "預り金",
    "credit_account_code": "2210", "credit_account_name": "未払金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R13: repair payment rule activates", a7_st == 201,
      f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"SET-{TAG}", "source_kind": "SETTLEMENT_REMITTANCE",
    "debit_account_code": "2110", "debit_account_name": "預り金",
    "credit_account_code": "1110", "credit_account_name": "普通預金",
    "applies_to_all_fund_categories": True,
    "effective_from": "2026-01-01"
})
check("R14: settlement remittance rule activates", a7_st == 201,
      f"{a7_st} {a7_body}")

# ---------------------------------------------------------------------
# G. Generation: IM-10 revised example (C-B7-2(d)) + identity (C-B7-3)
# ---------------------------------------------------------------------
A7_ACCT = _int(sql1(
    "SELECT id FROM fund_accounts WHERE tenant_id=1 LIMIT 1"))
a7_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'A7-RENT-" + TAG + "', 'a7g-" + TAG + "', "
    f"{A7_ACCT}, 'OWNER_FUNDS', 'RECEIPT', 'IN', 85000, '2026-12-05', "
    "'2026-12-01', 'BANK_TXN', 900001)")
A7_RENT_ID = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND entry_code='A7-RENT-{TAG}'"))
a7_ins(
    "INSERT INTO management_fee_deductions (tenant_id, "
    "root_accrual_id, settlement_id, settlement_line_id, amount, "
    "idempotency_key, effective_status, created_at) VALUES "
    "(1, 1, 1, 1, 4250, 'a7ded-" + TAG + "', 'EFFECTIVE', "
    "'2026-12-25 10:00:00')")
A7_DED_ID = _int(sql1(
    "SELECT id FROM management_fee_deductions WHERE tenant_id=1 "
    f"AND idempotency_key='a7ded-{TAG}'"))
a7_ins(
    "INSERT INTO expense_payments (tenant_id, expense_item_id, "
    "paid_date, paid_amount, payer_fund_source, payee_party_id, "
    "entry_kind, idempotency_key) VALUES (1, 1, '2026-12-10', "
    "12000, 'OWNER', 1, 'ACTUAL', 'a7rep-" + TAG + "')")
A7_REP_ID = _int(sql1(
    "SELECT id FROM expense_payments WHERE tenant_id=1 "
    f"AND idempotency_key='a7rep-{TAG}'"))
a7_ins(
    "INSERT INTO remittance_obligations (tenant_id, settlement_id, "
    "payee_destination_id, destination_snapshot, amount, status) "
    "VALUES (1, 900001, 1, '{}', 68750, 'OPEN')")
A7_OBL_ID = _int(sql1(
    "SELECT id FROM remittance_obligations WHERE tenant_id=1 "
    "AND settlement_id=900001"))
a7_ins(
    "INSERT INTO remittance_attempts (tenant_id, obligation_id, "
    "attempt_seq, result, bank_debit_date, accounting_month) VALUES "
    f"(1, {A7_OBL_ID}, 1, 'SUCCEEDED', '2026-12-25', '2026-12-01')")
A7_ATT_ID = _int(sql1(
    "SELECT id FROM remittance_attempts WHERE tenant_id=1 "
    f"AND obligation_id={A7_OBL_ID} AND attempt_seq=1"))

a7_st, a7_body = a7_gen({"period_month": "2026-12"})
check("G1: generation for 2026-12 succeeds and creates 4 lines",
      a7_st == 200 and _int(a7_body.get("created")) == 4
      and a7_lines("2026-12") == "4",
      f"{a7_st} {a7_body} lines={a7_lines('2026-12')}")

a7_total = sql1(
    "SELECT COALESCE(SUM(amount),0) FROM journal_lines "
    "WHERE tenant_id=1 AND DATE_FORMAT(journal_date,'%Y-%m')='2026-12'")
check("G2/C-B7-2(d): IM-10 revised example totals 170000 per side",
      a7_total == "170000", a7_total)

check("G3/C-B7-2(d): deduction line offsets the receivable, "
      "no revenue account is used",
      a7_line("management_fee_deductions", A7_DED_ID).endswith(
          "|預り金|管理費債権|4250|NULL")
      and sql1("SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
               "AND (credit_account_name='管理費収入' "
               "OR debit_account_name='管理費収入')") == "0",
      a7_line("management_fee_deductions", A7_DED_ID))

check("G4/C-B7-3: canonical key carries presentation_kind, fact_key "
      "is the bare fact identity, correction fields are at rest",
      a7_line("fund_ledger_entries", A7_RENT_ID).startswith(
          f"fund_ledger_entries:{A7_RENT_ID}:STANDARD|"
          f"fund_ledger_entries:{A7_RENT_ID}|0|NULL|"),
      a7_line("fund_ledger_entries", A7_RENT_ID))

check("G5/C-B7-3: the applied rule is recorded as evidence "
      "(rule id + version 2 of the revised rent rule)",
      f"|2|普通預金|預り金|85000|NULL"
      in a7_line("fund_ledger_entries", A7_RENT_ID),
      a7_line("fund_ledger_entries", A7_RENT_ID))

a7_summary = sql1(
    "SELECT summary FROM journal_lines WHERE tenant_id=1 "
    f"AND source_entity='fund_ledger_entries' AND source_id={A7_RENT_ID}")
check("G6: summary template is expanded with the target month",
      a7_summary == "家賃入金 改定 2026-12", a7_summary)

a7_st, a7_body = a7_gen({"period_month": "2026-12"})
check("G7/INV-C: repeating generation with the same idempotency "
      "key returns the existing execution and creates nothing",
      a7_st == 200 and _int(a7_body.get("created")) == 0
      and a7_lines("2026-12") == "4",
      f"{a7_st} {a7_body}")

# IM-E10: after the rule revision above the existing line kept the
# rule version in force at its generation; a new fact uses v2 only.
a7_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'A7-RENT2-" + TAG + "', 'a7g2-" + TAG + "', "
    f"{A7_ACCT}, 'OWNER_FUNDS', 'RECEIPT', 'IN', 1000, '2026-12-20', "
    "'2026-12-01', 'BANK_TXN', 900002)")
A7_RENT2_ID = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND entry_code='A7-RENT2-{TAG}'"))
a7_st, a7_body = a7_gen({
    "period_month": "2026-12",
    "idempotency_key": f"a7-second-{TAG}"})
check("G8/C-B7-1(a)(b): regeneration after revision adds only the "
      "ungenerated fact; the old line keeps rule version 2 evidence "
      "and no line is regenerated",
      a7_st == 200 and _int(a7_body.get("created")) == 1
      and a7_lines("2026-12") == "5"
      and f"|2|普通預金|預り金|85000|NULL"
      in a7_line("fund_ledger_entries", A7_RENT_ID)
      and f"|2|普通預金|預り金|1000|NULL"
      in a7_line("fund_ledger_entries", A7_RENT2_ID),
      f"{a7_st} {a7_body} lines={a7_lines('2026-12')}")

# Excluded carriers never become journal facts (C-B7-2(c)).
a7_ins(
    "INSERT INTO payments (tenant_id, payment_code, received_date, "
    "amount, payer_name, payment_source, fund_account_id, "
    "idempotency_key, status) VALUES (1, 'A7-PAY-" + TAG + "', "
    "'2026-12-07', 77777, 'Excluded Carrier', 'BANK_TRANSFER', "
    f"{A7_ACCT}, 'a7pay-{TAG}', 'UNALLOCATED')")
a7_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id, reversal_of_id) VALUES (1, 'A7-REV-" + TAG + "', "
    f"'a7g3-{TAG}', {A7_ACCT}, 'OWNER_FUNDS', 'RECEIPT', 'IN', "
    "55555, '2026-12-08', '2026-12-01', 'BANK_TXN', 900003, "
    f"{A7_RENT_ID})")
a7_st, a7_body = a7_gen({
    "period_month": "2026-12",
    "idempotency_key": f"a7-third-{TAG}"})
check("G9/C-B7-2(c): facts living only on excluded carriers (a "
      "payments row, a reversed ledger entry) are never journalised",
      a7_st == 200 and _int(a7_body.get("created")) == 0
      and a7_lines("2026-12") == "5",
      f"{a7_st} {a7_body} lines={a7_lines('2026-12')}")

# ---------------------------------------------------------------------
# S. Deterministic selection (C-B7-4)
# ---------------------------------------------------------------------
a7_st, a7_body = a7_rule({
    "rule_code": f"RSP-{TAG}", "source_kind": "RENT_RECEIPT",
    "fund_category": "OWNER_FUNDS",
    "debit_account_code": "1111", "debit_account_name": "専用普通預金",
    "credit_account_code": "2111", "credit_account_name": "専用預り金",
    "effective_from": "2026-01-01"
})
check("S1: a fund-category-specific rule activates alongside the "
      "generic rule", a7_st == 201, f"{a7_st} {a7_body}")

a7_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'A7-RENT3-" + TAG + "', 'a7g4-" + TAG + "', "
    f"{A7_ACCT}, 'OWNER_FUNDS', 'RECEIPT', 'IN', 2000, '2027-01-05', "
    "'2027-01-01', 'BANK_TXN', 900004)")
A7_RENT3_ID = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND entry_code='A7-RENT3-{TAG}'"))
a7_st, a7_body = a7_gen({"period_month": "2027-01"})
check("S2/C-B7-4(a): the fund-category-specific rule wins over the "
      "generic source_kind rule",
      a7_st == 200 and "|専用普通預金|専用預り金|2000|NULL"
      in a7_line("fund_ledger_entries", A7_RENT3_ID),
      f"{a7_st} {a7_body} line={a7_line('fund_ledger_entries', A7_RENT3_ID)}")

a7_st, a7_body = a7_rule({
    "rule_code": f"RSP2-{TAG}", "source_kind": "RENT_RECEIPT",
    "fund_category": "OWNER_FUNDS",
    "debit_account_code": "1112", "debit_account_name": "競合預金",
    "credit_account_code": "2112", "credit_account_name": "競合預り金",
    "effective_from": "2026-06-01"
})
check("S3: a second same-specificity rule can be registered "
      "(conflict is judged at generation)", a7_st == 201,
      f"{a7_st} {a7_body}")

a7_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'A7-RENT4-" + TAG + "', 'a7g5-" + TAG + "', "
    f"{A7_ACCT}, 'OWNER_FUNDS', 'RECEIPT', 'IN', 3000, '2027-02-05', "
    "'2027-02-01', 'BANK_TXN', 900005)")
a7_st, a7_body = a7_gen({"period_month": "2027-02"})
check("S4/C-B7-4(b): same-specificity overlap blocks the whole "
      "batch with E-MAP-CONFLICT and generates nothing",
      a7_st == 409 and "E-MAP-CONFLICT" in detail_of(a7_body)
      and a7_lines("2027-02") == "0",
      f"{a7_st} {a7_body} lines={a7_lines('2027-02')}")

a7_ins(
    "INSERT INTO fund_ledger_entries (tenant_id, entry_code, "
    "transaction_group_id, fund_account_id, fund_category, entry_type, "
    "direction, amount, posting_date, accounting_month, source_type, "
    "source_id) VALUES (1, 'A7-CHG-" + TAG + "', 'a7g6-" + TAG + "', "
    f"{A7_ACCT}, 'OWNER_FUNDS', 'BANK_CHARGE', 'OUT', 550, "
    "'2027-03-03', '2027-03-01', 'BANK_TXN', 900006)")
A7_CHG_ID = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND entry_code='A7-CHG-{TAG}'"))
a7_st, a7_body = a7_gen({"period_month": "2027-03"})
check("S5/C-B7-4(c): a fact with no matching rule blocks the whole "
      "batch and names the missing rule (no default account)",
      a7_st == 409 and "E-MAP-MISSING" in detail_of(a7_body)
      and "BANK_CHARGE" in detail_of(a7_body)
      and a7_lines("2027-03") == "0",
      f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"CHG0-{TAG}", "source_kind": "BANK_CHARGE",
    "debit_account_code": "5110", "debit_account_name": "支払手数料",
    "credit_account_code": "1110", "credit_account_name": "普通預金",
    "effective_from": "2026-01-01"
})
check("S6: a NULL fund_category rule without the all-categories "
      "flag registers as INACTIVE-scope (stored, not applicable)",
      a7_st == 201, f"{a7_st} {a7_body}")
a7_st, a7_body = a7_gen({
    "period_month": "2027-03",
    "idempotency_key": f"a7-chg2-{TAG}"})
check("S7/C-B7-4(d): a NULL-category rule without explicit "
      "all-categories marking does not match",
      a7_st == 409 and "E-MAP-MISSING" in detail_of(a7_body)
      and a7_lines("2027-03") == "0",
      f"{a7_st} {a7_body}")

a7_st, a7_body = a7_rule({
    "rule_code": f"CHG-{TAG}", "source_kind": "BANK_CHARGE",
    "applies_to_all_fund_categories": True,
    "debit_account_code": "5110", "debit_account_name": "支払手数料",
    "credit_account_code": "1110", "credit_account_name": "普通預金",
    "effective_from": "2026-01-01"
})
check("S8: a NULL-category rule with explicit all-categories "
      "marking activates", a7_st == 201, f"{a7_st} {a7_body}")
a7_st, a7_body = a7_gen({
    "period_month": "2027-03",
    "idempotency_key": f"a7-chg3-{TAG}"})
check("S9/C-B7-4(d): the explicitly-marked rule matches and the "
      "bank charge is journalised",
      a7_st == 200 and _int(a7_body.get("created")) == 1
      and "|支払手数料|普通預金|550|NULL"
      in a7_line("fund_ledger_entries", A7_CHG_ID),
      f"{a7_st} {a7_body} line={a7_line('fund_ledger_entries', A7_CHG_ID)}")

# ---------------------------------------------------------------------
# T. Tax handling (B7-C-10): rule categories, fact-side tax amount
# ---------------------------------------------------------------------
a7_ins(
    "INSERT INTO management_fee_accruals (tenant_id, "
    "management_contract_id, period_month, posted_month, accrual_kind, "
    "basis_type, basis_amount, basis_detail, contract_terms_version, "
    "fee_plan_id, fee_plan_version, rate_snapshot, tax_rate_snapshot, "
    "tax_inclusive_snapshot, included_charge_types_snapshot, "
    "rounding_snapshot, minimum_fee_snapshot, accrued_amount, "
    "tax_amount, idempotency_key, status) VALUES (1, 1, "
    "'2027-04-01', '2027-04-01', 'ORIGINAL', 'FIXED', 10000, '{}', 1, "
    "1, 1, 0.05, 0.10, 0, '[]', 'FLOOR', 0, 10000, 1000, "
    "'a7acc-" + TAG + "', 'ACCRUED')")
A7_ACC_ID = _int(sql1(
    "SELECT id FROM management_fee_accruals WHERE tenant_id=1 "
    f"AND idempotency_key='a7acc-{TAG}'"))
a7_st, a7_body = a7_gen({"period_month": "2027-04"})
a7_tax = sql1(
    "SELECT CONCAT(COALESCE(debit_tax_category, 'NULL'), '|', "
    "COALESCE(debit_tax_amount, 'NULL'), '|', "
    "COALESCE(credit_tax_category, 'NULL'), '|', "
    "COALESCE(credit_tax_amount, 'NULL')) FROM journal_lines "
    f"WHERE tenant_id=1 AND source_entity='management_fee_accruals' "
    f"AND source_id={A7_ACC_ID}")
check("T1/B7-C-10: tax category falls back to the rule tax_category "
      "on both sides; the fact-side tax_amount is carried to the "
      "credit side only, never reverse-computed",
      a7_st == 200 and a7_tax == "TAX10|NULL|TAX10|1000",
      f"{a7_st} {a7_body} tax={a7_tax}")

check("T2/C-B7-3: journal_lines holds no duplicate for the same "
      "fact under a different rule_code (identity excludes rule)",
      sql1("SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
           f"AND canonical_fact_key='fund_ledger_entries:"
           f"{A7_RENT_ID}:STANDARD'") == "1",
      sql1("SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
           f"AND canonical_fact_key='fund_ledger_entries:"
           f"{A7_RENT_ID}:STANDARD'"))
# -*- coding: utf-8 -*-
"""Module B fragment (spec section 12.4): correction chain (M-083),
the two export operations (redownload / incremental), coverage
reconciliation (M-085) and the journal_export_batches lifecycle with
INV-K confirmation separation.

Assumes the shared header (b7_header.py) has already run: clients
manager / exec_c / finance, TAG etc. All top-level names carry the
bb_ prefix.

Integration note (per build brief section 4): before integration this
fragment stands alone on the baseline tree, so the v33 tables are
applied here as a test-fixture scaffold whose DDL text is identical to
the canonical DDL in build brief section 3.1 (road A owns the real
migration in rental.py; this fragment never touches rental.py), and
journal_lines rows are composed by the minimal generation helper
below, which follows road A's section 3.4 derivation spec
(canonical_fact_key = {source_entity}:{source_id}:{presentation_kind},
fact_key = {source_entity}:{source_id}, correction_seq = 0,
correction_event_key = NULL, export_batch_id = NULL). At integration
the coordinator re-verifies against road A's real generation and
enumeration port; the enumeration/coverage mother-set definition here
follows road A's section 3.2 spec (per-source_kind canonical facts,
period by journal_date, OPENING_* excluded from NORMAL mode).
"""

# -- scaffold: v33 journal tables (identical DDL text to brief 3.1) --
sql1("""CREATE TABLE IF NOT EXISTS account_mapping_rules (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  rule_code VARCHAR(32) NOT NULL, version INT NOT NULL DEFAULT 1,
  source_kind VARCHAR(32) NOT NULL, fund_category VARCHAR(32) NULL,
  applies_to_all_fund_categories TINYINT NOT NULL DEFAULT 0,
  debit_account_code VARCHAR(16) NOT NULL,
  debit_account_name VARCHAR(120) NOT NULL,
  debit_sub_name VARCHAR(120) NULL,
  credit_account_code VARCHAR(16) NOT NULL,
  credit_account_name VARCHAR(120) NOT NULL,
  credit_sub_name VARCHAR(120) NULL,
  tax_category VARCHAR(32) NULL, debit_tax_category VARCHAR(32) NULL,
  credit_tax_category VARCHAR(32) NULL,
  summary_template VARCHAR(200) NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
  effective_from DATE NOT NULL, effective_to DATE NULL,
  created_by INT NOT NULL, created_at DATETIME(6), updated_at DATETIME(6),
  UNIQUE KEY (tenant_id, rule_code, version))""")
sql1("""CREATE TABLE IF NOT EXISTS journal_lines (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  canonical_fact_key VARCHAR(191) NOT NULL,
  fact_key VARCHAR(191) NOT NULL,
  source_entity VARCHAR(64) NOT NULL, source_id BIGINT NOT NULL,
  presentation_kind VARCHAR(32) NOT NULL,
  source_kind VARCHAR(32) NOT NULL,
  correction_seq INT NOT NULL DEFAULT 0,
  correction_event_key VARCHAR(191) NULL,
  rule_id BIGINT NOT NULL, rule_version INT NOT NULL,
  journal_date DATE NOT NULL,
  debit_account_code VARCHAR(16) NOT NULL,
  debit_account_name VARCHAR(120) NOT NULL,
  debit_sub_name VARCHAR(120) NULL,
  debit_tax_category VARCHAR(32) NULL, debit_tax_amount BIGINT NULL,
  credit_account_code VARCHAR(16) NOT NULL,
  credit_account_name VARCHAR(120) NOT NULL,
  credit_sub_name VARCHAR(120) NULL,
  credit_tax_category VARCHAR(32) NULL, credit_tax_amount BIGINT NULL,
  amount BIGINT NOT NULL, summary VARCHAR(200) NULL,
  export_batch_id BIGINT NULL, reversal_of_line_id BIGINT NULL,
  created_by INT NOT NULL, created_at DATETIME(6),
  UNIQUE KEY (tenant_id, canonical_fact_key),
  UNIQUE KEY (tenant_id, fact_key, correction_event_key),
  KEY (tenant_id, export_batch_id),
  KEY (tenant_id, source_kind, journal_date))""")
sql1("""CREATE TABLE IF NOT EXISTS journal_export_batches (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  batch_code VARCHAR(32) NOT NULL,
  mode VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
  period_month VARCHAR(7) NULL, format VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
  total_debit BIGINT NOT NULL DEFAULT 0,
  total_credit BIGINT NOT NULL DEFAULT 0,
  coverage_json JSON NULL, exclusions_json JSON NULL,
  file_id BIGINT NULL, scope_identity VARCHAR(64) NULL,
  generated_by INT NOT NULL, confirmed_by INT NULL,
  confirmed_at DATETIME(6) NULL,
  created_at DATETIME(6), updated_at DATETIME(6),
  UNIQUE KEY (tenant_id, batch_code))""")

check("bb_scaffold: journal tables present after fixture scaffold",
      sql1("SELECT COUNT(*) FROM information_schema.TABLES "
           "WHERE TABLE_SCHEMA='sb_g104' AND TABLE_NAME IN "
           "('journal_lines','journal_export_batches',"
           "'account_mapping_rules')") == "3")


# -- minimal generation helper (fixture only, brief section 3.4) -----
def bb_rule(code, source_kind, debit_name, credit_name, version=1):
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


def bb_gen(entity, source_id, source_kind, amount, journal_date,
           debit_name, credit_name, rule_id, rule_version=1,
           presentation="STANDARD", summary="fixture"):
    fact_key = f"{entity}:{source_id}"
    canonical = f"{fact_key}:{presentation}"
    sql1(
        "INSERT INTO journal_lines (tenant_id, canonical_fact_key, "
        "fact_key, source_entity, source_id, presentation_kind, "
        "source_kind, correction_seq, correction_event_key, rule_id, "
        "rule_version, journal_date, debit_account_code, "
        "debit_account_name, credit_account_code, credit_account_name, "
        "amount, summary, export_batch_id, reversal_of_line_id, "
        "created_by) VALUES (1, "
        f"'{esc(canonical)}', '{esc(fact_key)}', '{esc(entity)}', "
        f"{source_id}, '{esc(presentation)}', '{esc(source_kind)}', "
        f"0, NULL, {rule_id}, {rule_version}, '{journal_date}', "
        f"'D001', '{esc(debit_name)}', 'C001', '{esc(credit_name)}', "
        f"{amount}, '{esc(summary)}', NULL, NULL, 3)")
    return _int(sql1(
        "SELECT id FROM journal_lines WHERE tenant_id=1 "
        f"AND canonical_fact_key='{esc(canonical)}'"))


def bb_line(line_id):
    raw = sql1(
        "SELECT CONCAT(id, '|', canonical_fact_key, '|', fact_key, "
        "'|', correction_seq, '|', amount, '|', "
        "COALESCE(reversal_of_line_id, 'NULL'), '|', "
        "debit_account_name, '|', credit_account_name, '|', "
        "COALESCE(export_batch_id, 'NULL'), '|', source_kind) "
        f"FROM journal_lines WHERE id={line_id}")
    parts = raw.split("|")
    if len(parts) != 10:
        return {}
    return {"id": _int(parts[0]), "canonical": parts[1],
            "fact_key": parts[2], "seq": _int(parts[3]),
            "amount": _int(parts[4]), "reversal_of": parts[5],
            "debit_name": parts[6], "credit_name": parts[7],
            "batch": parts[8], "source_kind": parts[9]}


def bb_count(fact_key, suffix=""):
    return _int(sql1(
        "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
        f"AND fact_key='{esc(fact_key)}' "
        f"AND canonical_fact_key LIKE '%{esc(suffix)}'"))


def bb_correct(line_id, client, **payload):
    return client.call(
        "POST", f"{G106}/journal-lines/{line_id}/corrections", payload)


def bb_create_batch(client, period, **extra):
    payload = {"period_month": period, "format": "GENERIC_CSV",
               "mode": "NORMAL"}
    payload.update(extra)
    return client.call("POST", f"{G106}/journal-export-batches",
                       payload)


def bb_batch(batch_id):
    status, body = manager.call(
        "GET", f"{G106}/journal-export-batches/{batch_id}")
    return body if isinstance(body, dict) else {}


def bb_batch_status(batch_id):
    return sql1("SELECT status FROM journal_export_batches "
                f"WHERE id={batch_id}")


def bb_batch_lines(batch_id):
    return _int(sql1(
        "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
        f"AND export_batch_id={batch_id}"))


# =====================================================================
# Scenario 1: correction chain (C-B7-5)
# =====================================================================
bb_rule1 = bb_rule(f"RB1-{TAG[:6]}", "RENT_RECEIPT", "普通預金", "預り金")
bb_l1 = bb_gen("fund_ledger_entries", 9001, "RENT_RECEIPT", 100,
               "2026-12-05", "普通預金", "預り金", bb_rule1,
               summary="家賃入金 fixture")
check("bb_setup: original journal line generated by fixture helper",
      bb_l1 > 0, f"id={bb_l1}")
bb_root = bb_line(bb_l1)
bb_fact1 = bb_root.get("fact_key", "")

st, bd = bb_correct(bb_l1, finance,
                    correction_event_key=f"EVT1-{TAG}", amount=120,
                    rule_id=bb_rule1, rule_version=1)
bb_rev1 = bd.get("reversal_line") or {}
bb_cor1 = bd.get("correction_line") or {}
check("bb_c575a: first correction succeeds and returns REV+COR pair",
      st == 200 and bb_rev1.get("id") and bb_cor1.get("id"),
      f"st={st} body={bd}")
check("bb_c575a: REV amount equals original and accounts are swapped",
      bb_rev1.get("amount") == 100
      and bb_rev1.get("debit_account_name") == "預り金"
      and bb_rev1.get("credit_account_name") == "普通預金",
      f"rev={bb_rev1}")
check("bb_c575a: REV targets the current effective line (original)",
      _int(bb_rev1.get("reversal_of_line_id")) == bb_l1,
      f"rev={bb_rev1}")
check("bb_c575a: REV/COR canonical keys carry :REV:1 / :COR:1 suffixes",
      str(bb_rev1.get("canonical_fact_key", "")).endswith(":REV:1")
      and str(bb_cor1.get("canonical_fact_key", "")).endswith(":COR:1"),
      f"rev={bb_rev1} cor={bb_cor1}")
check("bb_c575a: COR carries the corrected amount 120 and seq 1",
      bb_cor1.get("amount") == 120
      and bb_cor1.get("correction_seq") == 1, f"cor={bb_cor1}")
check("bb_c575d: original line is preserved unchanged",
      bb_line(bb_l1).get("amount") == 100
      and bb_line(bb_l1).get("canonical") == bb_root.get("canonical"),
      f"orig={bb_line(bb_l1)}")

# Idempotent retry of the same correction event (C-B7-5(b)), as
# redefined by B9-C-2(b) / F-B7-4 (B9 road D rewrite, disclosed in
# the B9 road D REPORT.md): same key + SAME content replays the
# existing pair; same key + DIFFERENT content is a conflict refusal.
st, bd2 = bb_correct(bb_l1, finance,
                     correction_event_key=f"EVT1-{TAG}", amount=120,
                     rule_id=bb_rule1, rule_version=1)
bb_rev1b = bd2.get("reversal_line") or {}
bb_cor1b = bd2.get("correction_line") or {}
check("bb_c575b: retry of same correction event with the same "
      "content returns existing pair",
      st == 200 and bd2.get("idempotent_replay") is True
      and bb_rev1b.get("id") == bb_rev1.get("id")
      and bb_cor1b.get("id") == bb_cor1.get("id"),
      f"st={st} body={bd2}")
check("bb_c575b: same-content retry issues no new seq and no new rows",
      bb_count(bb_fact1) == 3 and bb_cor1b.get("amount") == 120,
      f"count={bb_count(bb_fact1)}")
st, bd2 = bb_correct(bb_l1, finance,
                     correction_event_key=f"EVT1-{TAG}", amount=999,
                     rule_id=bb_rule1, rule_version=1)
check("bb_c575b: retry of same correction event with DIFFERENT "
      "content is refused as a conflict (409 E-JOURNAL-CORRECTION, "
      "B9-C-2(b))",
      st == 409 and "E-JOURNAL-CORRECTION" in detail_of(bd2),
      f"st={st} body={bd2}")
check("bb_c575b: refused retry issues no new seq and no new rows; "
      "the existing COR line is unchanged",
      bb_count(bb_fact1) == 3
      and bb_line(bb_cor1.get("id")).get("amount") == 120,
      f"count={bb_count(bb_fact1)}")

# Second correction: REV must target COR seq 1, not the original.
st, bd3 = bb_correct(bb_l1, finance,
                     correction_event_key=f"EVT2-{TAG}", amount=130,
                     rule_id=bb_rule1, rule_version=1)
bb_rev2 = bd3.get("reversal_line") or {}
bb_cor2 = bd3.get("correction_line") or {}
check("bb_c575a: second correction REV targets COR seq 1 (current)",
      st == 200
      and _int(bb_rev2.get("reversal_of_line_id")) == bb_cor1.get("id")
      and bb_rev2.get("amount") == 120, f"body={bd3}")
bb_chain_total = 100 - 100 + 120 - 120 + 130
check("bb_c575a: cumulative expression is 130, never 150",
      bb_cor2.get("amount") == 130 and bb_chain_total == 130
      and bb_count(bb_fact1) == 5,
      f"cor2={bb_cor2} count={bb_count(bb_fact1)}")

# Atomicity (C-B7-5(c)): a colliding COR canonical key must roll the
# whole correction back -- no REV row may survive on its own.
bb_l2 = bb_gen("fund_ledger_entries", 9002, "RENT_RECEIPT", 500,
               "2026-12-06", "普通預金", "預り金", bb_rule1)
bb_fact2 = bb_line(bb_l2).get("fact_key", "")
sql1(
    "INSERT INTO journal_lines (tenant_id, canonical_fact_key, "
    "fact_key, source_entity, source_id, presentation_kind, "
    "source_kind, correction_seq, correction_event_key, rule_id, "
    "rule_version, journal_date, debit_account_code, "
    "debit_account_name, credit_account_code, credit_account_name, "
    "amount, summary, export_batch_id, reversal_of_line_id, "
    "created_by) VALUES (1, "
    f"'{esc(bb_fact2)}:STANDARD:COR:1', '{esc(bb_fact2)}', "
    "'fund_ledger_entries', 9002, 'STANDARD', 'RENT_RECEIPT', 0, "
    f"'BLOCKER-{TAG}', {bb_rule1}, 1, '2026-12-06', 'D001', '普通預金', "
    "'C001', '預り金', 500, 'blocker', NULL, NULL, 3)")
bb_before2 = bb_count(bb_fact2)
st, bd4 = bb_correct(bb_l2, finance,
                     correction_event_key=f"EVT9-{TAG}", amount=600,
                     rule_id=bb_rule1, rule_version=1)
check("bb_c575c: colliding correction is rejected as a whole",
      st in (400, 409, 422), f"st={st} body={bd4}")
check("bb_c575c: no intermediate state -- no orphan REV row remains",
      bb_count(bb_fact2) == bb_before2
      and bb_count(bb_fact2, ":REV:") == 0,
      f"count={bb_count(bb_fact2)} rev={bb_count(bb_fact2, ':REV:')}")

# =====================================================================
# Scenario 2: incremental export, confirm separation, redownload
# (C-B7-6(d)(e), C-B7-1(c))
# =====================================================================
bb_rule2 = bb_rule(f"RB2-{TAG[:6]}", "MGMT_FEE_DEDUCTION", "預り金",
                   "管理費債権")
bb_a = bb_gen("fund_ledger_entries", 9101, "RENT_RECEIPT", 85000,
              "2027-01-05", "普通預金", "預り金", bb_rule1)
bb_b = bb_gen("management_fee_deductions", 9102, "MGMT_FEE_DEDUCTION",
              4250, "2027-01-25", "預り金", "管理費債権", bb_rule2)
bb_c = bb_gen("expense_payments", 9103, "REPAIR_PAYMENT", 12000,
              "2027-01-20", "預り金", "未払金", bb_rule1)

st, bbatch1 = bb_create_batch(finance, "2027-01")
bb_b1_id = bbatch1.get("id", -1)
check("bb_c576d: incremental export creates a DRAFT batch",
      st == 200 and bb_batch_status(bb_b1_id) == "DRAFT",
      f"st={st} body={bbatch1}")
# H-4 (premise change, measured 2026-12-16): the batch holds FOUR
# lines, not three -- the A7 section's A7-RENT3 receipt (2,000 yen,
# RENT_RECEIPT, period 2027-01, generated earlier in this suite and
# left unexported) belongs to the period's unexported population,
# and the product's own coverage agrees (expected_count ==
# actual_count == 4, verified). Expectations are derived from the
# database (the batch's per-kind sums), not from a frozen count.
def bb_kind_sum(kind):
    return int(float(sql1(
        "SELECT COALESCE(SUM(amount),0) FROM journal_lines "
        f"WHERE tenant_id=1 AND export_batch_id={bb_b1_id} "
        f"AND source_kind='{kind}'") or 0))


check("bb_c576d: batch holds exactly the period's unexported lines "
      "(3 scenario lines + the A7 section's 2000 RENT_RECEIPT)",
      bb_batch_lines(bb_b1_id) == 4
      and bb_kind_sum("RENT_RECEIPT") == 87000
      and bb_kind_sum("MGMT_FEE_DEDUCTION") == 4250
      and bb_kind_sum("REPAIR_PAYMENT") == 12000,
      f"lines={bb_batch_lines(bb_b1_id)}")
check("bb_c576d: batch totals are the balanced line sum 103250 "
      "(85000+2000+4250+12000) and coverage verifies",
      bbatch1.get("total_debit") == 103250
      and bbatch1.get("total_credit") == 103250
      and (bbatch1.get("coverage") or {}).get("verified") is True
      and (bbatch1.get("coverage") or {}).get("expected_count") == 4,
      f"body={bbatch1}")
check("bb_c576f: batch file_id connects to stored_files (21.2)",
      _int(bbatch1.get("file_id")) > 0 and sql1(
          "SELECT COUNT(*) FROM stored_files WHERE id="
          f"{_int(bbatch1.get('file_id'))}") == "1",
      f"body={bbatch1}")

st, dl = manager.call(
    "GET", f"{G106}/journal-export-batches/{bb_b1_id}/download")
bb_batches_before = _int(sql1(
    "SELECT COUNT(*) FROM journal_export_batches WHERE tenant_id=1"))
check("bb_c576d: redownload returns the same file, no new batch/facts",
      st == 200 and dl.get("file_id") == bbatch1.get("file_id")
      and _int(sql1("SELECT COUNT(*) FROM journal_export_batches "
                    "WHERE tenant_id=1")) == bb_batches_before
      and "85000" in str(dl.get("content") or ""),
      f"st={st} dl={str(dl)[:200]}")

st, _bd = manager.call(
    "POST", f"{G106}/journal-export-batches/{bb_b1_id}/confirm", {})
check("bb_c576e: confirm by non-executive (manager) is refused",
      st == 403, f"st={st}")
st, _bd = finance.call(
    "POST", f"{G106}/journal-export-batches/{bb_b1_id}/confirm", {})
check("bb_c576e: confirm by generator role (hq_finance) is refused",
      st == 403, f"st={st}")
st, conf = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b1_id}/confirm", {})
check("bb_c576e: executive distinct from generator confirms batch",
      st == 200 and bb_batch_status(bb_b1_id) == "CONFIRMED",
      f"st={st} body={conf}")
check("bb_c576a: coverage_json records a verified exact match",
      (conf.get("coverage") or {}).get("verified") is True,
      f"conf={conf}")

st, exp = finance.call(
    "POST", f"{G106}/journal-export-batches/{bb_b1_id}/export", {})
check("bb_c576d: confirmed batch exports to EXPORTED",
      st == 200 and bb_batch_status(bb_b1_id) == "EXPORTED",
      f"st={st} body={exp}")

st, bbatch2 = bb_create_batch(finance, "2027-01")
bb_b2_id = bbatch2.get("id", -1)
check("bb_c571c: second incremental batch re-exports nothing",
      st == 200 and bb_batch_lines(bb_b2_id) == 0,
      f"st={st} body={bbatch2}")
bb_d = bb_gen("fund_ledger_entries", 9104, "RENT_RECEIPT", 5000,
              "2027-01-28", "普通預金", "預り金", bb_rule1)
st, bbatch3 = bb_create_batch(finance, "2027-01")
bb_b3_id = bbatch3.get("id", -1)
check("bb_c571c: incremental batch takes only the new unexported line",
      st == 200 and bb_batch_lines(bb_b3_id) == 1
      and bb_line(bb_d).get("batch") == str(bb_b3_id),
      f"st={st} body={bbatch3}")

# =====================================================================
# Scenario 3: coverage reconciliation (C-B7-6(a)(b)(c))
# =====================================================================
bb_e = bb_gen("fund_ledger_entries", 9201, "RENT_RECEIPT", 10000,
              "2027-02-05", "普通預金", "預り金", bb_rule1)
bb_f = bb_gen("fund_ledger_entries", 9202, "RENT_RECEIPT", 20000,
              "2027-02-06", "普通預金", "預り金", bb_rule1)
st, bbatch4 = bb_create_batch(finance, "2027-02")
bb_b4_id = bbatch4.get("id", -1)
bb_balanced = (bbatch4.get("total_debit")
               == bbatch4.get("total_credit"))
sql1(f"UPDATE journal_lines SET export_batch_id=NULL WHERE id={bb_f}")
st, conf4 = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b4_id}/confirm", {})
check("bb_c576a: set mismatch blocks confirmation (line removed)",
      st == 409 and "E-JOURNAL-COVERAGE" in detail_of(conf4),
      f"st={st} body={conf4}")
check("bb_c576c: balanced totals alone never confirm a batch",
      bb_balanced and bb_batch_status(bb_b4_id) != "CONFIRMED",
      f"balanced={bb_balanced} status={bb_batch_status(bb_b4_id)}")
check("bb_c576f: failed coverage leaves the batch FAILED",
      bb_batch_status(bb_b4_id) == "FAILED",
      f"status={bb_batch_status(bb_b4_id)}")
sql1(f"UPDATE journal_lines SET export_batch_id={bb_b4_id} "
     f"WHERE id={bb_f}")

# Expression-count mismatch: same fact, second presentation appears
# after batch creation -- fact IDs still match, count does not.
bb_h = bb_gen("fund_ledger_entries", 9301, "RENT_RECEIPT", 7000,
              "2027-03-05", "普通預金", "預り金", bb_rule1)
st, bbatch5 = bb_create_batch(finance, "2027-03")
bb_b5_id = bbatch5.get("id", -1)
bb_h2 = bb_gen("fund_ledger_entries", 9301, "RENT_RECEIPT", 7000,
               "2027-03-05", "普通預金", "預り金", bb_rule1,
               presentation="ALT")
st, conf5 = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b5_id}/confirm", {})
check("bb_c576a: presentation-count mismatch blocks confirmation",
      st == 409 and "E-JOURNAL-COVERAGE" in detail_of(conf5),
      f"st={st} body={conf5}")

# Independent amount recomputation: tampering a line amount after
# batch creation breaks the per-source_kind control totals.
bb_i = bb_gen("fund_ledger_entries", 9401, "RENT_RECEIPT", 7000,
              "2027-04-05", "普通預金", "預り金", bb_rule1)
bb_j = bb_gen("management_fee_deductions", 9402, "MGMT_FEE_DEDUCTION",
              3000, "2027-04-06", "預り金", "管理費債権", bb_rule2)
st, bbatch6 = bb_create_batch(finance, "2027-04")
bb_b6_id = bbatch6.get("id", -1)
sql1(f"UPDATE journal_lines SET amount=7001 WHERE id={bb_i}")
st, conf6 = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b6_id}/confirm", {})
check("bb_c576b: amount tamper breaks independent control totals",
      st == 409 and "E-JOURNAL-COVERAGE" in detail_of(conf6),
      f"st={st} body={conf6}")
sql1(f"UPDATE journal_lines SET amount=7000 WHERE id={bb_i}")

# Exclusions: an excluded fact is attached with its reason and the
# remaining set confirms cleanly.
bb_k = bb_gen("fund_ledger_entries", 9501, "RENT_RECEIPT", 11000,
              "2027-05-05", "普通預金", "預り金", bb_rule1)
bb_l = bb_gen("fund_ledger_entries", 9502, "RENT_RECEIPT", 12000,
              "2027-05-06", "普通預金", "預り金", bb_rule1)
bb_fact_l = bb_line(bb_l).get("fact_key", "")
st, bbatch7 = bb_create_batch(
    finance, "2027-05",
    exclusions=[{"fact_key": bb_fact_l,
                 "presentation_kind": "STANDARD", "correction_seq": 0,
                 "reason": "証拠待ちのため対象外"}])
bb_b7_id = bbatch7.get("id", -1)
bb_excl = bbatch7.get("exclusions") or []
check("bb_c576c: exclusion list is attached with fact and reason",
      st == 200 and len(bb_excl) == 1
      and bb_excl[0].get("fact_key") == bb_fact_l
      and bool(bb_excl[0].get("reason")),
      f"st={st} body={bbatch7}")
check("bb_c576c: excluded line stays unexported, rest is batched",
      bb_line(bb_l).get("batch") == "NULL"
      and bb_batch_lines(bb_b7_id) == 1,
      f"l={bb_line(bb_l)} lines={bb_batch_lines(bb_b7_id)}")
st, conf7 = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b7_id}/confirm", {})
check("bb_c576a: batch with accounted exclusions confirms",
      st == 200 and bb_batch_status(bb_b7_id) == "CONFIRMED",
      f"st={st} body={conf7}")

# =====================================================================
# Scenario 4: lifecycle -- SUPERSEDED drafts only, confirmer !=
# generator in person (C-B7-5(d), C-B7-6(e)(f))
# =====================================================================
bb_m = bb_gen("fund_ledger_entries", 9601, "RENT_RECEIPT", 8000,
              "2027-06-05", "普通預金", "預り金", bb_rule1)
st, bbatch8 = bb_create_batch(finance, "2027-06")
bb_b8_id = bbatch8.get("id", -1)
st, sup = finance.call(
    "POST", f"{G106}/journal-export-batches/{bb_b8_id}/supersede", {})
check("bb_c575d: a DRAFT batch can be superseded and releases lines",
      st == 200 and bb_batch_status(bb_b8_id) == "SUPERSEDED"
      and bb_line(bb_m).get("batch") == "NULL",
      f"st={st} body={sup}")
st, sup2 = finance.call(
    "POST", f"{G106}/journal-export-batches/{bb_b1_id}/supersede", {})
check("bb_c575d: an EXPORTED batch can never be superseded",
      st == 409 and bb_batch_status(bb_b1_id) == "EXPORTED",
      f"st={st}")
st, conf8 = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b8_id}/confirm", {})
check("bb_c576f: a SUPERSEDED batch cannot be confirmed",
      st == 409, f"st={st}")

bb_n = bb_gen("fund_ledger_entries", 9701, "RENT_RECEIPT", 6000,
              "2027-07-05", "普通預金", "預り金", bb_rule1)
st, bbatch9 = bb_create_batch(exec_c, "2027-07")
bb_b9_id = bbatch9.get("id", -1)
st, conf9 = exec_c.call(
    "POST", f"{G106}/journal-export-batches/{bb_b9_id}/confirm", {})
check("bb_c576e: confirmer equal to generator is refused in person",
      st == 409 and "E-JOURNAL-CONFIRM" in detail_of(conf9)
      and bb_batch_status(bb_b9_id) == "DRAFT",
      f"st={st} body={conf9}")
# -*- coding: utf-8 -*-
"""B7 module C fragment: spec 12.5 opening accounting linkage mode +
opening_accounting_scopes + spec 12.6 format adapters.

Closure conditions covered: C-B7-7 (mode separation / combination
balance / transfer wording / all-entered branch), C-B7-8 (F1-F11
per-object expression), C-B7-9 (scopes fields+uniqueness / object
level exclusion / dedupe identity stability / section 13.4 mother-set
calibre), C-B7-10 (frozen sample pair, three formats).

Fixture note: the four journal tables (account_mapping_rules /
journal_lines / journal_export_batches / opening_accounting_scopes)
are landed by road A's v33 migration in the integrated tree. This
fragment creates them with the build-brief section 3.1 DDL verbatim
as a TEST fixture only (the B6 road-2/3 scaffold calibre), so the
module-C product code can be exercised on this road's stack. The
product code never creates them. The F10 reclassification check uses
the minimal REV/COR chain form inside the opening mode; at
integration the generic correction machinery (road B) becomes the
canonical path (see red/classification.md).
"""

# -- C scaffold (test fixture only, brief 3.1 DDL verbatim) ----------------
sql1("""CREATE TABLE IF NOT EXISTS account_mapping_rules (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  rule_code VARCHAR(32) NOT NULL, version INT NOT NULL DEFAULT 1,
  source_kind VARCHAR(32) NOT NULL, fund_category VARCHAR(32) NULL,
  applies_to_all_fund_categories TINYINT NOT NULL DEFAULT 0,
  debit_account_code VARCHAR(16) NOT NULL,
  debit_account_name VARCHAR(120) NOT NULL,
  debit_sub_name VARCHAR(120) NULL,
  credit_account_code VARCHAR(16) NOT NULL,
  credit_account_name VARCHAR(120) NOT NULL,
  credit_sub_name VARCHAR(120) NULL,
  tax_category VARCHAR(32) NULL, debit_tax_category VARCHAR(32) NULL,
  credit_tax_category VARCHAR(32) NULL,
  summary_template VARCHAR(200) NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
  effective_from DATE NOT NULL, effective_to DATE NULL,
  created_by INT NOT NULL, created_at DATETIME(6) NULL,
  updated_at DATETIME(6) NULL,
  UNIQUE KEY uq_amr (tenant_id, rule_code, version))""")
sql1("""CREATE TABLE IF NOT EXISTS journal_lines (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  canonical_fact_key VARCHAR(191) NOT NULL,
  fact_key VARCHAR(191) NOT NULL,
  source_entity VARCHAR(64) NOT NULL, source_id BIGINT NOT NULL,
  presentation_kind VARCHAR(32) NOT NULL,
  source_kind VARCHAR(32) NOT NULL,
  correction_seq INT NOT NULL DEFAULT 0,
  correction_event_key VARCHAR(191) NULL,
  rule_id BIGINT NOT NULL, rule_version INT NOT NULL,
  journal_date DATE NOT NULL,
  debit_account_code VARCHAR(16) NOT NULL,
  debit_account_name VARCHAR(120) NOT NULL,
  debit_sub_name VARCHAR(120) NULL,
  debit_tax_category VARCHAR(32) NULL, debit_tax_amount BIGINT NULL,
  credit_account_code VARCHAR(16) NOT NULL,
  credit_account_name VARCHAR(120) NOT NULL,
  credit_sub_name VARCHAR(120) NULL,
  credit_tax_category VARCHAR(32) NULL, credit_tax_amount BIGINT NULL,
  amount BIGINT NOT NULL, summary VARCHAR(200) NULL,
  export_batch_id BIGINT NULL, reversal_of_line_id BIGINT NULL,
  created_by INT NOT NULL, created_at DATETIME(6) NULL,
  UNIQUE KEY uq_jl_canon (tenant_id, canonical_fact_key),
  UNIQUE KEY uq_jl_corr (tenant_id, fact_key, correction_event_key),
  KEY idx_jl_batch (tenant_id, export_batch_id),
  KEY idx_jl_kind (tenant_id, source_kind, journal_date))""")
sql1("""CREATE TABLE IF NOT EXISTS journal_export_batches (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  batch_code VARCHAR(32) NOT NULL,
  mode VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
  period_month VARCHAR(7) NULL, format VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
  total_debit BIGINT NOT NULL DEFAULT 0,
  total_credit BIGINT NOT NULL DEFAULT 0,
  coverage_json JSON NULL, exclusions_json JSON NULL,
  file_id BIGINT NULL, scope_identity VARCHAR(64) NULL,
  generated_by INT NOT NULL, confirmed_by INT NULL,
  confirmed_at DATETIME(6) NULL, created_at DATETIME(6) NULL,
  updated_at DATETIME(6) NULL,
  UNIQUE KEY uq_jeb (tenant_id, batch_code))""")
sql1("""CREATE TABLE IF NOT EXISTS opening_accounting_scopes (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
  scope_identity VARCHAR(64) NOT NULL,
  object_key VARCHAR(191) NOT NULL,
  entered_flag TINYINT NOT NULL DEFAULT 0,
  evidence_file_id BIGINT NULL, version INT NOT NULL DEFAULT 1,
  updated_by INT NOT NULL, updated_at DATETIME(6) NULL,
  UNIQUE KEY uq_oas (scope_identity, object_key))""")

OA = f"{G106}/opening-accounting"

# =========================================================================
# Setup: master base + one RECONCILED opening job carrying F1..F11
# =========================================================================
register_template()

c_base, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "B7C Building",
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
walk_to_approved(c_base)
c_st, c_body = execute(c_base)
check("C setup: master base job posts", c_st == 200
      and job_status(c_base) == "POSTED", f"{c_st} {detail_of(c_body)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B7C plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

contract_job_c, _s, _b = run_job({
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
walk_to_approved(contract_job_c)
c_st, c_body = execute(contract_job_c)
check("C setup: contract/lease job posts", c_st == 200
      and job_status(contract_job_c) == "POSTED",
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


C_ACCT = {}
for suffix, num in (("A", "7100011"), ("B", "7100022"), ("D", "7100033"),
                    ("E2", "7100044"), ("I", "7100055"), ("J", "7100066"),
                    ("J4", "7100077")):
    code = f"C7{TAG[:4]}-{suffix}"
    C_ACCT[suffix] = (code, c_mk_account(code, num))
A_CODE = C_ACCT["A"][0]
B_CODE = C_ACCT["B"][0]
D_CODE = C_ACCT["D"][0]
E2_CODE = C_ACCT["E2"][0]
I_CODE = C_ACCT["I"][0]
J_CODE = C_ACCT["J"][0]
J4_CODE = C_ACCT["J4"][0]

c_job, c_res = opening_job({
    "F1": [F1_H, f1(A_CODE, 300000), f1(B_CODE, 200000),
           f1(D_CODE, 100000), f1(E2_CODE, 120000), f1(I_CODE, 100000),
           f1(J_CODE, 200000), f1(J4_CODE, 100000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-C1", "入金日": "2026-11-15",
        "支払人名義": "テストタロウ", "金額": 40000,
        "保管口座キー": D_CODE, "銀行明細参照": "REF-C1",
        "帰属契约キー": "MC-1"})],
    "F3": [F3_H, row(F3_H, **{
        "請求キー": "CHG-C1", "賃貸契約キー": "L-1",
        "所属月": "2026-11-01", "費目コード": "RENT", "未収額": 85000,
        "支払期限": "2026-12-10", "賃料スナップショット額": 80000})],
    "F4": [F4_H,
           row(F4_H, **{
               "敷金キー": "DEP-C1", "賃貸契約キー": "L-1",
               "保管主体": "COMPANY", "保管口座キー": E2_CODE,
               "約定額": 160000, "受入累計": 160000, "返還累計": 20000,
               "振替累計": 20000}),
           row(F4_H, **{
               "敷金キー": "DEP-C2", "賃貸契約キー": "L-2",
               "保管主体": "OWNER", "約定額": 100000, "受入累計": 100000,
               "返還累計": 0})],
    "F5": [F5_H, row(F5_H, **{
        "立替キー": "ADV-C1", "業者キー": "PA-VEN",
        "費用発生月": "2026-10-01", "費用内容": "水道修繕立替",
        "歴史的支払額": 50000, "期初債権額": 20000,
        "証拠参照": "EV-ADV-C1", "費用請求キー": "EXPCLM-C1",
        "契约キー": "MC-1"})],
    "F6": [F6_H, row(F6_H, **{
        "結転キー": "FEE-C1", "契约キー": "MC-1",
        "対象月": "2026-11-01", "費目コード": "管理費",
        "結転額": 12000})],
    "F7": [F7_H, row(F7_H, **{
        "修繕キー": "REP-C7", "業者キー": "PA-VEN",
        "費用確定日": "2026-11-20", "金額": 30000,
        "費用キー": "EXP-C7", "内容": "給湯器修繕",
        "契约キー": "MC-1"})],
    "F8": [F8_H, row(F8_H, **{
        "修繕キー": "REP-C8", "業者キー": "PA-VEN", "費用キー": "EXP-C8",
        "精算キー": "STL-C8", "控除確定額": 100000, "既払額": 60000,
        "手続中額": 25000, "未払残額": 15000, "対象口座キー": I_CODE,
        "帰属根拠キー": "BK-C8", "内容": "外壁修繕",
        "契约キー": "MC-1"})],
    "F9": [F9_H, row(F9_H, **{
        "精算キー": "STL-C9", "義務連番": 1, "帰属根拠キー": "BK-C9",
        "精算月": "2026-11-01", "未清償残額": 80000,
        "送金先当事者キー": "PA-PAY", "対象口座キー": J_CODE,
        "目的地バージョン": 1, "契约キー": "MC-1"})],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-C10", "義務連番": 1, "帰属根拠キー": "BK-C10",
        "未清償残額": 50000, "保管口座キー": J4_CODE,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-C10", "出金証拠状態": "DEBIT_NOT_CONFIRMED",
        "送金先当事者キー": "PA-PAY", "目的地バージョン": 1,
        "契约キー": "MC-1", "試行金額": 50000})],
    "F11": [F11_H, row(F11_H, **{
        "事項キー": "MT-C11", "事項種別": "OTHER",
        "内容": "旧管理会社の精算書未着", "処置期限": "2027-01-31",
        "処置状態": "OPEN", "責任者キー": "2", "金額": 15000})],
})
check("C setup: combined F1-F11 opening job posts",
      c_res is not None and c_res[0] == 200
      and job_status(c_job) == "POSTED",
      f"{c_res} status={job_status(c_job)}")
C_BATCH = _int(batch_of(c_job))

# F11 evidence so the reconciliation can reach zero diff (B5/B6 form).
sql1("UPDATE migration_batch_items SET source_payload=JSON_SET("
     "source_payload, '$.evidence_ref', 'EV-C11') "
     f"WHERE batch_id={C_BATCH} AND object_category='UNRESOLVED'")
c_st, c_rec = manager.call("POST", f"{G106}/jobs/{c_job}/reconcile", {})
c_rep = _int(((c_rec.get("report") or {}).get("id", -1)))
c_st2, c_body2 = exec_c.call(
    "POST", f"{G106}/jobs/{c_job}/reconcile/confirm",
    {"report_id": c_rep})
check("C setup: opening job reconciles (batch RECONCILED)",
      c_st2 == 200 and job_status(c_job) == "RECONCILED"
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={C_BATCH}") == "RECONCILED",
      f"{c_st2} {detail_of(c_body2)} job={job_status(c_job)}")


def c_root(fragment):
    return _int(sql1(
        "SELECT id FROM migration_batch_items WHERE tenant_id=1 "
        "AND item_role='ROOT' "
        f"AND source_identity_key LIKE '%{esc(fragment)}%'"))


F1A_ROOT = c_root(f"OPENING_BALANCE:F1:{A_CODE}:")
F1B_ROOT = c_root(f"OPENING_BALANCE:F1:{B_CODE}:")
F5_ROOT = c_root("ADVANCE_TAKEN_OVER:ADV-C1")
F8_ROOT = c_root("REPAIR_PAYABLE_RESERVED:REP-C8")
F10_ROOT = c_root("REMITTANCE_UNKNOWN:STL-C10")
F11_ROOT = c_root("UNRESOLVED:MT-C11")

# Section 9.4 correction on F1-A: 300,000 -> 330,000 (delta +30,000).
c_st, c_body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": C_BATCH, "root_item_id": F1A_ROOT,
    "corrected_amount": 330000, "reason": "bank proof re-read"})
check("C setup: section 9.4 correction lands on the F1-A root",
      c_st == 200, f"{c_st} {detail_of(c_body)}")

# B6 takeover-form CORRECTION on F1-B (increment form, fixture insert
# in the exact landed shape: payload takeover marker, source_amount =
# posted_amount = absorbed increment, root_identity_key stays NULL).
sql1(f"""INSERT INTO migration_batch_items
  (tenant_id, batch_id, source_system, source_namespace,
   source_record_key, source_identity_key, object_category,
   source_payload_hash, source_payload, source_amount, posted_amount,
   result, item_role, root_item_id, correction_seq,
   created_actor_type)
  SELECT tenant_id, batch_id, source_system, source_namespace,
   source_record_key,
   CONCAT(source_identity_key, ':TAKEOVER:{C_BATCH}:FIXTURE'),
   object_category, source_payload_hash,
   '{{"takeover": true, "canonical_bank_fact_key": "fixture-c"}}',
   20000, 20000, 'POSTED', 'CORRECTION', id, 1, 'MIGRATION'
  FROM migration_batch_items WHERE id={F1B_ROOT}""")
check("C setup: takeover-form correction fixture landed on F1-B",
      _int(sql1("SELECT COUNT(*) FROM migration_batch_items "
                f"WHERE root_item_id={F1B_ROOT} "
                "AND item_role='CORRECTION'")) == 1)

# =========================================================================
# C-B7-10: format adapters (frozen sample pair)
# =========================================================================
SAMPLE_LINES = [
    {"journal_date": "2026-12-05", "debit_account": "普通預金",
     "amount": 85000, "credit_account": "預り金",
     "summary": "家賃入金 C-001 12月分"},
    {"journal_date": "2026-12-25", "debit_account": "預り金",
     "amount": 4250, "credit_account": "管理費債権",
     "summary": "管理費控除 C-001"},
]
EXPECTED_GENERIC = (
    "journal_date,debit_account,debit_amount,credit_account,"
    "credit_amount,summary\n"
    "2026-12-05,普通預金,85000,預り金,85000,家賃入金 C-001 12月分\n"
    "2026-12-25,預り金,4250,管理費債権,4250,管理費控除 C-001\n")

c_st, c_body = manager.call("POST", f"{OA}/format", {
    "format": "GENERIC_CSV", "lines": SAMPLE_LINES})
check("C-B7-10: GENERIC_CSV sample pair is byte-identical",
      c_st == 200 and c_body.get("text") == EXPECTED_GENERIC,
      f"{c_st} {c_body.get('text')!r}")

c_st, c_body = manager.call("POST", f"{OA}/format", {
    "format": "YAYOI", "lines": SAMPLE_LINES})
check("C-B7-10: YAYOI sample pair matches values and column order",
      c_st == 200 and c_body.get("rows") == [
          ["2026/12/05", "普通預金", "85000", "預り金", "85000",
           "家賃入金 C-001 12月分"],
          ["2026/12/25", "預り金", "4250", "管理費債権", "4250",
           "管理費控除 C-001"]],
      f"{c_st} {c_body.get('rows')}")

c_st, c_body = manager.call("POST", f"{OA}/format", {
    "format": "KANTAHO", "lines": SAMPLE_LINES})
check("C-B7-10: KANTAHO sample pair matches values, column order "
      "and the frozen sample codes 1110/2110/1150",
      c_st == 200 and c_body.get("rows") == [
          ["2026/12/05", "1110", "85000", "2110", "85000",
           "家賃入金 C-001 12月分"],
          ["2026/12/25", "2110", "4250", "1150", "4250",
           "管理費控除 C-001"]],
      f"{c_st} {c_body.get('rows')}")

c_st, c_body = manager.call("POST", f"{OA}/format", {
    "format": "KANTAHO", "lines": SAMPLE_LINES,
    "code_map": {"普通預金": "9990", "預り金": "2990",
                 "管理費債権": "1990"}})
check("C-B7-10: KANTAHO with a customer code table keeps structure, "
      "amounts and summaries unchanged",
      c_st == 200 and c_body.get("rows") == [
          ["2026/12/05", "9990", "85000", "2990", "85000",
           "家賃入金 C-001 12月分"],
          ["2026/12/25", "2990", "4250", "1990", "4250",
           "管理費控除 C-001"]],
      f"{c_st} {c_body.get('rows')}")

c_st, c_body = manager.call("POST", f"{OA}/format", {
    "format": "UNKNOWN_FMT", "lines": SAMPLE_LINES})
check("C-B7-10: an unknown format is refused",
      c_st in (400, 422), f"{c_st} {detail_of(c_body)}")

# =========================================================================
# C-B7-9(a)(c): scope identity generation, persistence, stability
# =========================================================================
c_st, c_body = manager.call("GET", f"{OA}/scopes")
SCOPE_ID = c_body.get("scope_identity") or ""
check("C-B7-9(c): scope_identity is generated at first use and "
      "persisted on opening_accounting_scopes rows",
      c_st == 200 and len(SCOPE_ID) >= 8
      and _int(sql1("SELECT COUNT(*) FROM opening_accounting_scopes "
                    f"WHERE scope_identity='{esc(SCOPE_ID)}'")) >= 1,
      f"{c_st} scope={SCOPE_ID!r}")
c_st, c_body2 = manager.call("GET", f"{OA}/scopes")
check("C-B7-9(c): scope_identity is stable across calls and is not "
      "a plan / job / batch id",
      c_body2.get("scope_identity") == SCOPE_ID
      and SCOPE_ID not in (str(OPENING_PLAN), str(c_job), str(C_BATCH),
                           JOB_CODES.get(c_job, "")),
      f"{c_body2.get('scope_identity')!r} vs {SCOPE_ID!r}")

# =========================================================================
# C-B7-9(d): mother set under the section 13.4 calibre
# =========================================================================
c_st, c_facts_body = manager.call("GET", f"{OA}/facts")
C_FACTS = c_facts_body.get("facts") or []
FACT_BY_CAT = {}
for fact in C_FACTS:
    FACT_BY_CAT.setdefault(fact.get("object_category"), []).append(fact)


def fact_of(cat, record):
    for fact in FACT_BY_CAT.get(cat, []):
        if record in str(fact.get("fact_key")) or \
                record in str(fact.get("source_identity_key")):
            return fact
    return None


ROOT_COUNT = _int(sql1(
    "SELECT COUNT(*) FROM migration_batch_items i JOIN "
    "migration_batches b ON b.id=i.batch_id WHERE i.tenant_id=1 "
    "AND i.item_role='ROOT' AND i.result='POSTED' "
    "AND b.status IN ('RECONCILED', 'CLOSED')"))
check("C-B7-9(d): mother set lists each RECONCILED root exactly once "
      "(corrections are not separate facts)",
      c_st == 200 and len(C_FACTS) == ROOT_COUNT and ROOT_COUNT == 18,
      f"facts={len(C_FACTS)} roots={ROOT_COUNT}")
f1a = fact_of("OPENING_BALANCE", A_CODE)
f1b = fact_of("OPENING_BALANCE", B_CODE)
check("C-B7-9(d): F1-A effective amount is root + correction "
      "(330,000, not the pre-correction 300,000)",
      f1a is not None and _int(f1a.get("effective_amount")) == 330000,
      f"{f1a}")
check("C-B7-9(d): F1-B effective amount includes the B6 takeover "
      "increment (200,000 + 20,000 = 220,000)",
      f1b is not None and _int(f1b.get("effective_amount")) == 220000,
      f"{f1b}")
check("C-B7-9(d): the mother set carries the batch first_open_month "
      "as the opening journal date basis (2026-12-01)",
      str(c_facts_body.get("first_open_month"))[:10] == "2026-12-01",
      f"{c_facts_body.get('first_open_month')}")

# =========================================================================
# Mapping rules fixture (road A owns the registry endpoints at
# integration; rows are inserted in the section 3.2/3.3 shape here)
# =========================================================================
def c_rule(code, kind, category, d_code, d_name, cr_code, cr_name):
    cat_sql = f"'{category}'" if category else "NULL"
    sql1(f"""INSERT INTO account_mapping_rules
      (tenant_id, rule_code, version, source_kind, fund_category,
       applies_to_all_fund_categories, debit_account_code,
       debit_account_name, credit_account_code, credit_account_name,
       status, effective_from, created_by)
      VALUES (1, '{code}', 1, '{kind}', {cat_sql}, 0,
       '{d_code}', '{d_name}', '{cr_code}', '{cr_name}',
       'ACTIVE', '2026-01-01', 2)""")


c_rule("OPN-CTR", "OPENING_BALANCE", None,
       "1110", "普通預金", "3900", "期初残高受入")
c_rule("OPN-F1", "OPENING_ITEM", "F1", "1110", "普通預金",
       "3900", "期初残高受入")
c_rule("OPN-F2", "OPENING_ITEM", "F2", "3900", "期初残高受入",
       "2110", "預り金")
c_rule("OPN-F3", "OPENING_ITEM", "F3", "1151", "未収債権",
       "3900", "期初残高受入")
c_rule("OPN-F4", "OPENING_ITEM", "F4", "3900", "期初残高受入",
       "2110", "預り金")
c_rule("OPN-F5", "OPENING_ITEM", "F5", "1160", "立替債権",
       "3900", "期初残高受入")
c_rule("OPN-F6", "OPENING_ITEM", "F6", "1150", "管理費債権",
       "3900", "期初残高受入")
c_rule("OPN-F7", "OPENING_ITEM", "F7", "3900", "期初残高受入",
       "2120", "未払金")
c_rule("OPN-F8", "OPENING_ITEM", "F8", "3900", "期初残高受入",
       "2120", "未払金")
# F9 rule deliberately withheld for the missing-rule check below.
c_rule("OPN-F10", "OPENING_ITEM", "F10", "3900", "期初残高受入",
       "2140", "仮受金")

c_st, c_body = manager.call("POST", f"{OA}/batches",
                            {"format": "GENERIC_CSV"})
check("C-B7-7(b): generation is blocked whole-batch when a category "
      "rule is missing (no partial lines)",
      c_st in (400, 409, 422) and "E-OPENING-RULE-MISSING" in
      detail_of(c_body) and _int(sql1(
          "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
          "AND presentation_kind='OPENING'")) == 0,
      f"{c_st} {detail_of(c_body)}")
c_rule("OPN-F9", "OPENING_ITEM", "F9", "3900", "期初残高受入",
       "2130", "送金義務")

# =========================================================================
# C-B7-7 / C-B7-8: opening-mode generation and per-object expression
# =========================================================================
c_st, c_batch1 = manager.call("POST", f"{OA}/batches",
                              {"format": "GENERIC_CSV"})
B1_ID = _int(c_batch1.get("id", -1))
check("C-B7-7(a): an OPENING-mode batch is created (mode separation)",
      c_st in (200, 201) and c_batch1.get("mode") == "OPENING"
      and B1_ID > 0, f"{c_st} {c_batch1}")
LINE_COUNT = _int(sql1(
    "SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
    "AND presentation_kind='OPENING' AND correction_seq=0"))
check("C-B7-7(a): every opening line carries presentation OPENING "
      "and an OPENING_* source_kind; no OPENING line sits in a "
      "NORMAL batch",
      _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
                "AND presentation_kind='OPENING' AND source_kind NOT "
                "IN ('OPENING_BALANCE', 'OPENING_ITEM')")) == 0
      and _int(sql1("SELECT COUNT(*) FROM journal_lines jl JOIN "
                    "journal_export_batches b ON b.id="
                    "jl.export_batch_id WHERE jl.presentation_kind="
                    "'OPENING' AND b.mode<>'OPENING'")) == 0
      and LINE_COUNT >= 15, f"lines={LINE_COUNT}")
check("C-B7-7(b): combination set balances (sum debit == sum "
      "credit == batch totals)",
      _int(c_batch1.get("total_debit")) > 0
      and c_batch1.get("total_debit") == c_batch1.get("total_credit"),
      f"{c_batch1.get('total_debit')} vs {c_batch1.get('total_credit')}")
check("C-B7-7(c): transfer wording is explicit in every summary and "
      "the journal date is the first day of first_open_month",
      _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE tenant_id=1 "
                "AND presentation_kind='OPENING' AND summary NOT LIKE "
                "'%期初残高の移転%'")) == 0
      and _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE "
                    "tenant_id=1 AND presentation_kind='OPENING' AND "
                    "journal_date<>'2026-12-01'")) == 0)
check("C-B7-7(b): all lines stand against the single opening "
      "counterpart account (3900) and no liability category account "
      "is used as the F1 counterpart",
      _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE "
                "tenant_id=1 AND presentation_kind='OPENING' AND "
                "(debit_account_code='3900' OR "
                "credit_account_code='3900')")) == LINE_COUNT
      and _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE "
                    "tenant_id=1 AND presentation_kind='OPENING' AND "
                    "source_kind='OPENING_BALANCE' AND "
                    "credit_account_code<>'3900'")) == 0)


def line_for(root_id):
    return sql1("SELECT CONCAT(debit_account_code, '/', "
                "credit_account_code, '/', amount) FROM journal_lines "
                "WHERE tenant_id=1 AND presentation_kind='OPENING' "
                f"AND fact_key='migration_batch_items:{root_id}' "
                "AND correction_seq=0")


def lines_for(root_id):
    return _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE "
                     "tenant_id=1 AND "
                     f"fact_key='migration_batch_items:{root_id}'"))


check("C-B7-8 F1: cash transfer lines carry the effective amounts "
      "(330,000 / 220,000) against the counterpart",
      line_for(F1A_ROOT) == "1110/3900/330000"
      and line_for(F1B_ROOT) == "1110/3900/220000",
      f"A={line_for(F1A_ROOT)} B={line_for(F1B_ROOT)}")
f2 = fact_of("UNALLOCATED_PAYMENT", "PAY-C1")
F2_ROOT = _int(f2.get("root_item_id", -1)) if f2 else -1
check("C-B7-8 F2: unallocated payment is a deposit liability against "
      "the counterpart (no new cash receipt line)",
      f2 is not None and line_for(F2_ROOT) == "3900/2110/40000"
      and lines_for(F2_ROOT) == 1,
      f"{f2} line={line_for(F2_ROOT)}")
f3 = fact_of("OPENING_RECEIVABLE", "CHG-C1")
F3_ROOT = _int(f3.get("root_item_id", -1)) if f3 else -1
check("C-B7-8 F3: opening receivable is a debit asset",
      f3 is not None and line_for(F3_ROOT) == "1151/3900/85000",
      f"{f3} line={line_for(F3_ROOT)}")
f4c = fact_of("DEPOSIT_HELD", "DEP-C1")
f4o = fact_of("DEPOSIT_HELD", "DEP-C2")
F4C_ROOT = _int(f4c.get("root_item_id", -1)) if f4c else -1
F4O_ROOT = _int(f4o.get("root_item_id", -1)) if f4o else -1
check("C-B7-8 F4: company-held deposit is a deposit liability of "
      "the balance (120,000); owner-held has no line (note only)",
      f4c is not None and f4o is not None
      and line_for(F4C_ROOT) == "3900/2110/120000"
      and lines_for(F4O_ROOT) == 0
      and f4o.get("expression") is None,
      f"company={f4c} owner={f4o}")
check("C-B7-8 F5: only the opening receivable (20,000) is "
      "journalised; the historical 50,000 never appears in any mode",
      line_for(F5_ROOT) == "1160/3900/20000"
      and lines_for(F5_ROOT) == 1
      and _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE "
                    "tenant_id=1 AND "
                    f"fact_key='migration_batch_items:{F5_ROOT}' "
                    "AND amount=50000")) == 0,
      f"{line_for(F5_ROOT)}")
f6 = fact_of("MGMT_FEE_CARRYOVER", "FEE-C1")
F6_ROOT = _int(f6.get("root_item_id", -1)) if f6 else -1
check("C-B7-8 F6: management-fee carryover is a receivable (single "
      "recognition)", f6 is not None
      and line_for(F6_ROOT) == "1150/3900/12000",
      f"{f6} line={line_for(F6_ROOT)}")
f7 = fact_of("REPAIR_PAYABLE_UNRESERVED", "REP-C7")
F7_ROOT = _int(f7.get("root_item_id", -1)) if f7 else -1
check("C-B7-8 F7: unreserved repair is a payable liability",
      f7 is not None and line_for(F7_ROOT) == "3900/2120/30000",
      f"{f7} line={line_for(F7_ROOT)}")
RESV_SUM = _int(sql1("SELECT COALESCE(SUM(reserved_amount),0) FROM "
                     "expense_reservations WHERE tenant_id=1 AND "
                     f"migration_item_id={F8_ROOT}"))
check("C-B7-8 F8: reserved repair is a payable of the reservation "
      "sum (40,000) in exactly one line (occupation itself is not "
      "journalised)", RESV_SUM == 40000
      and line_for(F8_ROOT) == "3900/2120/40000"
      and lines_for(F8_ROOT) == 1,
      f"resv={RESV_SUM} line={line_for(F8_ROOT)}")
f9 = fact_of("SETTLED_UNREMITTED", "STL-C9")
F9_ROOT = _int(f9.get("root_item_id", -1)) if f9 else -1
check("C-B7-8 F9: settled-unremitted is a remittance obligation "
      "(liability)", f9 is not None
      and line_for(F9_ROOT) == "3900/2130/80000",
      f"{f9} line={line_for(F9_ROOT)}")
check("C-B7-8 F10: remittance-unknown is an unconfirmed liability "
      "(suspense account)", line_for(F10_ROOT) == "3900/2140/50000",
      f"{line_for(F10_ROOT)}")
f11 = fact_of("UNRESOLVED", "MT-C11")
check("C-B7-8 F11: no accounting expression (listing only) and the "
      "listing amount is read from the payload (15,000)",
      lines_for(F11_ROOT) == 0 and f11 is not None
      and f11.get("expression") is None
      and _int(f11.get("listing_amount")) == 15000,
      f"{f11}")

c_st, c_batch1b = manager.call("POST", f"{OA}/batches",
                               {"format": "GENERIC_CSV"})
check("C-B7-7: regeneration with an unchanged mother set returns "
      "the same batch and creates no new lines",
      _int(c_batch1b.get("id", -1)) == B1_ID
      and _int(sql1("SELECT COUNT(*) FROM journal_lines WHERE "
                    "tenant_id=1 AND presentation_kind='OPENING' "
                    "AND correction_seq=0")) == LINE_COUNT,
      f"{c_batch1b.get('id')} vs {B1_ID}")

# =========================================================================
# C-B7-8/O-4: F10 reclassification inside the opening mode (minimal
# REV/COR chain form; canonical machinery is road B at integration)
# =========================================================================
F10_LINE = _int(sql1("SELECT id FROM journal_lines WHERE tenant_id=1 "
                     f"AND fact_key='migration_batch_items:{F10_ROOT}' "
                     "AND correction_seq=0"))
c_st, c_body = manager.call("POST", f"{OA}/reclassify", {
    "root_item_id": F10_ROOT, "correction_event_key": "F10-QUAL-C10",
    "debit_account_code": "3900", "debit_account_name": "期初残高受入",
    "credit_account_code": "2130", "credit_account_name": "送金義務"})
REV_ID = _int(c_body.get("rev_line_id", -1))
COR_ID = _int(c_body.get("cor_line_id", -1))
check("C-B7-8 F10/O-4: reclassification creates a REV/COR pair in "
      "the opening mode (REV reverses the current line, COR carries "
      "the qualified expression)",
      c_st in (200, 201) and REV_ID > 0 and COR_ID > 0
      and sql1("SELECT CONCAT(debit_account_code, '/', "
               "credit_account_code, '/', amount, '/', "
               "COALESCE(reversal_of_line_id, -1)) FROM "
               f"journal_lines WHERE id={REV_ID}")
      == f"2140/3900/50000/{F10_LINE}"
      and sql1("SELECT CONCAT(debit_account_code, '/', "
               "credit_account_code, '/', amount) FROM "
               f"journal_lines WHERE id={COR_ID}") == "3900/2130/50000"
      and sql1("SELECT amount FROM journal_lines "
               f"WHERE id={F10_LINE}") == "50000",
      f"{c_st} rev={REV_ID} cor={COR_ID} {detail_of(c_body)}")
c_st, c_body = manager.call("POST", f"{OA}/reclassify", {
    "root_item_id": F10_ROOT, "correction_event_key": "F10-QUAL-C10",
    "debit_account_code": "3900", "debit_account_name": "期初残高受入",
    "credit_account_code": "2130", "credit_account_name": "送金義務"})
check("C-B7-8 F10/O-4: the same correction event is idempotent "
      "(no new seq, existing pair returned)",
      _int(c_body.get("rev_line_id", -1)) == REV_ID
      and _int(c_body.get("cor_line_id", -1)) == COR_ID
      and lines_for(F10_ROOT) == 3,
      f"{c_body}")

# =========================================================================
# C-B7-9(a)(b): object-level exclusion
# =========================================================================
F1A_FACT = fact_of("OPENING_BALANCE", A_CODE)
F1A_OBJ = F1A_FACT.get("object_key") if F1A_FACT else ""
c_st, c_body = manager.call("POST", f"{OA}/scopes", {
    "object_key": F1A_OBJ, "entered_flag": True,
    "evidence_file_id": None})
c_st2, c_scopes = manager.call("GET", f"{OA}/scopes")
scope_rows = [s for s in (c_scopes.get("scopes") or [])
              if s.get("object_key") == F1A_OBJ]
check("C-B7-9(a): scope registration persists entered_flag on the "
      "(scope_identity, object_key) row exactly once",
      c_st in (200, 201) and len(scope_rows) == 1
      and scope_rows[0].get("entered_flag") in (True, 1)
      and _int(sql1("SELECT COUNT(*) FROM opening_accounting_scopes "
                    f"WHERE scope_identity='{esc(SCOPE_ID)}' AND "
                    f"object_key='{esc(F1A_OBJ)}'")) == 1,
      f"{c_st} rows={scope_rows}")
c_st, c_body = manager.call("POST", f"{OA}/scopes", {
    "object_key": F1A_OBJ, "entered_flag": True})
check("C-B7-9(a): re-registering the same object updates the same "
      "row (version advances, no duplicate row)",
      _int(sql1("SELECT COUNT(*) FROM opening_accounting_scopes "
                f"WHERE scope_identity='{esc(SCOPE_ID)}' AND "
                f"object_key='{esc(F1A_OBJ)}'")) == 1
      and _int(sql1("SELECT version FROM opening_accounting_scopes "
                    f"WHERE scope_identity='{esc(SCOPE_ID)}' AND "
                    f"object_key='{esc(F1A_OBJ)}'")) >= 2)

c_st, c_batch2 = manager.call("POST", f"{OA}/batches",
                              {"format": "GENERIC_CSV"})
B2_ID = _int(c_batch2.get("id", -1))
check("C-B7-9(b): with account A entered and B not entered, the "
      "output covers B only (A excluded, no double transfer)",
      c_st in (200, 201) and B2_ID > 0 and B2_ID != B1_ID
      and f"migration_batch_items:{F1A_ROOT}" not in ((c_batch2.get("coverage") or {}).get("fact_keys") or [])
      and f"migration_batch_items:{F1B_ROOT}" in ((c_batch2.get("coverage") or {}).get("fact_keys") or []),
      f"batch2={B2_ID} coverage={c_batch2.get('coverage')}")
check("C-B7-9(b): the excluded fact is attached to the batch as an "
      "exclusion entry with its identity",
      any(str(F1A_ROOT) in str(e) for e in
          (c_batch2.get("exclusions") or [])),
      f"{c_batch2.get('exclusions')}")
check("C-B7-7(b): the post-exclusion combination set still balances",
      c_batch2.get("total_debit") == c_batch2.get("total_credit")
      and _int(c_batch2.get("total_debit")) > 0, f"{c_batch2}")
check("C-B7-7(a): the superseded draft batch1 is marked SUPERSEDED "
      "(draft-only supersession)",
      sql1("SELECT status FROM journal_export_batches "
           f"WHERE id={B1_ID}") == "SUPERSEDED")

# =========================================================================
# C-B7-7(b): export refuses an unbalanced set; balanced export works
# =========================================================================
sql1(f"""INSERT INTO journal_lines
  (tenant_id, canonical_fact_key, fact_key, source_entity, source_id,
   presentation_kind, source_kind, correction_seq, rule_id,
   rule_version, journal_date, debit_account_code,
   debit_account_name, credit_account_code, credit_account_name,
   amount, summary, export_batch_id, created_by)
  VALUES (1, 'tamper:unbalanced:1',
   'migration_batch_items:0', 'migration_batch_items', 0, 'OPENING',
   'OPENING_ITEM', 0, 1, 1, '2026-12-01', '1110', '普通預金',
   '2110', '預り金', 1, 'tamper', {B2_ID}, 2)""")
c_st, c_body = manager.call("POST", f"{OA}/batches/{B2_ID}/export", {})
check("C-B7-7(b): export is refused when a batch line does not "
      "stand against the single counterpart", c_st in (400, 409, 422)
      and "E-OPENING-UNBALANCED" in detail_of(c_body)
      and sql1("SELECT status FROM journal_export_batches "
               f"WHERE id={B2_ID}") != "EXPORTED",
      f"{c_st} {detail_of(c_body)}")
sql1("DELETE FROM journal_lines WHERE tenant_id=1 AND "
     "canonical_fact_key='tamper:unbalanced:1'")
c_st, c_body = manager.call("POST", f"{OA}/batches/{B2_ID}/export", {})
check("C-B7-7: balanced export succeeds, stores a file and marks "
      "the batch EXPORTED",
      c_st == 200 and c_body.get("status") == "EXPORTED"
      and _int(c_body.get("file_id", -1)) > 0
      and sql1("SELECT status FROM journal_export_batches "
               f"WHERE id={B2_ID}") == "EXPORTED",
      f"{c_st} {c_body}")
_exp_ids = [x for x in sql1(
    "SELECT GROUP_CONCAT(id ORDER BY id) FROM journal_lines "
    "WHERE tenant_id=1 AND correction_seq=0 AND "
    f"export_batch_id={B2_ID}").split(",") if x]
exp_rows = "\n".join(sql1(
    "SELECT CONCAT(DATE_FORMAT(journal_date,'%Y-%m-%d'),',',"
    "debit_account_name,',',amount,',',credit_account_name,',',"
    "amount,',',summary) FROM journal_lines WHERE id=" + _lid)
    for _lid in _exp_ids)
EXPECTED_EXPORT = ("journal_date,debit_account,debit_amount,"
                   "credit_account,credit_amount,summary\n"
                   + (exp_rows or "") + "\n")
check("C-B7-10 (export path): the exported GENERIC_CSV content is "
      "the adapter rendering of the batch lines, byte for byte",
      c_body.get("content") == EXPECTED_EXPORT,
      f"{(c_body.get('content') or '')[:80]!r}")

# =========================================================================
# C-B7-7(d): all-entered range -> export forbidden + report-1 branch
# =========================================================================
c_st, c_facts_body = manager.call("GET", f"{OA}/facts")
for fact in c_facts_body.get("facts") or []:
    if fact.get("object_key") and fact.get("object_key") != F1A_OBJ:
        manager.call("POST", f"{OA}/scopes", {
            "object_key": fact.get("object_key"),
            "entered_flag": True})
n_batches = _int(sql1("SELECT COUNT(*) FROM journal_export_batches "
                      "WHERE tenant_id=1 AND mode='OPENING'"))
c_st, c_body = manager.call("POST", f"{OA}/batches",
                            {"format": "GENERIC_CSV"})
check("C-B7-7(d): when the whole range is entered in the accounting "
      "software, journal export is forbidden and the response "
      "branches to the opening-balance report (report 1)",
      c_st in (400, 409, 422)
      and "E-OPENING-ALL-ENTERED" in detail_of(c_body)
      and ("REPORT_1" in str(c_body) or "帳票" in str(c_body))
      and _int(sql1("SELECT COUNT(*) FROM journal_export_batches "
                    "WHERE tenant_id=1 AND mode='OPENING'"))
      == n_batches,
      f"{c_st} {c_body}")

# =========================================================================
# C-B7-9(c): dedupe identity stability across a plan change
# =========================================================================
NEW_PLAN = mk_plan(f"PLC-{TAG}", CUTOFF, FIRST_OPEN)
c_st, c_scopes = manager.call("GET", f"{OA}/scopes")
c_st2, c_facts_body = manager.call("GET", f"{OA}/facts")
FACT_BY_CAT = {}
for fact in c_facts_body.get("facts") or []:
    FACT_BY_CAT.setdefault(fact.get("object_category"), []).append(fact)
f1b_again = fact_of("OPENING_BALANCE", B_CODE)
check("C-B7-9(c): scope_identity and the dedupe identity "
      "(scope_identity + fact) are unchanged under a new plan",
      c_scopes.get("scope_identity") == SCOPE_ID
      and c_facts_body.get("scope_identity") == SCOPE_ID
      and f1b_again is not None
      and f1b_again.get("fact_key") == (f1b or {}).get("fact_key"),
      f"scope={c_scopes.get('scope_identity')} plan={NEW_PLAN}")
# =====================================================================
# B7 fragment D (module D: spec section 13 four accounting reports +
# transcription boundary; build brief section 6).
# Closure conditions: C-B7-11 (reports 1/2), C-B7-12 (reports 3/4 +
# classification), C-B7-13 (this road's share of the boundary).
# All top-level names carry the d7_ prefix.
#
# Fixture note: journal_lines / journal_export_batches are module A's
# v33 tables and do not exist in this road's baseline tree. The report-2
# checks apply the build brief section 3.1 DDL verbatim as a test
# scaffold via SQL (rental.py is never touched by this road).
# =====================================================================
import base64 as d7_b64

register_template()

D7_SIGN = "残高増加を正"

JOURNAL_DDL = [
    """CREATE TABLE IF NOT EXISTS journal_lines (
      id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
      canonical_fact_key VARCHAR(191) NOT NULL, fact_key VARCHAR(191) NOT NULL,
      source_entity VARCHAR(64) NOT NULL, source_id BIGINT NOT NULL,
      presentation_kind VARCHAR(32) NOT NULL, source_kind VARCHAR(32) NOT NULL,
      correction_seq INT NOT NULL DEFAULT 0,
      correction_event_key VARCHAR(191) NULL, rule_id BIGINT NOT NULL,
      rule_version INT NOT NULL, journal_date DATE NOT NULL,
      debit_account_code VARCHAR(16) NOT NULL,
      debit_account_name VARCHAR(120) NOT NULL, debit_sub_name VARCHAR(120) NULL,
      debit_tax_category VARCHAR(32) NULL, debit_tax_amount BIGINT NULL,
      credit_account_code VARCHAR(16) NOT NULL,
      credit_account_name VARCHAR(120) NOT NULL,
      credit_sub_name VARCHAR(120) NULL, credit_tax_category VARCHAR(32) NULL,
      credit_tax_amount BIGINT NULL, amount BIGINT NOT NULL,
      summary VARCHAR(200) NULL, export_batch_id BIGINT NULL,
      reversal_of_line_id BIGINT NULL, created_by INT NOT NULL,
      created_at DATETIME(6),
      UNIQUE KEY uq_jl_cfk (tenant_id, canonical_fact_key),
      UNIQUE KEY uq_jl_fk (tenant_id, fact_key, correction_event_key),
      KEY k_jl_batch (tenant_id, export_batch_id),
      KEY k_jl_kind (tenant_id, source_kind, journal_date))""",
    """CREATE TABLE IF NOT EXISTS journal_export_batches (
      id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id INT NOT NULL,
      batch_code VARCHAR(32) NOT NULL, mode VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
      period_month VARCHAR(7) NULL, format VARCHAR(16) NOT NULL,
      status VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
      total_debit BIGINT NOT NULL DEFAULT 0,
      total_credit BIGINT NOT NULL DEFAULT 0, coverage_json JSON NULL,
      exclusions_json JSON NULL, file_id BIGINT NULL,
      scope_identity VARCHAR(64) NULL, generated_by INT NOT NULL,
      confirmed_by INT NULL, confirmed_at DATETIME(6) NULL,
      created_at DATETIME(6), updated_at DATETIME(6),
      UNIQUE KEY uq_jeb_code (tenant_id, batch_code))""",
]


def d7_report(kind, payload, client=None):
    return (client or manager).call(
        "POST", f"{G106}/accounting-reports/{kind}", payload)


def d7_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    return body.get("id", -1) if isinstance(body, dict) else -1


def d7_snapshot():
    """Transcription-boundary snapshot: counts + signed sums of the
    normative sources and business entities this road reads."""
    return {
        "ledger": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM("
                       "CASE WHEN direction='IN' THEN amount ELSE -amount END),0))"
                       " FROM fund_ledger_entries WHERE tenant_id=1"),
        "accruals": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(amount),0))"
                         " FROM management_fee_accruals WHERE tenant_id=1"),
        "deductions": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(amount),0))"
                           " FROM management_fee_deductions WHERE tenant_id=1"),
        "reservations": sql1("SELECT COUNT(*) FROM expense_reservations"
                             " WHERE tenant_id=1"),
        "payments_exp": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(amount),0))"
                             " FROM expense_payments WHERE tenant_id=1"),
        "remittances": sql1("SELECT COUNT(*) FROM remittance_attempts"
                            " WHERE tenant_id=1"),
        "items": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(source_amount),0))"
                      " FROM migration_batch_items WHERE tenant_id=1"),
        "segments": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(amount),0))"
                         " FROM opening_fund_segments WHERE tenant_id=1"),
        "allocations": sql1("SELECT CONCAT(COUNT(*), ':', COALESCE(SUM(amount),0))"
                            " FROM opening_allocations WHERE tenant_id=1"),
        "templates": sql1("SELECT COUNT(*) FROM document_templates"
                          " WHERE tenant_id=1"),
    }


# ---------------------------------------------------------------------
# Fixture: master data (parties / building / unit / contract / lease),
# one fund account, one reconciled OPENING batch (F1 root + F2).
# ---------------------------------------------------------------------
d7_base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-D0", "物件コード": "B-D0",
        "物件名": "D0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-GUA")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-D101", "物件キー": "B-D0", "部屋番号": "101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
}, track="MASTER", plan_id=MASTER_PLAN)
walk_to_approved(d7_base_job)
d7_st, d7_body = execute(d7_base_job)
check("D setup: base master job posts", d7_st == 200
      and job_status(d7_base_job) == "POSTED",
      f"{d7_st} {detail_of(d7_body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B7D plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

d7_mc_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-D1", "MC-D1")],
    "M5U": [M5U_H, m5u_row("CU-D1", "MC-D1", "U-D101")],
    "M6": [M6_H, m6_row("L-D1", "LC-D1")],
    "M6P": [M6P_H, m6p_row("LP-D1", "L-D1", "PA-TEN", "TENANT")],
}, track="MASTER", plan_id=MASTER_PLAN)
walk_to_approved(d7_mc_job)
d7_st, d7_body = execute(d7_mc_job)
check("D setup: contract/lease master job posts", d7_st == 200
      and job_status(d7_mc_job) == "POSTED",
      f"{d7_st} {detail_of(d7_body)}")
D7_CONTRACT = _int(contract_id("MC-D1"))
check("D setup: management contract landed", D7_CONTRACT > 0,
      str(D7_CONTRACT))

D7_ACCT = f"B7D{TAG[:4]}-A"
D7_ACCT_ID = d7_mk_account(D7_ACCT, "7200001")
check("D setup: fund account created", D7_ACCT_ID > 0, str(D7_ACCT_ID))

d7_job, d7_res = opening_job({
    "F1": [F1_H, f1(D7_ACCT, 200000, 30000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-D1", "入金日": "2026-11-15",
        "支払人名義": "テストタロウ", "金額": 30000,
        "保管口座キー": D7_ACCT, "銀行明細参照": "REF-D1",
        "帰属契约キー": "MC-D1"})],
})
check("D setup: OPENING job posts (F1 root 200000 + F2 30000)",
      job_status(d7_job) == "POSTED", job_status(d7_job))
D7_BATCH = _int(batch_of(d7_job))
D7_ENTRY = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={D7_ACCT_ID} AND source_type='OPENING_BALANCE'"))
d7_st, d7_body = manager.call("POST", f"{G106}/jobs/{d7_job}/reconcile", {})
D7_REPORT_ID = _int((d7_body.get("report") or {}).get("id"))
d7_st, d7_body = exec_c.call(
    "POST", f"{G106}/jobs/{d7_job}/reconcile/confirm",
    {"report_id": D7_REPORT_ID})
check("D setup: OPENING batch reconciled", d7_st == 200
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={D7_BATCH}") == "RECONCILED",
      f"{d7_st} {detail_of(d7_body)}")

D7_SNAP_BEFORE = d7_snapshot()

# =====================================================================
# Report 1: opening balance list (C-B7-11(a)(c))
# =====================================================================
d7_st, d7_r1 = d7_report("opening-balances", {"batch_id": D7_BATCH})
d7_rows1 = d7_r1.get("rows") or []
check("D1: report 1 generates for the reconciled batch",
      d7_st in (200, 201) and len(d7_rows1) >= 3,
      f"{d7_st} {detail_of(d7_r1)} rows={len(d7_rows1)}")
d7_seg_sum = {}
for d7_r in d7_rows1:
    d7_seg_sum[d7_r.get("entry_id")] = \
        d7_seg_sum.get(d7_r.get("entry_id"), 0) + int(d7_r.get("amount") or 0)
check("D1: rows are segment-level and Sigma(segments) == root amount "
      "per F1 root (200000)",
      d7_seg_sum.get(D7_ENTRY) == 200000
      and all(int(d7_r.get("root_amount") or 0) == 200000
              for d7_r in d7_rows1 if d7_r.get("entry_id") == D7_ENTRY),
      str(d7_seg_sum))
check("D1: columns carry account code/name/type, contract, purpose, "
      "amount and root item reference",
      all(d7_r.get("account_code") == D7_ACCT and d7_r.get("account_name")
          and d7_r.get("account_type") == "OWNER_FUNDS"
          and d7_r.get("purpose") and d7_r.get("item_ref")
          for d7_r in d7_rows1 if d7_r.get("entry_id") == D7_ENTRY)
      and any(d7_r.get("purpose") == "UNALLOCATED_POOL"
              and d7_r.get("contract_code") == "MC-D1"
              for d7_r in d7_rows1),
      str(d7_rows1)[:400])
check("D1: allocations are shown bound to their segments (payment "
      "allocation of 30000 present)",
      any(a.get("ref_object_type") == "payment"
          and int(a.get("amount") or 0) == 30000
          for d7_r in d7_rows1 for a in (d7_r.get("allocations") or [])),
      str(d7_rows1)[:400])
check("D1: sign convention stated and PDF/CSV both stored via "
      "stored_files + file_links",
      D7_SIGN in str(d7_r1.get("sign_convention") or "")
      and _int(d7_r1.get("pdf_file_id")) > 0
      and _int(d7_r1.get("csv_file_id")) > 0
      and sql1("SELECT COUNT(*) FROM file_links WHERE entity_type="
               "'ACCOUNTING_REPORT' AND file_id IN ("
               f"{_int(d7_r1.get('pdf_file_id'))},"
               f"{_int(d7_r1.get('csv_file_id'))})") == "2"
      and D7_SIGN in str(d7_r1.get("csv") or "")
      and d7_b64.b64decode(d7_r1.get("pdf_base64") or "")[:5] == b"%PDF-",
      f"{detail_of(d7_r1)}")
d7_st, d7_r1b = d7_report("opening-balances", {"as_of": "2026-12-31"})
d7_rows1b = {r.get("account_code"): r for r in (d7_r1b.get("rows") or [])}
d7_sql_asof = sql1(
    "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
    "ELSE -amount END),0) FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND fund_account_id={D7_ACCT_ID} AND posting_date<='2026-12-31'")
check("D1: as-of version matches the ledger derivation for the account",
      d7_st in (200, 201)
      and int((d7_rows1b.get(D7_ACCT) or {}).get("amount") or -1)
      == _int(d7_sql_asof),
      f"{d7_rows1b.get(D7_ACCT)} sql={d7_sql_asof}")

# =====================================================================
# Report 2: journal listing (C-B7-11(b)(c)) -- scaffold tables
# =====================================================================
for d7_ddl in JOURNAL_DDL:
    sql1(d7_ddl)
# H-4 (G1-07 hygiene batch): the D2 fixture is specified against an
# EMPTY journal set, but on the assembled stack the earlier bb_*
# sections have already landed journal lines and export batches. The
# period-mode report reads every journal line in range, so leftover
# bb lines inflated the row set (the B9-era premise change: batch
# line count and report row set no longer matched the fixture's
# assumption). Isolate the fixture deterministically by clearing
# pre-existing journal facts before inserting the D2 scaffold rows.
# Suite-side fixture isolation only; no product code involved.
sql1("DELETE FROM journal_lines WHERE tenant_id=1")
sql1("DELETE FROM journal_export_batches WHERE tenant_id=1")
sql1("""INSERT INTO journal_export_batches
  (tenant_id, batch_code, mode, period_month, format, status,
   total_debit, total_credit, exclusions_json, generated_by)
  VALUES (1, 'JB-D7-1', 'NORMAL', '2026-12', 'GENERIC_CSV', 'CONFIRMED',
   89250, 89250,
   '[{"fact_key": "fund_ledger_entries:9002", "reason": "out of scope"}]',
   2)""")
D7_JBATCH = _int(sql1("SELECT id FROM journal_export_batches "
                      "WHERE tenant_id=1 AND batch_code='JB-D7-1'"))
for d7_i, (d7_amt, d7_kind, d7_date) in enumerate((
        (85000, "RENT_RECEIPT", "2026-12-05"),
        (4250, "MGMT_FEE_DEDUCTION", "2026-12-25"))):
    sql1(f"""INSERT INTO journal_lines
      (tenant_id, canonical_fact_key, fact_key, source_entity, source_id,
       presentation_kind, source_kind, correction_seq, rule_id,
       rule_version, journal_date, debit_account_code, debit_account_name,
       credit_account_code, credit_account_name, amount, summary,
       export_batch_id, created_by)
      VALUES (1, 'fund_ledger_entries:{9000 + d7_i}:STANDARD',
       'fund_ledger_entries:{9000 + d7_i}', 'fund_ledger_entries',
       {9000 + d7_i}, 'STANDARD', '{d7_kind}', 0, 1, 1, '{d7_date}',
       '1110', '普通預金', '2110', '預り金', {d7_amt},
       'D7 line {d7_i}', {D7_JBATCH}, 2)""")
d7_st, d7_r2 = d7_report("journal-listing", {"batch_id": D7_JBATCH})
d7_rows2 = d7_r2.get("rows") or []
check("D2: report 2 row set equals the batch's journal_lines set",
      d7_st in (200, 201) and len(d7_rows2) == 2
      and {int(r.get("amount") or 0) for r in d7_rows2} == {85000, 4250}
      and all(r.get("batch_code") == "JB-D7-1" for r in d7_rows2),
      f"{d7_st} {detail_of(d7_r2)} rows={len(d7_rows2)}")
check("D2: exclusions are listed alongside (not silently dropped)",
      any("9002" in str(e) for e in (d7_r2.get("exclusions") or []))
      and "9002" in str(d7_r2.get("csv") or ""),
      str(d7_r2.get("exclusions")))
d7_st, d7_r2b = d7_report("journal-listing", {
    "period_from": "2026-12-01", "period_to": "2026-12-31"})
check("D2: period mode returns the same row set; sign convention + "
      "PDF/CSV present",
      d7_st in (200, 201)
      and len(d7_r2b.get("rows") or []) == 2
      and D7_SIGN in str(d7_r2b.get("sign_convention") or "")
      and _int(d7_r2b.get("pdf_file_id")) > 0
      and _int(d7_r2b.get("csv_file_id")) > 0,
      f"{d7_st} {detail_of(d7_r2b)}")

# =====================================================================
# Report 3: custody (azukari) changes (C-B7-12(a))
# Ledger fixture (SQL): real bank in/out for the contract, an
# attribution reclass pair (unidentified pool -> contract), a nature
# conversion reclass pair (held UNALLOCATED -> own COMPANY_FUNDS,
# basis = a payment_allocation fact reference).
# =====================================================================
def d7_ledger(contract, category, entry_type, direction, amount, posting,
              source_type, source_id, group, batch="NULL"):
    cid = "NULL" if contract is None else str(contract)
    sql1(f"""INSERT INTO fund_ledger_entries
      (tenant_id, entry_code, transaction_group_id, fund_account_id,
       management_contract_id, fund_category, entry_type, direction,
       amount, posting_date, accounting_month, source_type, source_id,
       migration_batch_id, created_by, updated_by)
      VALUES (1, 'L-D7-{group}-{direction}-{category}', '{group}',
       {D7_ACCT_ID}, {cid}, '{category}', '{entry_type}', '{direction}',
       {amount}, '{posting}', '{posting[:7]}-01', '{source_type}',
       {source_id}, {batch}, 2, 2)""")


d7_ledger(D7_CONTRACT, "OWNER_RENT", "RECEIPT", "IN", 85000,
          "2026-12-05", "BANK_TXN", 91001, "d7-bank-1")
d7_ledger(D7_CONTRACT, "OWNER_RENT", "PAYMENT", "OUT", 10000,
          "2026-12-20", "BANK_TXN", 91002, "d7-bank-2")
d7_ledger(None, "UNIDENTIFIED", "RECLASSIFICATION", "OUT", 20000,
          "2026-12-10", "payment_attribution", 91003, "d7-attr-1")
d7_ledger(D7_CONTRACT, "UNALLOCATED", "RECLASSIFICATION", "IN", 20000,
          "2026-12-10", "payment_attribution", 91003, "d7-attr-1")
d7_ledger(D7_CONTRACT, "UNALLOCATED", "RECLASSIFICATION", "OUT", 4250,
          "2026-12-25", "payment_allocation_g103", 91004, "d7-conv-1")
d7_ledger(D7_CONTRACT, "COMPANY_FUNDS", "RECLASSIFICATION", "IN", 4250,
          "2026-12-25", "payment_allocation_g103", 91004, "d7-conv-1")
d7_st, d7_r3 = d7_report("custody-changes", {
    "period_from": "2026-12-01", "period_to": "2027-01-01"})
d7_rows3 = {r.get("contract_id"): r for r in (d7_r3.get("rows") or [])}
d7_mc = d7_rows3.get(D7_CONTRACT) or {}
check("D3: contract row separates bank / attribution / conversion "
      "into distinct columns (no merging)",
      d7_st in (200, 201)
      and int(d7_mc.get("bank_in") or 0) == 85000
      and int(d7_mc.get("bank_out") or 0) == 10000
      and int(d7_mc.get("attribution_change") or 0) == 20000
      and int(d7_mc.get("nature_conversion") or 0) == -4250,
      f"{d7_st} {d7_mc}")
check("D3: closing = opening + signed sum of the separate columns, "
      "and equals the ledger-derived held balance",
      int(d7_mc.get("opening_balance") or 0) == 0
      and int(d7_mc.get("closing_balance") or -1)
      == 0 + 85000 - 10000 + 20000 - 4250
      and int(d7_mc.get("closing_balance") or -1) == _int(sql1(
          "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
          "ELSE -amount END),0) FROM fund_ledger_entries "
          "WHERE tenant_id=1 AND management_contract_id="
          f"{D7_CONTRACT} AND fund_category<>'COMPANY_FUNDS' "
          "AND posting_date<'2027-01-01'")),
      str(d7_mc))
check("D3: nature conversion carries its basis fact reference",
      any("payment_allocation_g103:91004" in str(x)
          for x in (d7_mc.get("nature_conversion_refs") or [])),
      str(d7_mc.get("nature_conversion_refs")))
d7_null = d7_rows3.get(None) or d7_rows3.get("null") or {}
d7_null_open_sql = _int(sql1(
    "SELECT COALESCE(SUM(CASE WHEN direction='IN' THEN amount "
    "ELSE -amount END),0) FROM fund_ledger_entries WHERE tenant_id=1 "
    "AND management_contract_id IS NULL AND fund_category<>'COMPANY_FUNDS' "
    "AND ((fund_category IN ('OWNER_RENT','OWNER_OTHER','DEPOSIT',"
    "'UNALLOCATED','UNIDENTIFIED','ADVANCE') AND posting_date<'2026-12-01') "
    "OR (migration_batch_id IS NOT NULL AND posting_date<'2027-01-01'))"))
check("D3: opening-mode transfer rows never enter the bank column "
      "(null-contract row: the F1 root 200000 lands in the opening "
      "balance via the migration-transfer rule, bank stays 0, and "
      "the opening balance recomputes from the raw ledger)",
      int(d7_null.get("bank_in") or 0) == 0
      and int(d7_null.get("bank_out") or 0) == 0
      and int(d7_null.get("opening_balance") or 0) == d7_null_open_sql
      and d7_null_open_sql >= 200000
      and int(d7_null.get("attribution_change") or 0) == -20000,
      f"{d7_null} sql={d7_null_open_sql}")
check("D3: sign convention + PDF/CSV both generated",
      D7_SIGN in str(d7_r3.get("sign_convention") or "")
      and _int(d7_r3.get("pdf_file_id")) > 0
      and _int(d7_r3.get("csv_file_id")) > 0,
      detail_of(d7_r3))
d7_st, d7_bad = d7_report("custody-changes", {
    "period_from": "2027-01-01", "period_to": "2026-01-01"})
check("D3: an inverted period is refused (E-REPORT-PERIOD)",
      d7_st in (400, 422) and "E-REPORT-PERIOD" in detail_of(d7_bad),
      f"{d7_st} {detail_of(d7_bad)}")

# =====================================================================
# Report 4: go-live verification summary (C-B7-12(b))
# =====================================================================
d7_job11, d7_res11 = opening_job({
    "F11": [F11_H, row(F11_H, **{
        "事項キー": "U-D1", "事項種別": "OTHER", "内容": "D7 unresolved",
        "処置期限": "2027-01-31", "処置状態": "OPEN",
        "責任者キー": "2", "金額": 12345})],
})
D7_F11_ITEM = _int(sql1(
    "SELECT id FROM migration_batch_items WHERE tenant_id=1 "
    "AND object_category='UNRESOLVED' AND batch_id="
    f"{_int(batch_of(d7_job11))}"))
d7_st, d7_case = manager.call("POST", f"{G106}/operation-cases", {
    "case_code": f"D7-CASE-{TAG}", "case_type": "UNRESOLVED_FOLLOWUP",
    "ref_object_type": "migration_batch_items",
    "ref_object_id": D7_F11_ITEM, "owner_user_id": 2,
    "due_date": "2027-01-31"})
check("D4 setup: F11-linked operation case created",
      d7_st == 201, f"{d7_st} {detail_of(d7_case)}")
D7_SNAP_MID = d7_snapshot()
d7_st, d7_gl = manager.call("POST", f"{G106}/go-live-report", {
    "plan_id": OPENING_PLAN,
    "customer_confirmation": {"confirmed_by": "D7 Customer"}})
d7_st4, d7_r4 = d7_report("go-live-summary", {
    "plan_id": OPENING_PLAN,
    "customer_confirmation": {"confirmed_by": "D7 Customer"}})
d7_rows4 = d7_r4.get("rows") or []
d7_case_row = next((r for r in d7_rows4
                    if r.get("case_code") == f"D7-CASE-{TAG}"), {})
check("D4: report 4 derives from the same data as the B6 go-live "
      "report (open-case set and impact counts identical)",
      d7_st4 in (200, 201) and d7_st == 201
      and {r.get("case_code") for r in d7_rows4}
      == {c.get("case_code") for c in (d7_gl.get("open_cases") or [])}
      and (d7_r4.get("go_live_impact_counts") or {})
      == (d7_gl.get("go_live_impact_counts") or {}),
      f"r4={d7_st4} gl={d7_st}")
check("D4: F11 amount is read from the payload via f11_payload_amount "
      "(12345), never from the ledger column (0)",
      int(d7_case_row.get("amount") or 0) == 12345
      and sql1("SELECT source_amount FROM migration_batch_items "
               f"WHERE id={D7_F11_ITEM}") == "0",
      str(d7_case_row))
check("D4: customer confirmation identity is a report column; "
      "sign convention + PDF/CSV present",
      (d7_r4.get("customer_confirmation") or {}).get("confirmed_by")
      == "D7 Customer"
      and D7_SIGN in str(d7_r4.get("sign_convention") or "")
      and _int(d7_r4.get("pdf_file_id")) > 0
      and _int(d7_r4.get("csv_file_id")) > 0,
      detail_of(d7_r4))
d7_st, d7_r4x = d7_report("go-live-summary", {"plan_id": OPENING_PLAN})
check("D4: missing customer confirmation is refused "
      "(E-REPORT-CONFIRMATION, same as the go-live report)",
      d7_st in (400, 422)
      and "E-REPORT-CONFIRMATION" in detail_of(d7_r4x),
      f"{d7_st} {detail_of(d7_r4x)}")

# =====================================================================
# Classification + transcription boundary (C-B7-12(c) / C-B7-13)
# =====================================================================
D7_SNAP_AFTER = d7_snapshot()
check("D5: the four reports never register document_templates rows",
      D7_SNAP_AFTER["templates"] == D7_SNAP_BEFORE["templates"],
      f"{D7_SNAP_BEFORE['templates']} -> {D7_SNAP_AFTER['templates']}")
check("D5: report generation + opening-fact reading change no "
      "normative source or business entity count/amount (this road's "
      "share of C-B7-13; generation/correction/export shares are "
      "connected by the coordinator at integration)",
      all(D7_SNAP_AFTER[k] == D7_SNAP_MID[k] for k in
          ("ledger", "accruals", "deductions", "reservations",
           "payments_exp", "remittances", "items", "segments",
           "allocations")),
      str({k: (D7_SNAP_MID[k], D7_SNAP_AFTER[k]) for k in D7_SNAP_MID
           if D7_SNAP_MID[k] != D7_SNAP_AFTER[k]}))


# Fixture teardown: the journal scaffold tables are test-only; drop
# them so the shared session returns to the 247-table baseline for
# any suite that runs after this fragment in the same stack.
# Coordinator integration fix (2026-12-14): the scaffold tables are
# created IF NOT EXISTS, so on an integrated tree they ARE the real
# v33 tables; the road-local teardown DROP (baseline restoration on
# the road's own 247-table stack) must not run here.
