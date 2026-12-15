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



# =========================================================================
# IM-15 real-scale rehearsal (V0.1 spec section 22, IM-15): deterministic
# fictional dataset -- 500 units / 2,500 master rows / 500 opening items --
# driven through the API import path: bulk import -> validation report ->
# dry run (trial import, no writes) -> POSTED -> reconciliation, with
# per-stage timings and count/amount reconciliation (zero difference is
# the pass condition; timings are recorded only). This body is appended
# to the shared B9 header (fixture builders / actors) to form the
# standalone suite test_g106_b9_im15.py.
# =========================================================================
import time as _time

IM15_STAGES = []


def im15_stage(name, started, **facts):
    elapsed = _time.time() - started
    IM15_STAGES.append((name, elapsed, facts))
    print(f"IM15-STAGE {name} seconds={elapsed:.2f} {facts}", flush=True)
    return elapsed


def im15_count(table, where="tenant_id=1"):
    return _int(sql1(f"SELECT COUNT(*) FROM {table} WHERE {where}"))


def im15_transition_timed(job_id, states):
    for state in states:
        transition(job_id, state)


def im15_run_master_job(label, sheets, expected_rows):
    """One MASTER job through validation -> dry run -> POSTED, timed."""
    t_all = _time.time()
    job_id = mk_job("MASTER", MASTER_PLAN)
    t0 = _time.time()
    st, _b = upload(manager, job_id, "import.xlsx", make_xlsx(sheets))
    im15_stage(f"{label}:upload", t0, http=st, rows=expected_rows)
    check(f"im15 {label}: upload accepted", st in (200, 201), f"http={st}")
    # validation phase: RECEIVED -> PARSING -> VALIDATING -> VALIDATION_DONE
    t0 = _time.time()
    im15_transition_timed(job_id, ("PARSING", "VALIDATING",
                                   "VALIDATION_DONE"))
    im15_stage(f"{label}:validation", t0)
    staged = im15_count("import_staging_rows", f"job_id={job_id}")
    valid = im15_count(
        "import_staging_rows",
        f"job_id={job_id} AND row_status IN ('VALID', 'WARNING')")
    held = im15_count(
        "import_staging_rows",
        f"job_id={job_id} AND row_status IN ('HELD', 'REJECTED')")
    errs = im15_count("import_errors",
                      f"job_id={job_id} AND severity='ERROR'")
    check(f"im15 {label}: validation report rows == source rows",
          staged == expected_rows, f"staged={staged} expected={expected_rows}")
    check(f"im15 {label}: validation report no HELD/REJECTED, zero "
          "ERROR-severity findings",
          valid == expected_rows and held == 0 and errs == 0,
          f"valid_or_warning={valid} held_or_rejected={held} errors={errs}")
    # dry run (trial import): entity counts must not move
    snap_before = {t: im15_count(t) for t in
                   ("buildings", "units", "parties", "management_contracts",
                    "leases")}
    t0 = _time.time()
    im15_transition_timed(job_id, ("DRY_RUNNING", "DRY_RUN_DONE"))
    im15_stage(f"{label}:dry_run", t0)
    snap_after = {t: im15_count(t) for t in
                  ("buildings", "units", "parties", "management_contracts",
                   "leases")}
    check(f"im15 {label}: dry run writes nothing (trial import)",
          snap_before == snap_after, f"{snap_before} -> {snap_after}")
    t0 = _time.time()
    im15_transition_timed(job_id, ("APPROVAL_PENDING", "APPROVED"))
    st, body = execute(job_id)
    im15_stage(f"{label}:posting", t0, http=st)
    check(f"im15 {label}: job POSTED", st == 200
          and job_status(job_id) == "POSTED",
          f"http={st} status={job_status(job_id)} {detail_of(body)}")
    im15_stage(f"{label}:total", t_all)
    return job_id


# ---------------------------------------------------------------- dataset
# Deterministic layout (no randomness):
#   buildings 50 (B-01..B-50), 10 units each = 500 units (U-001..U-500)
#   parties 500 = owners 50 (PA-O001..050) + tenants 400 (PA-T001..400)
#                 + guarantors 50 (PA-G001..050)
#   management contracts 50 (MC-01..MC-50, one per building)
#   contract_units 500, leases 400 (units 1..400 occupied, 401..500 vacant)
#   lease_parties 500 = lessee 400 + guarantor 100
#   master rows total = 50+500+500+50+500+400+500 = 2,500
def im15_rent(i):  # i = unit number 1..500
    return 60000 + (i % 50) * 1000


