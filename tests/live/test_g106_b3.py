"""G1-06 B3 live suite: contract import and the migration entry
(spec section 6, incl. 6.3 PATCH-G106-01-R1 and the O-B2-1 carry-over).

Coverage, per the B3 build brief section 6 check list:
- M5: full-column posting, contract_code uniqueness, owner/principal
  rewrite ban (existing row unchanged), remittance destination
  (confirmed posts / unregistered HELD / unconfirmed HELD / payee
  mismatch REJECTED), fee-plan resolution failure, snapshot element
  completeness + missing element failure, cutoff / remittance day
  domains, terms V1 atomic generation (source MIGRATION,
  effective_from = baseline date, snapshot annotations),
  contract_units posting;
- O-B2-1: E-SHARE-GATE at validation time (interval listed, shares
  themselves register), in-transaction revalidation after shares
  change, coverage uniqueness in-transaction, party standing
  in-transaction;
- M6: full-column posting, rent-0 qualification (qualified posts /
  unqualified REJECTED / notes bypass REJECTED), deposit agreed
  amount posting without a balance match, state consistency rules,
  lease_parties full registration (history rows included), mirror
  derivation (match posts / mismatch HELD with the source value kept
  as evidence), primary-lessee missing / multiple -> E-LEASE-PARTY;
- section 6.3: state whitelist (DRAFT / off-whitelist REJECTED),
  evidence / baseline missing -> HELD, unknown state -> HELD,
  atomicity (a failing child posts neither contract nor root),
  entry isolation (the normal business path cannot create an
  established state), ENDED lease move-out non-inference (M-031);
- M-032: PENDING obligation -> note + domain record in one
  transaction holding the note id, UNKNOWN carried as incomplete,
  DONE -> evidence only with no domain event, note closure only
  after the domain record completes;
- aggregates: a HELD child holds the parent, a SHARE-incomplete
  unit's M5 contract is HELD, an unrelated aggregate still posts;
- round-trip / idempotency: the same M5 / M6 files re-imported make
  no second root and no second entity.
"""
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

TAG = uuid.uuid4().hex[:8]
SYSTEM = f"B3-{TAG}"
TEMPLATE_CODE = f"STD-{TAG}"
BASELINE = "2026-04-01"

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
               "M6P": "LEASE_PARTY"}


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
def mk_plan():
    code = f"PLN-{TAG}-{uuid.uuid4().hex[:6]}"
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "B3 Fixture KK",
        "cutoff_date": "2026-03-31", "first_open_month": "2026-04-01",
        "required_scopes": {
            "BUILDING": {"status": "REQUIRED",
                         "identity_keys": ["BLD-1"]},
            "OPENING_ACCOUNTS": {"status": "NOT_APPLICABLE",
                                 "reason": "no opening balances"}}})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


PLAN_ID = mk_plan()


def mk_namespace(name):
    status, body = exec_c.call("POST", f"{G106}/source-namespaces", {
        "source_system": SYSTEM, "name": name,
        "description": "b3 fixture namespace"})
    return body.get("id", -1) if isinstance(body, dict) else -1


NS = f"NS-{TAG}"
mk_namespace(NS)


def mk_job(code=None, **extra):
    code = code or f"B3-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": PLAN_ID, "track": "MASTER",
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "b3 fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
    }
    payload.update(extra)
    status, body = manager.call("POST", f"{G106}/jobs", payload)
    return body.get("id", -1) if isinstance(body, dict) else -1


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


def register_template(code=TEMPLATE_CODE, version="1"):
    return manager.call("POST", f"{G106}/templates", {
        "template_code": code, "template_version": version,
        "sheet_kinds": SHEET_KINDS, "dictionary": DICTIONARY,
        "description": "b3 fixture template"})


def upload(client, job_id, filename, content, manifest=None):
    boundary = "----b3" + uuid.uuid4().hex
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


def run_job(sheets):
    job_id = mk_job()
    status, body = upload(manager, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id, status, body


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


def lease_id(code):
    return sql1("SELECT id FROM leases WHERE tenant_id=1 "
                f"AND lease_code='{esc(code)}'")


# -- sheet row builders ----------------------------------------------------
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


def row(headers, **values):
    # Empty cells are written as empty strings, never None: a None cell
    # is dropped from the xlsx XML and the read-only parser then meets
    # an EmptyCell (the B2 suites use the same convention).
    return [values.get(header) if values.get(header) is not None else ""
            for header in headers]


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
            "当事者キー": party_key, "役割": role, "主担当": 0,
            "効力開始日": "2026-04-01"}
    base.update(over)
    return row(M6P_H, **base)


# ==========================================================================
register_template()

# -- base master data -------------------------------------------------------
base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "B3 Building",
        "住所": "Nagoya 1-1", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-TEN2",
                  "PA-GUA", "PA-OWN2", "PA-OWN3")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-1", "部屋番号": u,
                     "所有者キー": o, "募集賃料": 80000})
        for u, o in (("U-101", "PA-OWN"), ("U-102", "PA-OWN2"),
                     ("U-103", "PA-OWN"), ("U-104", "PA-OWN"))],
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
  VALUES (1, 'FP-{TAG}', 'B3 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
PLAN_ID_SQL = sql1(f"SELECT id FROM fee_plans WHERE tenant_id=1 "
                   f"AND plan_code='FP-{TAG}' AND plan_version=1")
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

# -- S1: M5 happy path -------------------------------------------------------
job1, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1", "MC-1")],
    "M5U": [M5U_H, m5u_row("CU-1", "MC-1", "U-101")],
})
check("M5: contract row VALID candidate",
      row_of(job1, "M5", "MC-1") == "VALID:1", row_of(job1, "M5", "MC-1"))
check("M5: coverage row VALID candidate",
      row_of(job1, "M5U", "CU-1") == "VALID:1",
      row_of(job1, "M5U", "CU-1"))
walk_to_approved(job1)
st, body = execute(job1)
check("M5: posting succeeds", st == 200 and job_status(job1) == "POSTED",
      f"{st} {detail_of(body)}")
MC1 = contract_id("MC-1")
check("M5: contract posted with destination reference",
      sql1(f"SELECT remittance_destination_id FROM management_contracts "
           f"WHERE id={MC1}") == DEST1_ID)
check("M5: contract fields posted (status/custodian/days)",
      sql1(f"SELECT CONCAT(status, ':', deposit_custodian, ':', "
           f"settlement_cutoff_day, ':', remittance_day) "
           f"FROM management_contracts WHERE id={MC1}")
      == "ACTIVE:COMPANY:25:15")
check("M5: fee snapshot carries every required element",
      sql1(f"SELECT fee_plan_snapshot FROM management_contracts "
           f"WHERE id={MC1}").find('"tax_treatment"') >= 0
      and sql1(f"SELECT fee_plan_snapshot FROM management_contracts "
               f"WHERE id={MC1}").find('"proration_rule"') >= 0
      and sql1(f"SELECT fee_plan_snapshot FROM management_contracts "
               f"WHERE id={MC1}").find('"charge_scope"') >= 0)
check("M5: contract_units posted",
      sql1(f"SELECT COUNT(*) FROM management_contract_units "
           f"WHERE tenant_id=1 AND management_contract_id={MC1}")
      == "1")
check("M5: terms V1 generated atomically (MIGRATION, baseline)",
      sql1(f"SELECT CONCAT(terms_version, ':', source, ':', "
           f"created_actor_type, ':', effective_from) "
           f"FROM contract_terms_versions WHERE tenant_id=1 "
           f"AND contract_id={MC1}") == "1:MIGRATION:MIGRATION:2026-04-01")
check("M5: terms snapshot carries migration annotations",
      sql1(f"SELECT terms_snapshot FROM contract_terms_versions "
           f"WHERE tenant_id=1 AND contract_id={MC1}").find(
               "historical_recalculation_start") >= 0)
check("M5: root registered for the contract",
      sql1(f"SELECT COUNT(*) FROM master_source_registry "
           f"WHERE tenant_id=1 AND source_identity_key="
           f"'{SYSTEM}:{NS}:MGMT_CONTRACT:MC-1'") == "1")

# -- S2: owner/principal rewrite ban -----------------------------------------
job2, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1B", "MC-1", **{"所有者キー": "PA-OWN2"})],
})
check("M5: existing contract_code with a different owner is REJECTED",
      row_of(job2, "M5", "MC-1B") == "REJECTED:0",
      row_of(job2, "M5", "MC-1B"))
job2b, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1", "MC-1", **{"所有者キー": "PA-OWN2"})],
})
walk_to_approved(job2b)
st, body = execute(job2b)
check("M5: same root with a changed owner fails posting (E-DUP-ROOT)",
      st == 409 and "E-DUP-ROOT" in detail_of(body),
      f"{st} {detail_of(body)}")
check("M5: existing contract row is unchanged after the rewrite attempt",
      sql1(f"SELECT owner_party_id FROM management_contracts "
           f"WHERE id={MC1}") == party_id("PA-OWN"))

# -- S3: destination outcomes --------------------------------------------------
job3, _s, _b = run_job({
    "M5": [M5_H,
           m5_row("MC-D99", "MC-D99", **{"送金目的地バージョン": 99}),
           m5_row("MC-D2", "MC-D2", **{"送金目的地バージョン": 2}),
           m5_row("MC-D7", "MC-D7", **{"送金目的地バージョン": 7})],
})
check("M5 dest: unregistered destination -> HELD",
      row_of(job3, "M5", "MC-D99") == "HELD:0",
      row_of(job3, "M5", "MC-D99"))
check("M5 dest: unconfirmed destination -> HELD",
      row_of(job3, "M5", "MC-D2") == "HELD:0",
      row_of(job3, "M5", "MC-D2"))
check("M5 dest: payee mismatch -> REJECTED",
      row_of(job3, "M5", "MC-D7") == "REJECTED:0",
      row_of(job3, "M5", "MC-D7"))

# -- S4: fee plan / snapshot / day domains -------------------------------------
job4, _s, _b = run_job({
    "M5": [M5_H,
           m5_row("MC-F1", "MC-F1", **{"料率プランコード": "NOPE"}),
           m5_row("MC-F2", "MC-F2", **{"消費税扱い区分": None}),
           m5_row("MC-F3", "MC-F3", **{"締め日": 29}),
           m5_row("MC-F4", "MC-F4", **{"敷金保管者": "MANAGER"})],
})
check("M5 fee: unresolvable fee plan -> HELD (no new plan is created)",
      row_of(job4, "M5", "MC-F1") == "HELD:0",
      row_of(job4, "M5", "MC-F1"))