def im15_building(i):
    return f"B-{i:02d}"


def im15_unit(i):
    return f"U-{i:03d}"


def im15_owner(i):  # building number 1..50
    return f"PA-O{i:03d}"


def im15_tenant(i):  # lease number 1..400
    return f"PA-T{i:03d}"


def im15_guarantor(i):  # 1..50
    return f"PA-G{i:03d}"


t_dataset = _time.time()
m1_rows = [M1_H] + [
    row(M1_H, **{"物件キー": im15_building(i), "物件コード": im15_building(i),
                 "物件名": f"IM15 Building {i:02d}", "住所": f"Nagoya {i}-1",
                 "建物種別": "マンション"})
    for i in range(1, 51)]
m3_rows = [M3_H]
for i in range(1, 51):
    m3_rows.append(row(M3_H, **{
        "当事者キー": im15_owner(i), "当事者コード": im15_owner(i),
        "区分": "個人", "氏名／法人名": f"Owner {i:03d}", "フリガナ": f"オーナー{i:03d}"}))
for i in range(1, 401):
    m3_rows.append(row(M3_H, **{
        "当事者キー": im15_tenant(i), "当事者コード": im15_tenant(i),
        "区分": "個人", "氏名／法人名": f"Tenant {i:03d}", "フリガナ": f"テナント{i:03d}"}))
for i in range(1, 51):
    m3_rows.append(row(M3_H, **{
        "当事者キー": im15_guarantor(i), "当事者コード": im15_guarantor(i),
        "区分": "個人", "氏名／法人名": f"Guarantor {i:03d}", "フリガナ": f"ホショウニン{i:03d}"}))