check("M5 fee: missing snapshot element -> REJECTED",
      row_of(job4, "M5", "MC-F2") == "REJECTED:0",
      row_of(job4, "M5", "MC-F2"))
check("M5 days: cutoff day 29 -> REJECTED",
      row_of(job4, "M5", "MC-F3") == "REJECTED:0",
      row_of(job4, "M5", "MC-F3"))
check("M5 custodian: MANAGER is outside the section 6.1 x F4 "
      "intersection -> REJECTED",
      row_of(job4, "M5", "MC-F4") == "REJECTED:0",
      row_of(job4, "M5", "MC-F4"))

# -- S5: share gate (O-B2-1) ----------------------------------------------------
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
check("gate setup: complete share group for U-102 posts",
      st == 200, f"{st} {detail_of(body)}")

job5, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-GATE", "MC-GATE")],
    "M5U": [M5U_H, m5u_row("CU-G", "MC-GATE", "U-102")],
})
check("O-B2-1(a): contract over a shared interval is REJECTED "
      "at validation with E-SHARE-GATE",
      row_of(job5, "M5", "MC-GATE") == "REJECTED:0"
      and "E-SHARE-GATE" in (errors_of(job5, "MC-GATE") or ""),
      f"{row_of(job5, 'M5', 'MC-GATE')} / {errors_of(job5, 'MC-GATE')}")
check("O-B2-1(a): gate error lists the shared interval",
      sql1(f"SELECT COUNT(*) FROM import_errors WHERE job_id={job5} "
           f"AND error_code='E-SHARE-GATE' AND message LIKE '%共有区間%'")
      == "1")
check("O-B2-1(a): the shares themselves stay registered",
      sql1("SELECT COUNT(*) FROM ownership_shares WHERE tenant_id=1 "
           "AND unit_id=(SELECT id FROM units WHERE tenant_id=1 "
           "AND unit_number='U-102' AND building_id=(SELECT id FROM "
           "buildings WHERE tenant_id=1 AND building_code='B-1'))")
      == "2")

# In-transaction revalidation: validate first, change shares, execute.
job5b, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-LATE", "MC-LATE")],
    "M5U": [M5U_H, m5u_row("CU-L", "MC-LATE", "U-101")],
})
check("O-B2-1(b) setup: contract over U-101 validates before shares exist",
      row_of(job5b, "M5", "MC-LATE") == "VALID:1",
      row_of(job5b, "M5", "MC-LATE"))
walk_to_approved(job5b)
shares_job2, _s, _b = run_job({
    "M4": [M4_H,
           row(M4_H, **{"持分キー": "SH-3", "部屋キー": "U-101",
                        "所有者キー": "PA-OWN", "持分分子": 1,
                        "持分分母": 2, "効力開始日": "2026-01-01",
                        "取得事由": "期初"}),
           row(M4_H, **{"持分キー": "SH-4", "部屋キー": "U-101",
                        "所有者キー": "PA-OWN2", "持分分子": 1,
                        "持分分母": 2, "効力開始日": "2026-01-01",
                        "取得事由": "期初"})],
})
walk_to_approved(shares_job2)
st, body = execute(shares_job2)
check("O-B2-1(b) setup: shares for U-101 post after validation",
      st == 200, f"{st} {detail_of(body)}")
st, body = execute(job5b)
check("O-B2-1(b): posting transaction re-runs the gate and refuses",
      st == 409 and "E-SHARE-GATE" in detail_of(body)
      and job_status(job5b) == "POST_FAILED",
      f"{st} {detail_of(body)} {job_status(job5b)}")
check("O-B2-1(b): the refused contract was not posted",
      contract_id("MC-LATE") == "")

# Coverage uniqueness inside the posting transaction.
job5c, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-A", "MC-A")],
    "M5U": [M5U_H, m5u_row("CU-A", "MC-A", "U-103")],
})
walk_to_approved(job5c)
st, body = execute(job5c)
check("M-026 setup: first contract over U-103 posts",
      st == 200, f"{st} {detail_of(body)}")
job5d, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-B", "MC-B")],
    "M5U": [M5U_H, m5u_row("CU-B", "MC-B", "U-103")],
})
walk_to_approved(job5d)
st, body = execute(job5d)
check("M-026: second ACTIVE contract covering the same unit/day is "
      "refused inside the posting transaction",
      st == 409 and job_status(job5d) == "POST_FAILED"
      and contract_id("MC-B") == "",
      f"{st} {detail_of(body)} {job_status(job5d)}")

# Party standing inside the posting transaction.
job5e, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-C", "MC-C", **{
        "所有者キー": "PA-OWN3", "開始日": "2027-04-01",
        "終了日": "2028-03-31"})],
    "M5U": [M5U_H, m5u_row("CU-C", "MC-C", "U-103", **{
        "効力開始日": "2027-04-01", "効力終了日": "2028-03-31"})],
})
check("M-026 setup: contract with owner PA-OWN3 validates",
      row_of(job5e, "M5", "MC-C") == "VALID:1",
      row_of(job5e, "M5", "MC-C"))
walk_to_approved(job5e)
sql1(f"UPDATE parties SET status='INACTIVE' WHERE tenant_id=1 "
     f"AND party_code='PA-OWN3'")
st, body = execute(job5e)
check("M-026: owner no longer ACTIVE -> posting transaction refuses",
      st == 409 and job_status(job5e) == "POST_FAILED"
      and contract_id("MC-C") == "",
      f"{st} {detail_of(body)} {job_status(job5e)}")
sql1(f"UPDATE parties SET status='ACTIVE' WHERE tenant_id=1 "
     f"AND party_code='PA-OWN3'")

# -- S6: M6 happy path + lease_parties ------------------------------------------
job6, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-1", "L-1")],
    "M6P": [M6P_H,
            m6p_row("LP-1", "L-1", "PA-TEN", "LESSEE", **{"主担当": 1}),
            m6p_row("LP-2", "L-1", "PA-GUA", "GUARANTOR"),
            m6p_row("LP-3", "L-1", "PA-TEN2", "CO_OCCUPANT",
                    **{"効力終了日": "2026-09-30"}),
            m6p_row("LP-4", "L-1", "PA-OWN2", "GUARANTOR",
                    **{"効力開始日": "2025-04-01",
                       "効力終了日": "2026-03-31"})],
})
check("M6: lease row VALID candidate",
      row_of(job6, "M6", "L-1") == "VALID:1", row_of(job6, "M6", "L-1"))
walk_to_approved(job6)
st, body = execute(job6)
check("M6: posting succeeds", st == 200 and job_status(job6) == "POSTED",
      f"{st} {detail_of(body)}")
L1 = lease_id("L-1")
check("M6: lease fields posted (rent/deposit/status)",
      sql1(f"SELECT CONCAT(rent_amount, ':', deposit_amount, ':', "
           f"status) FROM leases WHERE id={L1}") == "80000:160000:OCCUPIED")
check("M6: lease_parties all rows registered incl. history rows",
      sql1(f"SELECT COUNT(*) FROM lease_parties WHERE tenant_id=1 "
           f"AND lease_id={L1}") == "4")
check("M6: mirrors derived from the current lease_parties rows",
      sql1(f"SELECT CONCAT(tenant_party_id, ':', guarantor_party_id) "
           f"FROM leases WHERE id={L1}")
      == f"{party_id('PA-TEN')}:{party_id('PA-GUA')}")
check("M6/3.5: LEASE_PARTY roots are registered with derived keys",
      sql1(f"SELECT COUNT(*) FROM master_source_registry "
           f"WHERE tenant_id=1 AND source_identity_key LIKE "
           f"'{SYSTEM}:{NS}:LEASE:L-1#%'") == "4")
check("M6/3.5: derived child key shape (role + party key + valid_from)",
      sql1(f"SELECT COUNT(*) FROM master_source_registry "
           f"WHERE tenant_id=1 AND source_identity_key="
           f"'{SYSTEM}:{NS}:LEASE:L-1#LESSEE:PA-TEN:2026-04-01'") == "1")
check("M6/3.5: contract_units carry no root of their own",
      sql1(f"SELECT COUNT(*) FROM master_source_registry "
           f"WHERE tenant_id=1 AND source_identity_key LIKE "
           f"'%:CONTRACT_UNIT:%'") == "0")

# -- S7: mirror mismatch / primary uniqueness ------------------------------------
job7, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-2", "L-2")],
    "M6P": [M6P_H,
            m6p_row("LP-5", "L-2", "PA-TEN2", "LESSEE", **{"主担当": 1})],
})
check("M-034: source mirror disagreeing with the derivation -> HELD",
      row_of(job7, "M6", "L-2") == "HELD:0", row_of(job7, "M6", "L-2"))
check("M-034: the source mirror value stays as evidence in staging",
      sql1(f"SELECT normalized_payload FROM import_staging_rows "
           f"WHERE job_id={job7} AND sheet_kind='M6'").find(
               '"tenant_key": "PA-TEN"') >= 0)
walk_to_approved(job7)
st, body = execute(job7)
check("M-034: the HELD lease does not post",
      lease_id("L-2") == "")

job7b, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-3", "L-3", **{"部屋キー": "U-103"})],
    "M6P": [M6P_H, m6p_row("LP-6", "L-3", "PA-GUA", "GUARANTOR")],
})
check("M-034: missing current primary lessee -> E-LEASE-PARTY REJECTED",
      row_of(job7b, "M6", "L-3") == "REJECTED:0"
      and "E-LEASE-PARTY" in (errors_of(job7b, "L-3") or ""),
      f"{row_of(job7b, 'M6', 'L-3')} / {errors_of(job7b, 'L-3')}")
job7c, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-4", "L-4", **{"部屋キー": "U-103"})],
    "M6P": [M6P_H,
            m6p_row("LP-7", "L-4", "PA-TEN", "LESSEE", **{"主担当": 1}),
            m6p_row("LP-8", "L-4", "PA-TEN2", "LESSEE", **{"主担当": 1})],
})
check("M-034: multiple current primary lessees -> E-LEASE-PARTY REJECTED",
      row_of(job7c, "M6", "L-4") == "REJECTED:0"
      and "E-LEASE-PARTY" in (errors_of(job7c, "L-4") or ""),
      f"{row_of(job7c, 'M6', 'L-4')} / {errors_of(job7c, 'L-4')}")