m2_rows = [M2_H] + [
    row(M2_H, **{"部屋キー": im15_unit(i),
                 "物件キー": im15_building((i - 1) // 10 + 1),
                 "部屋番号": f"{101 + (i - 1) % 10}",
                 "所有者キー": im15_owner((i - 1) // 10 + 1),
                 "階": (i - 1) % 10 + 1, "専有面積": 25.5,
                 "間取り": "1K", "募集賃料": im15_rent(i)})
    for i in range(1, 501)]
m5_rows = [M5_H] + [
    m5_row(f"MC-{i:02d}", f"MC-{i:02d}", **{
        "所有者キー": im15_owner(i), "精算主体キー": im15_owner(i),
        "送金先当事者キー": im15_owner(i)})
    for i in range(1, 51)]
m5u_rows = [M5U_H] + [
    m5u_row(f"CU-{i:03d}", f"MC-{(i - 1) // 10 + 1:02d}", im15_unit(i))
    for i in range(1, 501)]
m6_rows = [M6_H] + [
    m6_row(f"L-{i:03d}", f"L-{i:03d}", **{
        "部屋キー": im15_unit(i), "借主キー": im15_tenant(i),
        "保証人キー": (im15_guarantor((i - 1) % 50 + 1) if i <= 100
                       else ""),
        "賃料": im15_rent(i), "敷金": im15_rent(i) * 2,
        "礼金": im15_rent(i)})
    for i in range(1, 401)]
m6p_rows = [M6P_H]
for i in range(1, 401):
    m6p_rows.append(m6p_row(f"LP-{i:03d}", f"L-{i:03d}", im15_tenant(i),
                            "LESSEE"))
for i in range(1, 101):
    m6p_rows.append(m6p_row(f"LPG-{i:03d}", f"L-{i:03d}",
                            im15_guarantor((i - 1) % 50 + 1), "GUARANTOR",
                            **{"主担当": 0}))
MASTER_COUNTS = {"M1": len(m1_rows) - 1, "M3": len(m3_rows) - 1,
                 "M2": len(m2_rows) - 1, "M5": len(m5_rows) - 1,
                 "M5U": len(m5u_rows) - 1, "M6": len(m6_rows) - 1,
                 "M6P": len(m6p_rows) - 1}
MASTER_TOTAL = sum(MASTER_COUNTS.values())
im15_stage("dataset:build", t_dataset, **MASTER_COUNTS, total=MASTER_TOTAL)
check("im15 dataset: master rows == 2500 (scale floor)",
      MASTER_TOTAL == 2500, f"total={MASTER_TOTAL} {MASTER_COUNTS}")
check("im15 dataset: units == 500 (scale floor)",
      MASTER_COUNTS["M2"] == 500, f"units={MASTER_COUNTS['M2']}")

# ---------------------------------------------------------------- master
register_template()
base_counts = {t: im15_count(t) for t in
               ("buildings", "units", "parties", "management_contracts",
                "leases")}
job_m1 = im15_run_master_job(
    "master1-buildings-parties", {"M1": m1_rows, "M3": m3_rows}, 550)
job_m2 = im15_run_master_job("master2-units", {"M2": m2_rows}, 500)
# fee plan + remittance destinations for the contract job (B5 fragment-D
# precedent: the plan row and one destination per payee party).
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'IM15 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
for i in range(1, 51):
    pid = party_id(im15_owner(i))
    if pid:
        sql1(f"""INSERT INTO remittance_destinations
          (tenant_id, payee_party_id, destination_version, bank_code,
           branch_code, bank_account_type, bank_account_number,
           bank_account_holder, status, effective_from, created_actor_type)
          VALUES (1, {pid}, 1, '0001', '001', 'ORDINARY',
           '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
job_m3 = im15_run_master_job(
    "master3-contracts-leases",
    {"M5": m5_rows, "M5U": m5u_rows, "M6": m6_rows, "M6P": m6p_rows}, 1450)

landed = {t: im15_count(t) - base_counts[t] for t in base_counts}
check("im15 master: landed buildings == 50", landed["buildings"] == 50,
      f"{landed}")
check("im15 master: landed units == 500", landed["units"] == 500, f"{landed}")
check("im15 master: landed parties == 500", landed["parties"] == 500,
      f"{landed}")
check("im15 master: landed management contracts == 50",
      landed["management_contracts"] == 50, f"{landed}")
check("im15 master: landed leases == 400", landed["leases"] == 400,
      f"{landed}")
cu_landed = im15_count(
    "management_contract_units",
    "management_contract_id IN (SELECT id FROM management_contracts "
    f"WHERE tenant_id=1 AND contract_code LIKE 'MC-%')")
check("im15 master: contract_units coverage rows present (>=500 incl. "
      "shared fixtures)", cu_landed >= 500, f"contract_units={cu_landed}")

# ---------------------------------------------------------------- opening
# 500 opening items = F1 x2 accounts + F3 x498 receivables.
# F3: leases 1..400 for 2026-10 (amount = rent) + leases 1..98 for
# 2026-09 (amount = rent). Expected total computed deterministically.
t_open = _time.time()


def im15_mk_account(code, number, acct_type):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": acct_type, "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "IM15"})
    return body.get("id", -1) if isinstance(body, dict) else -1


ACCT_A = f"IM15A-{TAG[:4]}"
ACCT_B = f"IM15B-{TAG[:4]}"
acct_a_id = im15_mk_account(ACCT_A, "7200001", "OWNER_FUNDS")
acct_b_id = im15_mk_account(ACCT_B, "7200002", "COMPANY_FUNDS")
check("im15 opening: fund accounts created via API",
      acct_a_id > 0 and acct_b_id > 0, f"A={acct_a_id} B={acct_b_id}")

f3_rows = [F3_H]
expected_f3_total = 0
for i in range(1, 401):
    amt = im15_rent(i)
    expected_f3_total += amt
    f3_rows.append(row(F3_H, **{
        "請求キー": f"CHG-{i:03d}-10", "賃貸契約キー": f"L-{i:03d}",
        "所属月": "2026-10-01", "費目コード": "RENT", "未収額": amt,
        "支払期限": "2026-12-10", "賃料スナップショット額": amt}))
for i in range(1, 99):
    amt = im15_rent(i)
    expected_f3_total += amt
    f3_rows.append(row(F3_H, **{
        "請求キー": f"CHG-{i:03d}-09", "賃貸契約キー": f"L-{i:03d}",
        "所属月": "2026-09-01", "費目コード": "RENT", "未収額": amt,
        "支払期限": "2026-12-10", "賃料スナップショット額": amt}))
OPENING_ITEMS = 2 + (len(f3_rows) - 1)
check("im15 dataset: opening items == 500 (scale floor)",
      OPENING_ITEMS == 500, f"items={OPENING_ITEMS}")

job_o = mk_job("OPENING", OPENING_PLAN)
t0 = _time.time()
st, _b = upload(manager, job_o, "import.xlsx",
                make_xlsx({"F1": [F1_H, f1(ACCT_A, 12480000),
                                f1(ACCT_B, 860000)],
                           "F3": f3_rows}))
im15_stage("opening:upload", t0, http=st, items=OPENING_ITEMS)
check("im15 opening: upload accepted", st in (200, 201), f"http={st}")
declare(job_o, [(f"MC-{i:02d}", "ITEMS_DECLARED") for i in range(1, 51)])
t0 = _time.time()
im15_transition_timed(job_o, ("PARSING", "VALIDATING", "VALIDATION_DONE"))
im15_stage("opening:validation", t0)
o_staged = im15_count("import_staging_rows", f"job_id={job_o}")
o_valid = im15_count("import_staging_rows",
                     f"job_id={job_o} AND row_status IN ('VALID', 'WARNING')")
o_held = im15_count("import_staging_rows",
                    f"job_id={job_o} AND row_status IN ('HELD', 'REJECTED')")
o_errs = im15_count("import_errors",
                    f"job_id={job_o} AND severity='ERROR'")
check("im15 opening: validation report rows == 500",
      o_staged == OPENING_ITEMS, f"staged={o_staged}")
check("im15 opening: validation report no HELD/REJECTED, zero "
      "ERROR-severity findings",
      o_valid == OPENING_ITEMS and o_held == 0 and o_errs == 0,
      f"valid_or_warning={o_valid} held_or_rejected={o_held} "
      f"errors={o_errs}")
charges_before = im15_count("rent_charges")
t0 = _time.time()
im15_transition_timed(job_o, ("DRY_RUNNING", "DRY_RUN_DONE"))
im15_stage("opening:dry_run", t0)
check("im15 opening: dry run writes nothing (trial import)",
      im15_count("rent_charges") == charges_before,
      f"charges {charges_before} -> {im15_count('rent_charges')}")
t0 = _time.time()
im15_transition_timed(job_o, ("APPROVAL_PENDING", "APPROVED"))
st, body = execute(job_o)
im15_stage("opening:posting", t0, http=st)
check("im15 opening: job POSTED", st == 200
      and job_status(job_o) == "POSTED",
      f"http={st} status={job_status(job_o)} {detail_of(body)}")
im15_stage("opening:total", t_open)

# amount reconciliation against the posted facts (SQL direct read)
f3_landed_sum = _int(sql1(
    "SELECT COALESCE(SUM(amount),0) FROM rent_charges WHERE tenant_id=1 "
    "AND source_reference LIKE 'CHG-%'"))
f3_landed_cnt = im15_count("rent_charges",
                           "source_reference LIKE 'CHG-%'")
check("im15 opening: F3 landed count == 498, zero difference",
      f3_landed_cnt == 498, f"count={f3_landed_cnt}")
check("im15 opening: F3 landed amount == expected, zero difference",
      f3_landed_sum == expected_f3_total,
      f"landed={f3_landed_sum} expected={expected_f3_total} "
      f"diff={f3_landed_sum - expected_f3_total}")
batch_o = batch_of(job_o)
items_posted = im15_count("migration_batch_items",
                          f"batch_id={batch_o}")
check("im15 opening: batch items present for the 500 opening rows",
      items_posted >= OPENING_ITEMS, f"items={items_posted}")

# ---------------------------------------------------------------- reconcile
t_rec = _time.time()
st, body = manager.call("POST", f"{G106}/jobs/{job_o}/reconcile", {})
rec = body.get("reconciliation") or {}
rep = body.get("report") or {}
im15_stage("reconcile:run", t_rec, http=st, zero_diff=rec.get("zero_diff"))
check("im15 reconcile: zero differences on the posted opening job",
      st == 200 and rec.get("zero_diff") is True, f"http={st} {body}")
t0 = _time.time()
st, body = exec_c.call("POST", f"{G106}/jobs/{job_o}/reconcile/confirm",
                       {"report_id": rep.get("id", -1)})
im15_stage("reconcile:confirm", t0, http=st)
check("im15 reconcile: confirmed by executive (poster != confirmer), "
      "job RECONCILED", st == 200 and job_status(job_o) == "RECONCILED",
      f"http={st} status={job_status(job_o)} {detail_of(body)}")

# ---------------------------------------------------------------- report
print("IM15-REPORT-BEGIN", flush=True)
for name, elapsed, facts in IM15_STAGES:
    print(f"IM15-REPORT stage={name} seconds={elapsed:.2f} {facts}",
          flush=True)
print(f"IM15-REPORT master_rows={MASTER_TOTAL} units=500 "
      f"opening_items={OPENING_ITEMS} "
      f"f3_expected_total={expected_f3_total} "
      f"f3_landed_total={f3_landed_sum} "
      f"f3_diff={f3_landed_sum - expected_f3_total}", flush=True)
print("IM15-REPORT-END", flush=True)