# -- S8: rent 0 qualification / deposit agreed amount ------------------------------
job8, _s, _b = run_job({
    "M6": [M6_H,
           m6_row("L-5", "L-5", **{"賃料": 0, "部屋キー": "U-103"}),
           m6_row("L-7", "L-7", **{"賃料": 0, "部屋キー": "U-103",
                                    "備考": "使用貸借のため賃料なし"})],
    "M6P": [M6P_H,
            m6p_row("LP-9", "L-5", "PA-TEN", "LESSEE", **{"主担当": 1}),
            m6p_row("LP-10", "L-7", "PA-TEN", "LESSEE", **{"主担当": 1})],
})
check("M-035: rent 0 without qualification -> REJECTED",
      row_of(job8, "M6", "L-5") == "REJECTED:0",
      row_of(job8, "M6", "L-5"))
check("M-035: rent 0 justified only in the notes -> REJECTED (no bypass)",
      row_of(job8, "M6", "L-7") == "REJECTED:0",
      row_of(job8, "M6", "L-7"))
job8b, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-6", "L-6", **{
        "賃料": 0, "事由コード": "USAGE_LOAN", "部屋キー": "U-103",
        "敷金": 999999})],
    "M6P": [M6P_H,
            m6p_row("LP-11", "L-6", "PA-TEN", "LESSEE", **{"主担当": 1}),
            m6p_row("LP-12", "L-6", "PA-GUA", "GUARANTOR")],
})
check("M-035: rent 0 with a registered reason code -> VALID",
      row_of(job8b, "M6", "L-6") == "VALID:1",
      row_of(job8b, "M6", "L-6"))
walk_to_approved(job8b)
st, body = execute(job8b)
check("M-036: agreed deposit amount posts without any balance match",
      st == 200 and sql1(
          f"SELECT deposit_amount FROM leases WHERE id="
          f"{lease_id('L-6')}") == "999999",
      f"{st} {detail_of(body)}")

# -- S9: state consistency + section 6.3 entry rules --------------------------------
job9, _s, _b = run_job({
    "M6": [M6_H,
           m6_row("L-S1", "L-S1", **{"契約種別": "FIXED_TERM",
                                      "予定終了日": None}),
           m6_row("L-S2", "L-S2", **{"入居日": None}),
           m6_row("L-S3", "L-S3", **{"状態": "TERMINATION_PENDING"}),
           m6_row("L-S4", "L-S4", **{"状態": "DRAFT"}),
           m6_row("L-S5", "L-S5", **{"状態": None}),
           m6_row("L-S6", "L-S6", **{"状態": "BOGUS"})],
    "M6P": [M6P_H] + [
        m6p_row(f"LP-S{i}", f"L-S{i}", "PA-TEN", "LESSEE",
                **{"主担当": 1}) for i in range(1, 7)],
})
check("6.2: FIXED_TERM without scheduled end -> REJECTED",
      row_of(job9, "M6", "L-S1") == "REJECTED:0",
      row_of(job9, "M6", "L-S1"))
check("6.2: OCCUPIED without move-in date -> REJECTED",
      row_of(job9, "M6", "L-S2") == "REJECTED:0",
      row_of(job9, "M6", "L-S2"))
check("6.2: TERMINATION_PENDING without notice date -> REJECTED",
      row_of(job9, "M6", "L-S3") == "REJECTED:0",
      row_of(job9, "M6", "L-S3"))
check("6.3: DRAFT is not accepted by the migration entry",
      row_of(job9, "M6", "L-S4") == "REJECTED:0",
      row_of(job9, "M6", "L-S4"))
check("6.3: state unknown (no state stated) -> HELD, never inferred",
      row_of(job9, "M6", "L-S5") == "HELD:0",
      row_of(job9, "M6", "L-S5"))
check("6.3: off-whitelist state -> REJECTED",
      row_of(job9, "M6", "L-S6") == "REJECTED:0",
      row_of(job9, "M6", "L-S6"))

job9b, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-E1", "L-E1", **{
        "状態": "ENDED", "解約予告日": "2026-02-01",
        "終了理由": "期間満了", "部屋キー": "U-103"})],
    "M6P": [M6P_H,
            m6p_row("LP-E1", "L-E1", "PA-TEN", "LESSEE",
                    **{"主担当": 1}),
            m6p_row("LP-E2", "L-E1", "PA-GUA", "GUARANTOR")],
})
walk_to_approved(job9b)
st, body = execute(job9b)
check("M-031: ENDED lease posts with the stated facts only",
      st == 200 and lease_id("L-E1") != "",
      f"{st} {detail_of(body)}")
check("M-031: no move-out fact is inferred from the ENDED state",
      sql1(f"SELECT IF(actual_move_out_date IS NULL, 'NULL', 'SET') "
           f"FROM leases WHERE id={lease_id('L-E1')}") == "NULL")

job9c, _s, _b = run_job({
    "M5": [M5_H,
           m5_row("MC-S1", "MC-S1", **{"状態": "DRAFT"}),
           m5_row("MC-S2", "MC-S2", **{"状態": "ENDED",
                                        "終了理由": None}),
           m5_row("MC-S3", "MC-S3", **{"迁移基準日": None}),
           m5_row("MC-S4", "MC-S4", **{"証拠参照": None})],
})
check("6.3: MGMT DRAFT -> REJECTED",
      row_of(job9c, "M5", "MC-S1") == "REJECTED:0",
      row_of(job9c, "M5", "MC-S1"))
check("6.1: ENDED without termination reason -> REJECTED",
      row_of(job9c, "M5", "MC-S2") == "REJECTED:0",
      row_of(job9c, "M5", "MC-S2"))
check("6.3: missing migration baseline date -> HELD",
      row_of(job9c, "M5", "MC-S3") == "HELD:0",
      row_of(job9c, "M5", "MC-S3"))
check("6.3: missing source evidence reference -> HELD",
      row_of(job9c, "M5", "MC-S4") == "HELD:0",
      row_of(job9c, "M5", "MC-S4"))

# Entry isolation: the normal business path forces DRAFT on create.
st, body = manager.call("POST", "/api/rental/management-contracts", {
    "contract_code": f"MC-NORM-{TAG}", "owner_party_id": _int(party_id("PA-OWN")),
    "principal_party_id": _int(party_id("PA-PRI")),
    "payee_party_id": _int(party_id("PA-PAY")),
    "acquisition_channel": "MANAGEMENT_TRANSFER",
    "accepted_date": "2026-03-15", "start_date": "2026-04-01",
    "assigned_user_id": 2, "remittance_day": 15,
    "deposit_custodian": "COMPANY", "fee_plan_id": _int(PLAN_ID_SQL),
    "status": "ACTIVE",
    "units": [{"unit_id": _int(sql1(
        "SELECT id FROM units WHERE tenant_id=1 AND unit_number='U-103' "
        "AND building_id=(SELECT id FROM buildings WHERE tenant_id=1 "
        "AND building_code='B-1')")), "valid_from": "2026-04-01"}]})
check("6.3 isolation: normal path cannot create an ACTIVE contract "
      "(create forces DRAFT)",
      not (st in (200, 201) and isinstance(body, dict)
           and body.get("status") == "ACTIVE"),
      f"{st} {body.get('status') if isinstance(body, dict) else body}")
st, body = manager.call("POST", "/api/rental/leases", {
    "lease_code": f"L-NORM-{TAG}",
    "unit_id": _int(sql1(
        "SELECT id FROM units WHERE tenant_id=1 AND unit_number='U-103' "
        "AND building_id=(SELECT id FROM buildings WHERE tenant_id=1 "
        "AND building_code='B-1')")),
    "tenant_party_id": _int(party_id("PA-TEN")),
    "contract_type": "STANDARD", "start_date": "2026-04-01",
    "rent_amount": 50000, "common_fee_amount": 0,
    "deposit_amount": 0, "key_money_amount": 0, "payment_due_day": 27,
    "status": "OCCUPIED"})
check("6.3 isolation: normal path cannot create an OCCUPIED lease "
      "(create forces DRAFT)",
      not (st in (200, 201) and isinstance(body, dict)
           and body.get("status") == "OCCUPIED"),
      f"{st} {body.get('status') if isinstance(body, dict) else body}")

# -- S10: aggregate propagation -------------------------------------------------------
job10, _s, _b = run_job({
    "M5": [M5_H,
           m5_row("MC-AGG", "MC-AGG"),
           m5_row("MC-SH", "MC-SH", **{"開始日": "2026-04-01",
                                        "終了日": "2027-03-31"}),
           m5_row("MC-OK", "MC-OK", **{"開始日": "2028-04-01",
                                        "終了日": "2029-03-31"})],
    "M5U": [M5U_H,
            m5u_row("CU-AGG", "MC-AGG", "U-NOPE"),
            m5u_row("CU-SH", "MC-SH", "U-104"),
            m5u_row("CU-OK", "MC-OK", "U-103", **{
                "効力開始日": "2028-04-01", "効力終了日": "2029-03-31"})],
    "M4": [M4_H,
           row(M4_H, **{"持分キー": "SH-9", "部屋キー": "U-104",
                        "所有者キー": "PA-OWN", "持分分子": 1,
                        "持分分母": 2, "効力開始日": "2026-01-01",
                        "取得事由": "期初"})],
})
check("aggregate: child with an unresolvable unit is HELD",
      row_of(job10, "M5U", "CU-AGG") == "HELD:0",
      row_of(job10, "M5U", "CU-AGG"))
check("aggregate: a HELD child holds the whole aggregate (parent HELD)",
      row_of(job10, "M5", "MC-AGG") == "HELD:0",
      row_of(job10, "M5", "MC-AGG"))
check("aggregate: SHARE-incomplete unit's contract is HELD "
      "(never posted as LEGACY_SINGLE 100%)",
      row_of(job10, "M5", "MC-SH") == "HELD:0",
      row_of(job10, "M5", "MC-SH"))
check("aggregate: the incomplete share row itself is HELD",
      row_of(job10, "M4", "SH-9") == "HELD:0",
      row_of(job10, "M4", "SH-9"))
check("aggregate: an unrelated aggregate stays VALID",
      row_of(job10, "M5", "MC-OK") == "VALID:1",
      row_of(job10, "M5", "MC-OK"))
walk_to_approved(job10)
st, body = execute(job10)
check("aggregate: unrelated aggregate posts while held ones do not",
      st == 200 and contract_id("MC-OK") != ""
      and contract_id("MC-AGG") == "" and contract_id("MC-SH") == "",
      f"{st} {detail_of(body)}")

# Atomicity: a failing child posts neither the contract nor its root.
job10b, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-ATOM", "MC-ATOM")],
    "M5U": [M5U_H, m5u_row("CU-ATOM", "MC-ATOM", "U-102")],
})
check("atomicity setup: contract over the shared U-102 is gate-rejected",
      row_of(job10b, "M5", "MC-ATOM") == "REJECTED:0",
      row_of(job10b, "M5", "MC-ATOM"))
walk_to_approved(job10b)
st, body = execute(job10b)
check("atomicity: neither the contract nor a root was posted",
      contract_id("MC-ATOM") == ""
      and sql1(f"SELECT COUNT(*) FROM master_source_registry "
               f"WHERE tenant_id=1 AND source_identity_key="
               f"'{SYSTEM}:{NS}:MGMT_CONTRACT:MC-ATOM'") == "0")

# -- S11: M-032 obligation carry-over ---------------------------------------------------
job11, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-OB1", "MC-OB1", **{
        "開始日": "2030-04-01", "終了日": "2031-03-31",
        "義務種別": "IMPORTANT_MATTER_EXPLANATION",
        "義務状態": "PENDING", "義務期限": "2026-05-31"})],
    "M5U": [M5U_H, m5u_row("CU-OB1", "MC-OB1", "U-103", **{
        "効力開始日": "2030-04-01", "効力終了日": "2031-03-31"})],
})
walk_to_approved(job11)
st, body = execute(job11)
check("M-032: contract with a PENDING obligation posts",
      st == 200, f"{st} {detail_of(body)}")
NOTE1 = sql1(f"SELECT id FROM migration_obligation_notes "
             f"WHERE tenant_id=1 AND target_type='MGMT_CONTRACT' "
             f"AND target_id={contract_id('MC-OB1')}")
check("M-032: note registered with PENDING status and domain pointer",
      NOTE1 != "" and sql1(
          f"SELECT CONCAT(status, ':', domain_record_type) "
          f"FROM migration_obligation_notes WHERE id={NOTE1}")
      == "PENDING:DOCUMENT_INSTANCE")
DOC1 = sql1(f"SELECT domain_record_id FROM migration_obligation_notes "
            f"WHERE id={NOTE1}")
check("M-032: domain record is a DRAFT document holding the note id",
      sql1(f"SELECT CONCAT(status, ':', IF(issued_at IS NULL, "
           f"'NULL', 'SET'), ':', migration_obligation_note_id) "
           f"FROM document_instances WHERE id={DOC1}")
      == f"DRAFT:NULL:{NOTE1}")
check("M-032: no delivery was generated for the DRAFT document",
      sql1(f"SELECT COUNT(*) FROM document_deliveries "
           f"WHERE tenant_id=1 AND instance_id={DOC1}") == "0")
st, body = manager.call("POST", f"{G106}/obligation-notes/try-close",
                        {"note_id": _int(NOTE1)})
check("M-032: note does not close before the domain record completes",
      st == 200 and body.get("closed") in (False, 0),
      f"{st} {body}")
sql1(f"UPDATE document_instances SET status='ISSUED', "
     f"issued_at='2026-05-01 00:00:00' WHERE id={DOC1}")
st, body = manager.call("POST", f"{G106}/obligation-notes/try-close",
                        {"note_id": _int(NOTE1)})
check("M-032: note closes once the domain record completes",
      st == 200 and body.get("closed") in (True, 1)
      and sql1(f"SELECT IF(closed_at IS NULL, 'NULL', 'SET') "
               f"FROM migration_obligation_notes WHERE id={NOTE1}")
      == "SET", f"{st} {body}")

job11b, _s, _b = run_job({
    "M6": [M6_H, m6_row("L-OB", "L-OB", **{
        "部屋キー": "U-101", "借主キー": "PA-TEN2",
        "保証人キー": None,
        "義務種別": "RENEWAL_PROCEDURE", "義務状態": "UNKNOWN"})],
    "M6P": [M6P_H,
            m6p_row("LP-OB", "L-OB", "PA-TEN2", "LESSEE",
                    **{"主担当": 1})],
})
walk_to_approved(job11b)
st, body = execute(job11b)
check("M-032: lease with an UNKNOWN obligation posts",
      st == 200, f"{st} {detail_of(body)}")
NOTE2 = sql1(f"SELECT id FROM migration_obligation_notes "
             f"WHERE tenant_id=1 AND target_type='LEASE' "
             f"AND target_id={lease_id('L-OB')}")
check("M-032: UNKNOWN note points at an OPEN renewal case holding "
      "the note id",
      NOTE2 != "" and sql1(
          f"SELECT CONCAT(n.status, ':', r.case_status, ':', "
          f"r.migration_obligation_note_id) "
          f"FROM migration_obligation_notes n JOIN renewal_cases r "
          f"ON r.tenant_id=n.tenant_id "
          f"AND r.id=n.domain_record_id WHERE n.id={NOTE2}")
      == f"UNKNOWN:OPEN:{NOTE2}")
st, body = manager.call("POST", f"{G106}/obligation-notes/try-close",
                        {"note_id": _int(NOTE2)})
check("M-032: UNKNOWN is carried as incomplete (never closed as done)",
      st == 200 and body.get("closed") in (False, 0),
      f"{st} {body}")

job11c, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-OB2", "MC-OB2", **{
        "開始日": "2029-04-01", "終了日": "2030-03-31",
        "義務種別": "TERMINATION_PROCEDURE", "義務状態": "PENDING"})],
    "M5U": [M5U_H, m5u_row("CU-OB2", "MC-OB2", "U-103", **{
        "効力開始日": "2029-04-01", "効力終了日": "2030-03-31"})],
})
walk_to_approved(job11c)
st, body = execute(job11c)
NOTE3 = sql1(f"SELECT id FROM migration_obligation_notes "
             f"WHERE tenant_id=1 AND target_type='MGMT_CONTRACT' "
             f"AND target_id={contract_id('MC-OB2')}")
check("M-032: termination obligation creates an OPEN termination case",
      st == 200 and NOTE3 != "" and sql1(
          f"SELECT CONCAT(t.case_status, ':', "
          f"t.migration_obligation_note_id) "
          f"FROM migration_obligation_notes n JOIN termination_cases t "
          f"ON t.tenant_id=n.tenant_id "
          f"AND t.id=n.domain_record_id WHERE n.id={NOTE3}")
      == f"OPEN:{NOTE3}", f"{st} {detail_of(body)}")
TC3 = sql1(f"SELECT domain_record_id FROM migration_obligation_notes "
           f"WHERE id={NOTE3}")
sql1(f"UPDATE termination_cases SET case_status='CLOSED' WHERE id={TC3}")
st, body = manager.call("POST", f"{G106}/obligation-notes/try-close",
                        {"note_id": _int(NOTE3)})
check("M-032: termination note closes after the case closes",
      st == 200 and body.get("closed") in (True, 1), f"{st} {body}")

job11d, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-OB3", "MC-OB3", **{
        "開始日": "2031-04-01", "終了日": "2032-03-31",
        "義務種別": "MANAGEMENT_REPORT", "義務状態": "DONE",
        "義務証拠参照": "REPORT-DELIVERED-2026"})],
    "M5U": [M5U_H, m5u_row("CU-OB3", "MC-OB3", "U-103", **{
        "効力開始日": "2031-04-01", "効力終了日": "2032-03-31"})],
})
walk_to_approved(job11d)
st, body = execute(job11d)
NOTE4 = sql1(f"SELECT id FROM migration_obligation_notes "
             f"WHERE tenant_id=1 AND target_type='MGMT_CONTRACT' "
             f"AND target_id={contract_id('MC-OB3')}")
check("M-032: DONE obligation is evidence only (no domain record)",
      st == 200 and NOTE4 != "" and sql1(
          f"SELECT CONCAT(status, ':', IF(domain_record_id IS NULL, "
          f"'NULL', 'SET')) FROM migration_obligation_notes "
          f"WHERE id={NOTE4}") == "DONE:NULL"
      and sql1(f"SELECT COUNT(*) FROM document_instances "
               f"WHERE tenant_id=1 AND migration_obligation_note_id="
               f"{NOTE4}") == "0",
      f"{st} {detail_of(body)}")

# -- S12: round-trip / idempotency -------------------------------------------------------
def make_csv(headers, rows):
    lines = [",".join(headers)]
    for r in rows:
        lines.append(",".join("" if v is None else str(v) for v in r))
    return ("\n".join(lines) + "\n").encode()


def run_csv_job(file_specs):
    job_id = mk_job()
    for kind, content in file_specs:
        manifest = {"template_code": TEMPLATE_CODE,
                    "template_version": 1, "sheet_kind": kind}
        status, body = upload(manager, job_id, f"{kind}.csv", content,
                              manifest=manifest)
    return job_id


MC_RT = m5_row("MC-RT", "MC-RT", **{"開始日": "2032-04-01",
                                    "終了日": "2033-03-31"})
CU_RT = m5u_row("CU-RT", "MC-RT", "U-103", **{
    "効力開始日": "2032-04-01", "効力終了日": "2033-03-31"})
csv_a = [(  "M5", make_csv(M5_H, [MC_RT])),
         ("M5U", make_csv(M5U_H, [CU_RT]))]
csv_b = [("M5", make_csv(M5_H, [MC_RT]) + b"\n"),
         ("M5U", make_csv(M5U_H, [CU_RT]) + b"\n")]
job_rt1 = run_csv_job(csv_a)
walk_to_approved(job_rt1)
st, body = execute(job_rt1)
check("round-trip setup: CSV contract posts",
      st == 200 and contract_id("MC-RT") != "",
      f"{st} {detail_of(body)}")
job_rt2 = run_csv_job(csv_b)
walk_to_approved(job_rt2)
st, body = execute(job_rt2)
check("round-trip: re-import is an idempotent hit (no second entity)",
      st == 200 and sql1(
          "SELECT COUNT(*) FROM management_contracts WHERE tenant_id=1 "
          "AND contract_code='MC-RT'") == "1"
      and sql1(f"SELECT COUNT(*) FROM master_source_registry "
               f"WHERE tenant_id=1 AND source_identity_key="
               f"'{SYSTEM}:{NS}:MGMT_CONTRACT:MC-RT'") == "1"
      and sql1(f"SELECT COUNT(*) FROM contract_terms_versions "
               f"WHERE tenant_id=1 AND contract_id="
               f"{contract_id('MC-RT')}") == "1",
      f"{st} {detail_of(body)}")

print(f"SUMMARY pass={h.PASS_COUNT} fail={len(h.FAILURES)}")
if h.FAILURES:
    print("FAILURES: " + ", ".join(h.FAILURES))
    sys.exit(1)
