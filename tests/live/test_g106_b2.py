"""G1-06 B2 live suite: file intake and master-data import
(spec sections 3 / 4 / 5).

Coverage, per the B2 build brief section 6 check list:
- schema pins are in verify_g106_b2_schema.py;
- F-B1-1: the generic transition endpoint refuses every transition
  out of POSTING (E-POST-VIA-PROTOCOL) while the internal posting /
  protocol paths keep working;
- template eligibility (ELIGIBLE / WITHDRAWN / unknown version /
  missing __meta / CSV manifest missing / whitelist);
- mapping profiles: a job bound to v1 keeps parsing with v1 after
  v2 is created; unbound jobs use the standard columns;
- resource limits (sheet rows / cell text);
- formulas (key field -> E-FORMULA-KEY, non-key with cache ->
  W-FORMULA + cached value, non-key without cache -> E-TYPE);
- normalisation (fullwidth / thousands / currency, empty != 0,
  leading zeros, date formats, wareki, enum dictionary, negative
  parentheses);
- CSV escape restoration for product-generated files only;
- M1 / M3 / M2 posting, business-key duplicates, heuristic
  duplicates, branch default, postal / invoice formats;
- M4 shares: reduction, overlap, segment sums (complete vs
  incomplete composition), LEGACY_SINGLE -> EXPLICIT + mirror,
  W-MIRROR, posting-transaction revalidation;
- the section 5.3 share gate (IM-E06);
- round-trip identity (duplicate file, idempotent re-import,
  native identity keys);
- integration: one job with M1+M3+M2+M4 posts atomically and the
  receipt / archive / registry counts match the database.
"""
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile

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
SYSTEM = f"B2-{TAG}"
TEMPLATE_CODE = f"STD-{TAG}"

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
               "M4": "SHARE"}


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience
        return ""


def detail_of(body):
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("error") or "")
    return str(body)


def esc(text):
    return h.sql_escape(str(text))


# -- shared fixtures ----------------------------------------------------
def mk_plan():
    code = f"PLN-{TAG}-{uuid.uuid4().hex[:6]}"
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "B2 Fixture KK",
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
        "description": "b2 fixture namespace"})
    return body.get("id", -1) if isinstance(body, dict) else -1


NS = f"NS-{TAG}"
mk_namespace(NS)


def mk_job(code=None, **extra):
    code = code or f"B2-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": PLAN_ID, "track": "MASTER",
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "b2 fixture import",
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


def job_status(job_id):
    return sql1("SELECT status FROM onboarding_import_jobs "
                f"WHERE id={job_id}")


def register_template(code=TEMPLATE_CODE, version="1"):
    return manager.call("POST", f"{G106}/templates", {
        "template_code": code, "template_version": version,
        "sheet_kinds": SHEET_KINDS, "dictionary": DICTIONARY,
        "description": "b2 fixture template"})


# -- upload helpers -------------------------------------------------------
def upload(client, job_id, filename, content, manifest=None):
    boundary = "----b2" + uuid.uuid4().hex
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
                # The sample-mode write cap is per session token;
                # re-login mints a fresh session (the harness call()
                # strategy) instead of waiting out the window.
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


def inject_cached_value(xlsx_bytes, sheet_name, cell_ref, cached):
    """Give a formula cell a cached value (openpyxl writes formulas
    without cached results; Excel-produced files carry them)."""
    zin = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
    workbook = zin.read("xl/workbook.xml").decode()
    rels = zin.read("xl/_rels/workbook.xml.rels").decode()
    sheet_match = re.search(
        r'<sheet[^>]*name="%s"[^>]*r:id="(rId\d+)"' % re.escape(sheet_name),
        workbook)
    rid = sheet_match.group(1)
    rel_match = re.search(
        r'<Relationship[^>]*Id="%s"[^>]*/>' % rid, rels)
    target = re.search(r'Target="([^"]+)"', rel_match.group(0)).group(1)
    target = target.lstrip("/")
    if not target.startswith("xl/"):
        target = "xl/" + target
    xml = zin.read(target).decode()
    pattern = re.compile(
        r'(<c r="%s")([^>]*)(>(<f>.*?</f>)(<v>.*?</v>)?(</c>))'
        % re.escape(cell_ref))

    def repl(match):
        return (f'{match.group(1)} t="str">{match.group(4)}'
                f"<v>{cached}</v></c>")

    xml_new, count = pattern.subn(repl, xml)
    assert count == 1, f"cell {cell_ref} not found in {sheet_name}"
    buf = io.BytesIO()
    zout = zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED)
    for item in zin.infolist():
        data = zin.read(item.filename)
        if item.filename == target:
            data = xml_new.encode()
        zout.writestr(item, data)
    zout.close()
    return buf.getvalue()


import csv as csv_module


def make_csv(header, rows):
    buf = io.StringIO()
    writer = csv_module.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


def manifest_for(kind, generated=False, code=TEMPLATE_CODE, version="1"):
    return {"template_code": code, "template_version": version,
            "sheet_kind": kind, "product_generated": generated}


def staging_rows(job_id):
    raw = sql1(
        "SELECT CONCAT(id, '|', sheet_kind, '|', source_record_key, '|', "
        "row_status, '|', candidate_flag) FROM import_staging_rows "
        f"WHERE job_id={job_id} ORDER BY id")
    out = []
    for line in raw.splitlines():
        parts = line.split("|")
        if len(parts) == 5:
            out.append({"id": int(parts[0]), "sheet_kind": parts[1],
                        "key": parts[2], "status": parts[3],
                        "candidate": parts[4]})
    return out


def row_normalized(row_id):
    raw = sql1("SELECT normalized_payload FROM import_staging_rows "
               f"WHERE id={row_id}")
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def error_codes(job_id, row_id=None):
    where = f"job_id={job_id}"
    if row_id is not None:
        where += f" AND staging_row_id={row_id}"
    return sql1("SELECT GROUP_CONCAT(error_code ORDER BY id) "
                f"FROM import_errors WHERE {where}")


M1_HEADER = ["物件キー", "物件コード", "物件名", "郵便番号", "住所",
             "建物種別", "構造", "建築年月", "階数", "管理開始日",
             "営業所コード", "備考"]
M3_HEADER = ["当事者キー", "当事者コード", "区分", "氏名／法人名",
             "フリガナ", "郵便番号", "住所", "電話", "メール", "担当者名",
             "代表者名", "登録番号", "送金先口座名義", "送金先参照", "備考"]
M2_HEADER = ["部屋キー", "物件キー", "部屋番号", "所有者キー", "階",
             "専有面積", "間取り", "募集賃料", "募集共益費", "備考"]
M4_HEADER = ["持分キー", "部屋キー", "所有者キー", "持分分子", "持分分母",
             "効力開始日", "効力終了日", "取得事由", "備考"]


def m1_row(key, code, name="物件", address="名古屋市中川区1-1",
           btype="マンション", postal="454-0945", branch=""):
    return [key, code, name, postal, address, btype, "RC造", "2001-04",
            5, "2026-04-01", branch, ""]


def m3_row(key, code, name="山田太郎", ptype="個人", phone="090-1111-2222",
           email="a@example.com", invoice="", representative=""):
    return [key, code, ptype, name, "", "454-0945", "名古屋市中川区2-2",
            phone, email, "", representative, invoice, "", "", ""]


def m2_row(key, building_key, number, owner_key, rent=80000, fee=5000,
           extra=None):
    row = [key, building_key, number, owner_key, 2, 55.5, "1LDK",
           rent, fee, ""]
    if extra:
        row = row + extra
    return row


def m4_row(key, unit_key, party_key, num, den, valid_from,
           valid_to="", reason="期初"):
    return [key, unit_key, party_key, num, den, valid_from, valid_to,
            reason, ""]


# MAIN branch fixture (idempotent).
sql1("INSERT INTO branches (tenant_id, branch_code, branch_name, status) "
     "SELECT 1, 'MAIN', '本店', 'ACTIVE' FROM DUAL "
     "WHERE NOT EXISTS (SELECT 1 FROM branches WHERE tenant_id=1 "
     "AND branch_code='MAIN')")
MAIN_BRANCH_ID = sql1("SELECT id FROM branches WHERE tenant_id=1 "
                      "AND branch_code='MAIN'")

# Template registration.
status, body = register_template()
check("template: registration succeeds with ELIGIBLE",
      status == 201 and body.get("eligibility") == "ELIGIBLE",
      f"{status} {body}")
TEMPLATE_ID = body.get("id", -1)

# =====================================================================
# F-B1-1: generic transitions out of POSTING are refused
# =====================================================================
fb_job = mk_job()
sql1(f"UPDATE onboarding_import_jobs SET status='POSTING' "
     f"WHERE id={fb_job}")
status, body = transition(fb_job, "POST_FAILED")
check("F-B1-1: POSTING->POST_FAILED via generic endpoint is refused "
      "(E-POST-VIA-PROTOCOL)",
      status == 409 and "E-POST-VIA-PROTOCOL" in detail_of(body),
      f"{status} {body}")
check("F-B1-1: job stays POSTING after refused POST_FAILED",
      job_status(fb_job) == "POSTING", job_status(fb_job))
status, body = transition(fb_job, "POST_UNKNOWN")
check("F-B1-1: POSTING->POST_UNKNOWN via generic endpoint is refused",
      status == 409 and "E-POST-VIA-PROTOCOL" in detail_of(body),
      f"{status} {body}")
check("F-B1-1: job stays POSTING after refused POST_UNKNOWN",
      job_status(fb_job) == "POSTING", job_status(fb_job))
sql1(f"UPDATE onboarding_import_jobs SET status='CANCELLED' "
     f"WHERE id={fb_job}")

# Internal paths still work: a B1-style row posts via execute, and the
# 2.4 protocol entry point answers for a POSTED job.
ctrl_job = mk_job()
status, body = manager.call(
    "POST", f"{G106}/jobs/{ctrl_job}/staging-rows", {
        "file_seq": 1, "sheet_kind": "MASTER", "row_no": 1,
        "source_record_key": f"CTRL-{TAG}", "object_category": "BUILDING",
        "raw_payload": {"note": "control"}, "candidate_flag": True,
        "target_entity_type": "BUILDING", "target_entity_id": 101,
        "row_status": "VALIDATED", "disposition": "POST"})
walk_to_approved(ctrl_job)
status, body = execute(ctrl_job)
check("F-B1-1: internal execute path still posts (POSTED)",
      status == 200 and job_status(ctrl_job) == "POSTED",
      f"{status} {body}")
status, body = manager.call(
    "POST", f"{G106}/jobs/{ctrl_job}/resolve-post-unknown", {})
check("F-B1-1: resolve protocol still answers not_applicable "
      "for POSTED", status == 200
      and body.get("result") == "not_applicable", f"{status} {body}")

# =====================================================================
# Template eligibility
# =====================================================================
ok_job = mk_job()
xlsx = make_xlsx({"M1": [M1_HEADER, m1_row(f"K-{TAG}-OK", f"B-{TAG}-OK")]})
status, body = upload(manager, ok_job, "ok.xlsx", xlsx)
check("template: eligible template xlsx is accepted to VALIDATION_DONE",
      status == 200 and body.get("job_status") == "VALIDATION_DONE",
      f"{status} {body}")

# The withdraw path is exercised on its own template code so the
# main fixture template stays ELIGIBLE for the rest of the suite
# (re-registering the same code+version would hit the UNIQUE).
status, wd_tpl = register_template(code=f"WD-{TAG}")
WD_TEMPLATE_ID = wd_tpl.get("id", -1) if isinstance(wd_tpl, dict) else -1
status, body = exec_c.call(
    "POST", f"{G106}/templates/{WD_TEMPLATE_ID}/withdraw", {})
check("template: executive withdraws the template",
      status == 200 and body.get("eligibility") == "WITHDRAWN",
      f"{status} {body}")
wd_job = mk_job()
xlsx_wd = make_xlsx({"M1": [M1_HEADER,
                            m1_row(f"K-{TAG}-WD", f"B-{TAG}-WD")]},
                    meta=(f"WD-{TAG}", "1"))
status, body = upload(manager, wd_job, "wd.xlsx", xlsx_wd)
check("template: WITHDRAWN template file -> PARSE_FAILED + E-TEMPLATE",
      status == 200 and body.get("job_status") == "PARSE_FAILED"
      and "E-TEMPLATE" in error_codes(wd_job),
      f"{status} {body} {error_codes(wd_job)}")

unk_job = mk_job()
xlsx_unk = make_xlsx({"M1": [M1_HEADER, m1_row("K-U", "B-U")]},
                     meta=(TEMPLATE_CODE, "99"))
status, body = upload(manager, unk_job, "unk.xlsx", xlsx_unk)
check("template: unknown version -> PARSE_FAILED + E-TEMPLATE",
      status == 200 and body.get("job_status") == "PARSE_FAILED"
      and "E-TEMPLATE" in error_codes(unk_job), f"{status} {body}")

nm_job = mk_job()
xlsx_nm = make_xlsx({"M1": [M1_HEADER, m1_row("K-N", "B-N")]}, meta=None)
status, body = upload(manager, nm_job, "nm.xlsx", xlsx_nm)
check("template: missing __meta -> PARSE_FAILED + E-TEMPLATE",
      status == 200 and body.get("job_status") == "PARSE_FAILED"
      and "E-TEMPLATE" in error_codes(nm_job), f"{status} {body}")

cm_job = mk_job()
csv_bytes = make_csv(M1_HEADER, [m1_row("K-C", "B-C")])
status, body = upload(manager, cm_job, "m1.csv", csv_bytes)
check("template: CSV without manifest -> PARSE_FAILED + E-TEMPLATE",
      status == 200 and body.get("job_status") == "PARSE_FAILED"
      and "E-TEMPLATE" in error_codes(cm_job), f"{status} {body}")

wl_job = mk_job()
status, body = upload(manager, wl_job, "x.csv",
                      make_csv(M1_HEADER, [m1_row("K-WL", "B-WL")]),
                      manifest=manifest_for("XX"))
check("template: CSV sheet_kind outside the whitelist is not accepted",
      status == 200 and body.get("accepted") is False
      and body.get("error_code") == "E-TEMPLATE"
      and job_status(wl_job) == "RECEIVED", f"{status} {body}")

m5_job = mk_job()
status, body = upload(manager, m5_job, "m5.csv",
                      make_csv(M1_HEADER, [m1_row("K-M5", "B-M5")]),
                      manifest=manifest_for("M5"))
# B3 supersession: M5 became a supported kind in G1-06 B3 (spec
# section 6), so the B2-era refusal premise no longer holds; the
# check now asserts the supported behaviour instead (count kept).
check("template: M5 supported since B3 -> CSV accepted and parsed",
      status == 200 and body.get("error_code") is None
      and body.get("rows_created") == 1, f"{status} {body}")

# =====================================================================
# Mapping profiles
# =====================================================================
CUSTOM_HEADER = ["キー", "コード", "名前", "郵便", "住所", "種別"]
CUSTOM_MAPPING = {"キー": "__key__", "コード": "building_code",
                  "名前": "building_name", "郵便": "postal_code",
                  "住所": "address", "種別": "building_type"}
status, prof1 = manager.call("POST", f"{G106}/mapping-profiles", {
    "profile_code": f"MP-{TAG}", "template_code": TEMPLATE_CODE,
    "template_version": "1", "mapping": CUSTOM_MAPPING})
check("mapping: profile v1 is created ACTIVE",
      status == 201 and prof1.get("version") == 1
      and prof1.get("status") == "ACTIVE", f"{status} {prof1}")
PROFILE1_ID = prof1.get("id", -1)

custom_csv = make_csv(CUSTOM_HEADER, [[f"K-{TAG}-MP", f"B-{TAG}-MP",
                                       "映射物件", "454-0945",
                                       "名古屋市中川区3-3", "マンション"]])
bound_job = mk_job(mapping_profile_id=PROFILE1_ID, mapping_version=1)
status, body = upload(manager, bound_job, "mp.csv", custom_csv,
                      manifest=manifest_for("M1"))
rows = staging_rows(bound_job)
norm = row_normalized(rows[0]["id"]) if rows else {}
check("mapping: job bound to v1 parses with the v1 mapping",
      status == 200 and norm.get("building_code") == f"B-{TAG}-MP"
      and norm.get("building_type") == "APARTMENT",
      f"{status} {body} {norm}")

status, prof2 = manager.call("POST", f"{G106}/mapping-profiles", {
    "profile_code": f"MP-{TAG}", "template_code": TEMPLATE_CODE,
    "template_version": "1",
    "mapping": dict(CUSTOM_MAPPING, **{"コード": "building_name",
                                       "名前": "building_code"})})
old_status = sql1("SELECT status FROM mapping_profiles "
                  f"WHERE id={PROFILE1_ID}")
check("mapping: creating v2 supersedes v1",
      status == 201 and prof2.get("version") == 2
      and old_status == "SUPERSEDED", f"{status} {prof2} {old_status}")

bound2_job = mk_job(mapping_profile_id=PROFILE1_ID, mapping_version=1)
custom_csv2 = make_csv(CUSTOM_HEADER, [[f"K-{TAG}-MP", f"B-{TAG}-MP",
                                        "映射物件2", "454-0945",
                                        "名古屋市中川区3-3", "マンション"]])
status, body = upload(manager, bound2_job, "mp.csv", custom_csv2,
                      manifest=manifest_for("M1"))
rows = staging_rows(bound2_job)
norm = row_normalized(rows[0]["id"]) if rows else {}
check("mapping: a job bound to v1 still parses with v1 after v2 exists",
      status == 200 and norm.get("building_code") == f"B-{TAG}-MP",
      f"{status} {body} {norm}")

std_job = mk_job()
status, body = upload(manager, std_job, "std.csv",
                      make_csv(M1_HEADER, [m1_row(f"K-{TAG}-STD",
                                                  f"B-{TAG}-STD")]),
                      manifest=manifest_for("M1"))
rows = staging_rows(std_job)
norm = row_normalized(rows[0]["id"]) if rows else {}
check("mapping: unbound job falls back to the standard columns",
      status == 200 and norm.get("building_code") == f"B-{TAG}-STD",
      f"{status} {body} {norm}")

# =====================================================================
# Resource limits
# =====================================================================
big_rows = [[f"K-{i}", f"B-{TAG}-{i}", "物件", "454-0945",
             "名古屋市中川区1-1", "マンション", "RC造", "2001-04", 5,
             "2026-04-01", "", ""] for i in range(50001)]
big_job = mk_job()
status, body = upload(manager, big_job, "big.csv",
                      make_csv(M1_HEADER, big_rows),
                      manifest=manifest_for("M1"))
check("resource: CSV with 50,001 rows -> E-RESOURCE PARSE_FAILED",
      status == 200 and body.get("job_status") == "PARSE_FAILED"
      and body.get("error_code") == "E-RESOURCE", f"{status} {body}")

cell_job = mk_job()
long_row = m1_row(f"K-{TAG}-LC", f"B-{TAG}-LC")
long_row[11] = "x" * 32001
status, body = upload(manager, cell_job, "cell.csv",
                      make_csv(M1_HEADER, [long_row]),
                      manifest=manifest_for("M1"))
check("resource: cell text of 32,001 chars -> E-RESOURCE",
      status == 200 and body.get("error_code") == "E-RESOURCE",
      f"{status} {body}")

# =====================================================================
# Formulas
# =====================================================================
fx_job = mk_job()
fx_row = m1_row(f"K-{TAG}-FX", f"B-{TAG}-FX")
fx_row[1] = '=CONCAT("B-", "FX")'          # key field formula
fx = make_xlsx({"M1": [M1_HEADER, fx_row]})
status, body = upload(manager, fx_job, "fx.xlsx", fx)
rows = staging_rows(fx_job)
check("formula: key-field formula -> REJECTED with E-FORMULA-KEY",
      status == 200 and rows and rows[0]["status"] == "REJECTED"
      and "E-FORMULA-KEY" in error_codes(fx_job, rows[0]["id"]),
      f"{status} {body} {rows}")

fx2_job = mk_job()
fx2_row = m1_row(f"K-{TAG}-FW", f"B-{TAG}-FW")
fx2_row[11] = '="備考テスト"'               # notes formula (non-key)
fx2 = make_xlsx({"M1": [M1_HEADER, fx2_row]})
fx2 = inject_cached_value(fx2, "M1", "L2", "備考テスト")
status, body = upload(manager, fx2_job, "fx2.xlsx", fx2)
rows = staging_rows(fx2_job)
norm = row_normalized(rows[0]["id"]) if rows else {}
check("formula: non-key formula with cache -> W-FORMULA + cached value",
      status == 200 and rows and rows[0]["status"] in ("WARNING", "VALID")
      and "W-FORMULA" in error_codes(fx2_job, rows[0]["id"])
      and norm.get("notes") == "備考テスト",
      f"{status} {body} {rows} {norm}")

fx3_job = mk_job()
fx3_row = m1_row(f"K-{TAG}-FN", f"B-{TAG}-FN")
fx3_row[11] = '="備考テスト"'
fx3 = make_xlsx({"M1": [M1_HEADER, fx3_row]})
status, body = upload(manager, fx3_job, "fx3.xlsx", fx3)
rows = staging_rows(fx3_job)
check("formula: non-key formula without cache -> E-TYPE REJECTED",
      status == 200 and rows and rows[0]["status"] == "REJECTED"
      and "E-TYPE" in error_codes(fx3_job, rows[0]["id"]),
      f"{status} {body} {rows}")

# =====================================================================
# Normalisation
# =====================================================================
norm_job = mk_job()
n_header = M2_HEADER
n_rows = [
    # fullwidth digits + thousands separator; empty common fee
    [f"U-{TAG}-N1", f"K-{TAG}-NB", "007", f"P-{TAG}-NO", "２",
     "５５.５", "1LDK", "１２０,０００", "", ""],
    # wareki date in a SHARE-like position is covered below; here a
    # bad advertised rent with parentheses
    [f"U-{TAG}-N2", f"K-{TAG}-NB", "008", f"P-{TAG}-NO", "2", "40",
     "1K", "(90000)", "0", ""],
]
# building/party keys referenced above do not need to exist for
# normalisation assertions (rows validate independently of posting).
status, body = upload(manager, norm_job, "n.csv",
                      make_csv(n_header, n_rows),
                      manifest=manifest_for("M2"))
rows = staging_rows(norm_job)
by_key = {r["key"]: r for r in rows}
norm1 = row_normalized(by_key[f"U-{TAG}-N1"]["id"]) if by_key else {}
check("normalisation: fullwidth/thousands normalised, unit_number "
      "keeps leading zeros, empty fee is NULL not 0",
      norm1.get("advertised_rent") == 120000
      and norm1.get("unit_number") == "007"
      and norm1.get("advertised_common_fee") is None
      and norm1.get("floor_area") == 55.5,
      f"{norm1}")
check("normalisation: negative parentheses -> E-TYPE REJECTED",
      by_key.get(f"U-{TAG}-N2", {}).get("status") == "REJECTED"
      and "E-TYPE" in error_codes(norm_job,
                                  by_key[f"U-{TAG}-N2"]["id"]),
      f"{by_key}")

date_job = mk_job()
d_rows = [
    m4_row(f"S-{TAG}-D1", f"U-{TAG}-DX", f"P-{TAG}-DX", 1, 1,
           "2026/04/01"),
    m4_row(f"S-{TAG}-D2", f"U-{TAG}-DX", f"P-{TAG}-DX", 1, 1,
           "令和8年4月1日"),
    m4_row(f"S-{TAG}-D3", f"U-{TAG}-DZ", f"P-{TAG}-DZ", 1, 1,
           "2026-04-01"),
]
status, body = upload(manager, date_job, "d.csv",
                      make_csv(M4_HEADER, d_rows),
                      manifest=manifest_for("M4"))
rows = staging_rows(date_job)
by_key = {r["key"]: r for r in rows}
norm_d1 = row_normalized(by_key[f"S-{TAG}-D1"]["id"]) if by_key else {}
norm_d3 = row_normalized(by_key[f"S-{TAG}-D3"]["id"]) if by_key else {}
check("normalisation: YYYY/MM/DD is accepted and normalised",
      norm_d1.get("valid_from") == "2026-04-01"
      and norm_d3.get("valid_from") == "2026-04-01",
      f"{norm_d1} {norm_d3}")
check("normalisation: wareki date -> E-TYPE REJECTED",
      by_key.get(f"S-{TAG}-D2", {}).get("status") == "REJECTED"
      and "E-TYPE" in error_codes(date_job,
                                  by_key[f"S-{TAG}-D2"]["id"]),
      f"{by_key}")

enum_job = mk_job()
e_rows = [
    m1_row(f"K-{TAG}-E1", f"B-{TAG}-E1", btype="マンション"),
    m1_row(f"K-{TAG}-E2", f"B-{TAG}-E2", btype="APARTMENT"),
    m1_row(f"K-{TAG}-E3", f"B-{TAG}-E3", btype="タワー"),
]
status, body = upload(manager, enum_job, "e.csv",
                      make_csv(M1_HEADER, e_rows),
                      manifest=manifest_for("M1"))
rows = staging_rows(enum_job)
by_key = {r["key"]: r for r in rows}
n_e1 = row_normalized(by_key[f"K-{TAG}-E1"]["id"]) if by_key else {}
n_e2 = row_normalized(by_key[f"K-{TAG}-E2"]["id"]) if by_key else {}
check("normalisation: enum label and code both resolve to the code",
      n_e1.get("building_type") == "APARTMENT"
      and n_e2.get("building_type") == "APARTMENT", f"{n_e1} {n_e2}")
check("normalisation: value outside the dictionary -> E-DOMAIN",
      by_key.get(f"K-{TAG}-E3", {}).get("status") == "REJECTED"
      and "E-DOMAIN" in error_codes(enum_job,
                                    by_key[f"K-{TAG}-E3"]["id"]),
      f"{by_key}")

# =====================================================================
# CSV escape restoration
# =====================================================================
esc_job = mk_job()
esc_row = m1_row(f"K-{TAG}-ESC", f"B-{TAG}-ESC")
esc_row[11] = "'=SUM(A1:A2)"
status, body = upload(manager, esc_job, "esc.csv",
                      make_csv(M1_HEADER, [esc_row]),
                      manifest=manifest_for("M1", generated=True))
rows = staging_rows(esc_job)
norm = row_normalized(rows[0]["id"]) if rows else {}
check("csv escape: product-generated CSV restores the original value",
      norm.get("notes") == "=SUM(A1:A2)", f"{norm}")

esc2_job = mk_job()
esc2_row = m1_row(f"K-{TAG}-ES2", f"B-{TAG}-ES2")
esc2_row[11] = "'=SUM(A1:A2)"
status, body = upload(manager, esc2_job, "esc2.csv",
                      make_csv(M1_HEADER, [esc2_row]),
                      manifest=manifest_for("M1", generated=False))
rows = staging_rows(esc2_job)
norm = row_normalized(rows[0]["id"]) if rows else {}
check("csv escape: external CSV is not restored",
      norm.get("notes") == "'=SUM(A1:A2)", f"{norm}")

# =====================================================================
# M1 / M3 validation-level checks
# =====================================================================
# Pre-existing building (SQL fixture) for the business-key conflict.
sql1("INSERT INTO buildings (tenant_id, building_code, building_name, "
     "postal_code, address, building_type, status) VALUES "
     f"(1, 'B-{TAG}-PRE', '既存物件', '454-0945', '名古屋市中川区9-9', "
     "'APARTMENT', 'ACTIVE')")
dup_job = mk_job()
status, body = upload(manager, dup_job, "dup.csv",
                      make_csv(M1_HEADER,
                               [m1_row(f"K-{TAG}-DUP", f"B-{TAG}-PRE")]),
                      manifest=manifest_for("M1"))
rows = staging_rows(dup_job)
check("M1: building_code colliding with a different existing entity "
      "-> E-DUP-BIZKEY REJECTED",
      rows and rows[0]["status"] == "REJECTED"
      and "E-DUP-BIZKEY" in error_codes(dup_job, rows[0]["id"]),
      f"{rows} {error_codes(dup_job)}")

heur_job = mk_job()
status, body = upload(manager, heur_job, "heur.csv",
                      make_csv(M1_HEADER,
                               [m1_row(f"K-{TAG}-HEU", f"B-{TAG}-HEU",
                                       name="既存物件",
                                       address="名古屋市中川区9-9")]),
                      manifest=manifest_for("M1"))
rows = staging_rows(heur_job)
check("M1: heuristic duplicate (name+address) -> W-DUP-HEURISTIC, "
      "held as non-candidate",
      rows and rows[0]["status"] == "HELD"
      and rows[0]["candidate"] == "0"
      and "W-DUP-HEURISTIC" in error_codes(heur_job, rows[0]["id"]),
      f"{rows} {error_codes(heur_job)}")

postal_job = mk_job()
status, body = upload(manager, postal_job, "postal.csv",
                      make_csv(M1_HEADER,
                               [m1_row(f"K-{TAG}-PO", f"B-{TAG}-PO",
                                       postal="1234")]),
                      manifest=manifest_for("M1"))
rows = staging_rows(postal_job)
check("M1: malformed postal code -> REJECTED",
      rows and rows[0]["status"] == "REJECTED", f"{rows}")

inv_job = mk_job()
status, body = upload(manager, inv_job, "inv.csv",
                      make_csv(M3_HEADER,
                               [m3_row(f"P-{TAG}-IV", f"PT-{TAG}-IV",
                                       invoice="T123")]),
                      manifest=manifest_for("M3"))
rows = staging_rows(inv_job)
check("M3: invoice registrant number not matching ^T\\d{13}$ -> "
      "REJECTED", rows and rows[0]["status"] == "REJECTED", f"{rows}")

sql1("INSERT INTO parties (tenant_id, party_code, party_type, "
     "display_name, phone, status) VALUES "
     f"(1, 'PT-{TAG}-PRE', 'INDIVIDUAL', '既存太郎', '090-9999-8888', "
     "'ACTIVE')")
pheur_job = mk_job()
status, body = upload(manager, pheur_job, "pheur.csv",
                      make_csv(M3_HEADER,
                               [m3_row(f"P-{TAG}-HEU", f"PT-{TAG}-HEU",
                                       name="既存太郎",
                                       phone="090-9999-8888")]),
                      manifest=manifest_for("M3"))
rows = staging_rows(pheur_job)
check("M3: heuristic duplicate (name+phone) -> W-DUP-HEURISTIC, "
      "held as non-candidate",
      rows and rows[0]["status"] == "HELD"
      and rows[0]["candidate"] == "0"
      and "W-DUP-HEURISTIC" in error_codes(pheur_job, rows[0]["id"]),
      f"{rows} {error_codes(pheur_job)}")

# M2 duplicate unit within one job.
dup2_job = mk_job()
status, body = upload(manager, dup2_job, "dup2.csv",
                      make_csv(M2_HEADER, [
                          m2_row(f"U-{TAG}-W1", f"K-{TAG}-WB", "101",
                                 f"P-{TAG}-WO"),
                          m2_row(f"U-{TAG}-W2", f"K-{TAG}-WB", "101",
                                 f"P-{TAG}-WO"),
                      ]), manifest=manifest_for("M2"))
rows = staging_rows(dup2_job)
statuses = {r["key"]: r["status"] for r in rows}
check("M2: duplicate unit in the same building within one job -> "
      "E-DUP-BIZKEY",
      statuses.get(f"U-{TAG}-W2") == "REJECTED"
      and "E-DUP-BIZKEY" in error_codes(dup2_job), f"{statuses}")

# =====================================================================
# Integration: M1 + M3 + M2 + M4 in one job
# =====================================================================
int_job = mk_job()
int_xlsx = make_xlsx({
    "M1": [M1_HEADER, m1_row(f"K-{TAG}-I1", f"B-{TAG}-I1",
                             name="統合物件", branch="")],
    "M3": [M3_HEADER,
           m3_row(f"P-{TAG}-I1", f"PT-{TAG}-I1", name="統合一郎",
                  representative="統合一郎",
                  invoice="T1234567890123"),
           m3_row(f"P-{TAG}-I2", f"PT-{TAG}-I2", name="統合二郎",
                  phone="090-3333-4444", email="b@example.com")],
    "M2": [M2_HEADER,
           m2_row(f"U-{TAG}-I1", f"K-{TAG}-I1", "101", f"P-{TAG}-I1")],
    "M4": [M4_HEADER,
           m4_row(f"S-{TAG}-I1", f"U-{TAG}-I1", f"P-{TAG}-I1", 2, 3,
                  "2026-04-01"),
           m4_row(f"S-{TAG}-I2", f"U-{TAG}-I1", f"P-{TAG}-I2", 1, 3,
                  "2026-04-01")],
})
status, body = upload(manager, int_job, "int.xlsx", int_xlsx)
rows = staging_rows(int_job)
statuses = {r["key"]: (r["status"], r["candidate"]) for r in rows}
check("integration: all rows of the combined job are candidates",
      status == 200 and len(rows) == 6
      and all(v[1] == "1" for v in statuses.values()),
      f"{status} {body} {statuses}")
m1_row_id = next((r["id"] for r in rows if r["key"] == f"K-{TAG}-I1"), -1)
check("M1: missing branch code -> W-BRANCH-DEFAULT recorded",
      "W-BRANCH-DEFAULT" in error_codes(int_job, m1_row_id),
      error_codes(int_job, m1_row_id))

walk_to_approved(int_job)
status, body = execute(int_job)
check("integration: combined job posts to POSTED",
      status == 200 and job_status(int_job) == "POSTED",
      f"{status} {body}")
building = sql1("SELECT CONCAT(id, '|', branch_id) FROM buildings "
                f"WHERE building_code='B-{TAG}-I1'")
building_id, branch_id = (building.split("|") + ["", ""])[:2]
check("M1: posted building carries the MAIN branch id",
      branch_id == MAIN_BRANCH_ID, building)
party1 = sql1("SELECT CONCAT(representative_name, '|', "
              "invoice_registrant_number) FROM parties "
              f"WHERE party_code='PT-{TAG}-I1'")
check("M3: posted party carries the supplement columns",
      party1 == "統合一郎|T1234567890123", party1)
unit = sql1("SELECT CONCAT(u.management_status, '|', u.occupancy_status,"
            " '|', u.share_mode, '|', p.party_code) FROM units u "
            "JOIN parties p ON p.id=u.owner_party_id "
            f"WHERE u.building_id={building_id} AND u.unit_number='101'")
check("M2/M4: unit posted with initial statuses, EXPLICIT after "
      "shares, mirror = largest holder",
      unit == "MANAGED|VACANT|EXPLICIT|" + f"PT-{TAG}-I1", unit)
share_row = sql1("SELECT CONCAT(share_numerator, '/', share_denominator)"
                 " FROM ownership_shares s JOIN units u "
                 "ON u.id=s.unit_id JOIN parties p ON p.id=s.party_id "
                 f"WHERE u.building_id={building_id} "
                 f"AND p.party_code='PT-{TAG}-I1'")
check("M4: share 2/3 stays 2/3 (already reduced)", share_row == "2/3",
      share_row)
roots = sql1("SELECT COUNT(*) FROM master_source_registry "
             f"WHERE job_id={int_job}")
receipt = sql1("SELECT CONCAT(registered_count, '|', total_count) "
               f"FROM posting_receipts WHERE job_id={int_job}")
archived = sql1("SELECT COUNT(*) FROM import_evidence_archive "
                f"WHERE job_id={int_job}")
check("integration: registry roots / receipt / archive counts match",
      roots == "6" and receipt == "6|6" and archived == "6",
      f"roots={roots} receipt={receipt} archived={archived}")

# =====================================================================
# F-B2-1: W-STATUS-REF rows are HELD until disposition (spec 8.1 /
# M-021). A dedicated job pair isolates the gate: sr_job carries the
# source state columns on its M2 row; sr2_job is the same job without
# them. The disposition endpoint is B5 scope and does not exist in
# this batch, so "posts after disposition" cannot be checked here;
# the positive control proves selectivity instead: the identical row
# without its sole HELD trigger (W-STATUS-REF) posts normally.
# =====================================================================
sr_job = mk_job()
sr_xlsx = make_xlsx({
    "M1": [M1_HEADER, m1_row(f"K-{TAG}-S1", f"B-{TAG}-S1",
                             name="状態物件")],
    "M3": [M3_HEADER, m3_row(f"P-{TAG}-S1", f"PT-{TAG}-S1",
                             name="状態一郎")],
    "M2": [M2_HEADER + ["管理状態", "占有状態"],
           m2_row(f"U-{TAG}-S1", f"K-{TAG}-S1", "301", f"P-{TAG}-S1",
                  extra=["管理中", "入居中"])],
})
status, body = upload(manager, sr_job, "sr.xlsx", sr_xlsx)
rows = staging_rows(sr_job)
sr_statuses = {r["key"]: (r["status"], r["candidate"]) for r in rows}
sr_m2_id = next((r["id"] for r in rows if r["key"] == f"U-{TAG}-S1"), -1)
check("F-B2-1: M2 row with source state columns records W-STATUS-REF "
      "and is HELD, non-candidate",
      "W-STATUS-REF" in error_codes(sr_job, sr_m2_id)
      and sr_statuses[f"U-{TAG}-S1"] == ("HELD", "0"),
      f"{sr_statuses} {error_codes(sr_job, sr_m2_id)}")
check("F-B2-1: sibling M1/M3 rows of the W-STATUS-REF job stay "
      "candidates",
      sr_statuses[f"K-{TAG}-S1"][1] == "1"
      and sr_statuses[f"P-{TAG}-S1"][1] == "1",
      f"{sr_statuses}")
sr_raw = sql1("SELECT raw_payload FROM import_staging_rows "
              f"WHERE id={sr_m2_id}")
check("M2: source state columns are preserved in raw_payload only",
      "管理中" in sr_raw and "入居中" in sr_raw, sr_raw[:120])
walk_to_approved(sr_job)
status, body = execute(sr_job)
sr_building = sql1("SELECT COUNT(*) FROM buildings "
                   f"WHERE building_code='B-{TAG}-S1'")
sr_party = sql1("SELECT COUNT(*) FROM parties "
                f"WHERE party_code='PT-{TAG}-S1'")
sr_unit = sql1("SELECT COUNT(*) FROM units u JOIN buildings b "
               "ON b.id=u.building_id "
               f"WHERE b.building_code='B-{TAG}-S1' "
               "AND u.unit_number='301'")
sr_root = sql1("SELECT COUNT(*) FROM master_source_registry "
               f"WHERE job_id={sr_job} AND source_identity_key="
               f"'{SYSTEM}:{NS}:UNIT:U-{TAG}-S1'")
check("F-B2-1: the job posts its candidate rows but the HELD M2 row "
      "creates no unit and no registry root",
      status == 200 and job_status(sr_job) == "POSTED"
      and sr_building == "1" and sr_party == "1"
      and sr_unit == "0" and sr_root == "0",
      f"{status} building={sr_building} party={sr_party} "
      f"unit={sr_unit} root={sr_root}")

sr2_job = mk_job()
sr2_xlsx = make_xlsx({
    "M1": [M1_HEADER, m1_row(f"K-{TAG}-S2", f"B-{TAG}-S2",
                             name="状態物件乙",
                             address="名古屋市中川区3-3")],
    "M3": [M3_HEADER, m3_row(f"P-{TAG}-S2", f"PT-{TAG}-S2",
                             name="状態二郎", phone="090-7777-8888",
                             email="s2@example.com")],
    "M2": [M2_HEADER,
           m2_row(f"U-{TAG}-S2", f"K-{TAG}-S2", "301", f"P-{TAG}-S2")],
})
status, body = upload(manager, sr2_job, "sr2.xlsx", sr2_xlsx)
rows = staging_rows(sr2_job)
sr2_statuses = {r["key"]: (r["status"], r["candidate"]) for r in rows}
sr2_m2_id = next((r["id"] for r in rows if r["key"] == f"U-{TAG}-S2"),
                 -1)
check("F-B2-1 positive control: the identical M2 row without state "
      "columns has no W-STATUS-REF and stays candidate",
      "W-STATUS-REF" not in error_codes(sr2_job, sr2_m2_id)
      and sr2_statuses[f"U-{TAG}-S2"][1] == "1",
      f"{sr2_statuses} {error_codes(sr2_job, sr2_m2_id)}")
walk_to_approved(sr2_job)
status, body = execute(sr2_job)
sr2_unit = sql1("SELECT CONCAT(u.management_status, '|', "
                "u.occupancy_status) FROM units u JOIN buildings b "
                "ON b.id=u.building_id "
                f"WHERE b.building_code='B-{TAG}-S2' "
                "AND u.unit_number='301'")
check("F-B2-1 positive control: the state-free M2 row posts its unit "
      "with initial statuses (MANAGED|VACANT)",
      status == 200 and job_status(sr2_job) == "POSTED"
      and sr2_unit == "MANAGED|VACANT",
      f"{status} {sr2_unit}")

# M4 fraction reduction on posting (2/4 -> 1/2) with a complete set.
red_job = mk_job()
red_xlsx = make_xlsx({
    "M1": [M1_HEADER, m1_row(f"K-{TAG}-R1", f"B-{TAG}-R1")],
    "M3": [M3_HEADER, m3_row(f"P-{TAG}-R1", f"PT-{TAG}-R1"),
           m3_row(f"P-{TAG}-R2", f"PT-{TAG}-R2", name="約分二郎",
                  phone="090-5555-6666", email="c@example.com")],
    "M2": [M2_HEADER, m2_row(f"U-{TAG}-R1", f"K-{TAG}-R1", "201",
                             f"P-{TAG}-R1")],
    "M4": [M4_HEADER,
           m4_row(f"S-{TAG}-R1", f"U-{TAG}-R1", f"P-{TAG}-R1", 2, 4,
                  "2026-04-01"),
           m4_row(f"S-{TAG}-R2", f"U-{TAG}-R1", f"P-{TAG}-R2", 2, 4,
                  "2026-04-01")],
})
upload(manager, red_job, "red.xlsx", red_xlsx)
walk_to_approved(red_job)
status, body = execute(red_job)
fractions = sql1(
    "SELECT GROUP_CONCAT(CONCAT(s.share_numerator, '/', "
    "s.share_denominator) ORDER BY s.id) FROM ownership_shares s "
    "JOIN units u ON u.id=s.unit_id JOIN buildings b "
    f"ON b.id=u.building_id WHERE b.building_code='B-{TAG}-R1'")
check("M4: fractions are reduced on posting (2/4 -> 1/2)",
      status == 200 and fractions == "1/2,1/2",
      f"{status} {fractions}")

# =====================================================================
# M4 merged-set validation
# =====================================================================
# Overlap: same unit + party, intersecting periods.
ovl_job = mk_job()
status, body = upload(manager, ovl_job, "ovl.csv",
                      make_csv(M4_HEADER, [
                          m4_row(f"S-{TAG}-O1", f"U-{TAG}-OX",
                                 f"P-{TAG}-OX", 1, 1, "2026-04-01",
                                 "2026-09-30"),
                          m4_row(f"S-{TAG}-O2", f"U-{TAG}-OX",
                                 f"P-{TAG}-OX", 1, 1, "2026-06-01",
                                 "2027-03-31"),
                      ]), manifest=manifest_for("M4"))
rows = staging_rows(ovl_job)
statuses = {r["key"]: r["status"] for r in rows}
check("M4: overlapping periods for the same unit+party -> REJECTED",
      statuses.get(f"S-{TAG}-O1") == "REJECTED"
      and statuses.get(f"S-{TAG}-O2") == "REJECTED"
      and "E-VALUE" in error_codes(ovl_job), f"{statuses}")

# Incomplete composition on a LEGACY_SINGLE unit -> HELD.
inc_job = mk_job()
status, body = upload(manager, inc_job, "inc.csv",
                      make_csv(M4_HEADER, [
                          m4_row(f"S-{TAG}-H1", f"U-{TAG}-HX",
                                 f"P-{TAG}-HX", 1, 2, "2026-04-01"),
                      ]), manifest=manifest_for("M4"))
rows = staging_rows(inc_job)
check("M4: partial composition on a share-less unit -> HELD "
      "(sum validation deferred)",
      rows and rows[0]["status"] == "HELD"
      and rows[0]["candidate"] == "0", f"{rows}")

# SQL fixture: an EXPLICIT unit with a complete share set.
sql1("INSERT INTO buildings (tenant_id, building_code, building_name, "
     "address, building_type, status) VALUES "
     f"(1, 'B-{TAG}-G', '闸门物件', '名古屋市中川区5-5', 'APARTMENT', "
     "'ACTIVE')")
G_BID = sql1(f"SELECT id FROM buildings WHERE building_code='B-{TAG}-G'")
sql1("INSERT INTO parties (tenant_id, party_code, party_type, "
     "display_name, status) VALUES "
     f"(1, 'PT-{TAG}-G1', 'INDIVIDUAL', '闸门一郎', 'ACTIVE'), "
     f"(1, 'PT-{TAG}-G2', 'INDIVIDUAL', '闸门二郎', 'ACTIVE')")
G_P1 = sql1(f"SELECT id FROM parties WHERE party_code='PT-{TAG}-G1'")
G_P2 = sql1(f"SELECT id FROM parties WHERE party_code='PT-{TAG}-G2'")
sql1("INSERT INTO units (tenant_id, building_id, unit_number, "
     "owner_party_id, advertised_rent, advertised_common_fee, "
     "management_status, occupancy_status, share_mode) VALUES "
     f"(1, {G_BID}, '301', {G_P1}, 90000, 0, 'MANAGED', 'VACANT', "
     "'LEGACY_SINGLE')")
G_UNIT = sql1(f"SELECT id FROM units WHERE building_id={G_BID} "
              "AND unit_number='301'")
sql1("INSERT INTO ownership_shares (tenant_id, unit_id, party_id, "
     "share_numerator, share_denominator, valid_from, valid_to, "
     "acquisition_reason) VALUES "
     f"(1, {G_UNIT}, {G_P1}, 1, 1, '2026-01-01', NULL, 'INITIAL')")
sql1(f"UPDATE units SET share_mode='EXPLICIT' WHERE id={G_UNIT}")
NATIVE_UNIT_G = f"SUMAIBOARD:NATIVE:UNIT:B-{TAG}-G:301"
NATIVE_P2 = f"SUMAIBOARD:NATIVE:PARTY:PT-{TAG}-G2"

# Segment sum > 1 against the EXPLICIT unit -> REJECTED at validation.
over_job = mk_job()
status, body = upload(manager, over_job, "over.csv",
                      make_csv(M4_HEADER, [
                          m4_row(f"S-{TAG}-V1", NATIVE_UNIT_G, NATIVE_P2,
                                 1, 2, "2026-06-01"),
                      ]), manifest=manifest_for("M4"))
rows = staging_rows(over_job)
check("M4: merged segment sum != 1 on an EXPLICIT unit -> REJECTED",
      rows and rows[0]["status"] == "REJECTED"
      and "E-VALUE" in error_codes(over_job, rows[0]["id"]),
      f"{rows} {error_codes(over_job)}")

# W-MIRROR: M2 owner column disagrees with the share derivation.
mir_job = mk_job()
mir_xlsx = make_xlsx({
    "M1": [M1_HEADER, m1_row(f"K-{TAG}-M1", f"B-{TAG}-M1")],
    "M3": [M3_HEADER, m3_row(f"P-{TAG}-M1", f"PT-{TAG}-M1"),
           m3_row(f"P-{TAG}-M2", f"PT-{TAG}-M2", name="镜像二郎",
                  phone="090-7777-8888", email="d@example.com")],
    "M2": [M2_HEADER, m2_row(f"U-{TAG}-M1", f"K-{TAG}-M1", "401",
                             f"P-{TAG}-M2")],
    "M4": [M4_HEADER,
           m4_row(f"S-{TAG}-M1", f"U-{TAG}-M1", f"P-{TAG}-M1", 2, 3,
                  "2026-04-01"),
           m4_row(f"S-{TAG}-M2", f"U-{TAG}-M1", f"P-{TAG}-M2", 1, 3,
                  "2026-04-01")],
})
upload(manager, mir_job, "mir.xlsx", mir_xlsx)
rows = staging_rows(mir_job)
unit_row = next((r for r in rows if r["key"] == f"U-{TAG}-M1"), {"id": -1, "candidate": ""})
check("M4/M2: owner column disagreeing with the share derivation -> "
      "W-MIRROR and the unit row is held",
      "W-MIRROR" in error_codes(mir_job, unit_row["id"])
      and unit_row["candidate"] == "0",
      f"{unit_row} {error_codes(mir_job, unit_row['id'])}")

# Posting-transaction revalidation: job B was validated while the
# unit had no shares; job A then posts a full share; job B's posting
# must now fail and roll back.
sql1("INSERT INTO units (tenant_id, building_id, unit_number, "
     "owner_party_id, advertised_rent, advertised_common_fee, "
     "management_status, occupancy_status, share_mode) VALUES "
     f"(1, {G_BID}, '302', {G_P1}, 90000, 0, 'MANAGED', 'VACANT', "
     "'LEGACY_SINGLE')")
RV_UNIT = sql1(f"SELECT id FROM units WHERE building_id={G_BID} "
               "AND unit_number='302'")
NATIVE_RV = f"SUMAIBOARD:NATIVE:UNIT:B-{TAG}-G:302"
NATIVE_P1 = f"SUMAIBOARD:NATIVE:PARTY:PT-{TAG}-G1"
job_b = mk_job()
upload(manager, job_b, "rvb.csv",
       make_csv(M4_HEADER, [
           m4_row(f"S-{TAG}-RB1", NATIVE_RV, NATIVE_P1, 1, 2,
                  "2026-04-01"),
           m4_row(f"S-{TAG}-RB2", NATIVE_RV, NATIVE_P2, 1, 2,
                  "2026-04-01"),
       ]), manifest=manifest_for("M4"))
walk_to_approved(job_b)
job_a = mk_job()
upload(manager, job_a, "rva.csv",
       make_csv(M4_HEADER, [
           m4_row(f"S-{TAG}-RA1", NATIVE_RV, NATIVE_P1, 1, 1,
                  "2026-04-01"),
       ]), manifest=manifest_for("M4"))
walk_to_approved(job_a)
status, body = execute(job_a)
check("M4: first posting for the unit succeeds (job A)",
      status == 200 and job_status(job_a) == "POSTED",
      f"{status} {body}")
status, body = execute(job_b)
shares_after = sql1("SELECT COUNT(*) FROM ownership_shares "
                    f"WHERE unit_id={RV_UNIT}")
check("M4: posting-transaction revalidation refuses the now-broken "
      "merged set (POST_FAILED, nothing extra posted)",
      status == 409 and job_status(job_b) == "POST_FAILED"
      and shares_after == "1",
      f"{status} {body} shares={shares_after}")

# =====================================================================
# Share gate (spec 5.3, IM-E06)
# =====================================================================
sql1("INSERT INTO units (tenant_id, building_id, unit_number, "
     "owner_party_id, advertised_rent, advertised_common_fee, "
     "management_status, occupancy_status, share_mode) VALUES "
     f"(1, {G_BID}, '303', {G_P1}, 90000, 0, 'MANAGED', 'VACANT', "
     "'EXPLICIT')")
GATE_UNIT = sql1(f"SELECT id FROM units WHERE building_id={G_BID} "
                 "AND unit_number='303'")
sql1("INSERT INTO ownership_shares (tenant_id, unit_id, party_id, "
     "share_numerator, share_denominator, valid_from, valid_to, "
     "acquisition_reason) VALUES "
     f"(1, {GATE_UNIT}, {G_P1}, 1, 1, '2026-11-01', '2026-11-10', "
     "'INITIAL'), "
     f"(1, {GATE_UNIT}, {G_P1}, 1, 2, '2026-11-10', '2026-11-21', "
     "'PURCHASE'), "
     f"(1, {GATE_UNIT}, {G_P2}, 1, 2, '2026-11-10', '2026-11-21', "
     "'PURCHASE'), "
     f"(1, {GATE_UNIT}, {G_P1}, 1, 1, '2026-11-21', NULL, 'PURCHASE')")


def evaluate(unit_id, start, end):
    payload = {"unit_id": unit_id, "start_date": start}
    if end is not None:
        payload["end_date"] = end
    return manager.call("POST", f"{G106}/share-gate/evaluate", payload)


status, body = evaluate(int(GATE_UNIT), "2026-11-01", "2026-11-30")
violations = body.get("violations") or []
hit = next((v for v in violations
            if v.get("from") == "2026-11-10"
            and v.get("to") == "2026-11-20"), None)
check("gate IM-E06: a contract period covering a finished shared "
      "interval is refused with that interval listed",
      status == 200 and body.get("allowed") is False and hit is not None
      and sorted(hit.get("party_ids") or []) == sorted(
          [int(G_P1), int(G_P2)]),
      f"{status} {body}")
status, body = evaluate(int(GATE_UNIT), "2026-11-21", "2026-11-30")
check("gate: a period without sharing is allowed",
      status == 200 and body.get("allowed") is True
      and body.get("violations") == [], f"{status} {body}")
status, body = evaluate(int(GATE_UNIT), "2026-11-15", None)
check("gate: open-ended period (end NULL) still catches the shared "
      "interval", status == 200 and body.get("allowed") is False
      and len(body.get("violations") or []) >= 1, f"{status} {body}")
status, body = evaluate(int(GATE_UNIT), "2026-10-01", "2027-03-31")
check("gate: the evaluated range is the whole contract period "
      "(never truncated by a plan period)",
      status == 200 and body.get("allowed") is False
      and any(v.get("from") == "2026-11-10"
              for v in body.get("violations") or []),
      f"{status} {body}")

# =====================================================================
# Round-trip identity (spec 3.5)
# =====================================================================
rt_job = mk_job()
rt_csv = make_csv(M1_HEADER, [m1_row(f"K-{TAG}-RT", f"B-{TAG}-RT",
                                     name="往返物件",
                                     address="名古屋市中川区7-7")])
status, body = upload(manager, rt_job, "rt.csv", rt_csv,
                      manifest=manifest_for("M1"))
walk_to_approved(rt_job)
status, body = execute(rt_job)
buildings_before = sql1("SELECT COUNT(*) FROM buildings "
                        f"WHERE building_code='B-{TAG}-RT'")
roots_before = sql1("SELECT COUNT(*) FROM master_source_registry "
                    f"WHERE job_id={rt_job}")

rt2_job = mk_job()
status, body = upload(manager, rt2_job, "rt.csv", rt_csv,
                      manifest=manifest_for("M1"))
check("round-trip: re-uploading the identical file returns the "
      "existing job reference instead of a new parse",
      status == 200 and body.get("duplicate") is True
      and body.get("existing_job_id") == rt_job, f"{status} {body}")

# Same source key + same payload through a different file (xlsx):
# posting is idempotent, no second entity / root.
rt3_job = mk_job()
rt_xlsx = make_xlsx({"M1": [M1_HEADER,
                            m1_row(f"K-{TAG}-RT", f"B-{TAG}-RT",
                                   name="往返物件",
                                   address="名古屋市中川区7-7")]})
status, body = upload(manager, rt3_job, "rt.xlsx", rt_xlsx)
walk_to_approved(rt3_job)
status, body = execute(rt3_job)
receipt3 = sql1("SELECT CONCAT(registered_count, '|', "
                f"idempotent_count) FROM posting_receipts "
                f"WHERE job_id={rt3_job}")
buildings_after = sql1("SELECT COUNT(*) FROM buildings "
                       f"WHERE building_code='B-{TAG}-RT'")
roots_total = sql1(
    "SELECT COUNT(*) FROM master_source_registry WHERE "
    f"source_identity_key LIKE '%:{f'K-{TAG}-RT'}'")
check("round-trip: same source key + same payload in a new job is "
      "idempotent (no second entity, no second root)",
      status == 200 and receipt3 == "0|1"
      and buildings_after == buildings_before == "1"
      and roots_total == "1",
      f"{status} receipt={receipt3} buildings={buildings_after} "
      f"roots={roots_total}")

# Native identity key: a row whose source key is the native key of an
# existing entity resolves to that entity and registers the root on
# first reference.
nat_job = mk_job()
nat_key = f"SUMAIBOARD:NATIVE:BUILDING:B-{TAG}-RT"
status, body = upload(manager, nat_job, "nat.csv",
                      make_csv(M1_HEADER,
                               [m1_row(nat_key, f"B-{TAG}-RT",
                                       name="往返物件",
                                       address="名古屋市中川区7-7")]),
                      manifest=manifest_for("M1"))
walk_to_approved(nat_job)
status, body = execute(nat_job)
nat_root = sql1("SELECT COUNT(*) FROM master_source_registry WHERE "
                f"source_identity_key='{esc(nat_key)}'")
buildings_final = sql1("SELECT COUNT(*) FROM buildings "
                       f"WHERE building_code='B-{TAG}-RT'")
check("round-trip: native identity key resolves to the existing "
      "entity and registers its root on first reference",
      status == 200 and nat_root == "1" and buildings_final == "1",
      f"{status} root={nat_root} buildings={buildings_final}")

# Warning rows are not posted: the heuristic-held row from earlier
# stays unposted while a valid sibling posts.
mix_job = mk_job()
status, body = upload(manager, mix_job, "mix.csv",
                      make_csv(M1_HEADER, [
                          m1_row(f"K-{TAG}-MX1", f"B-{TAG}-MX1",
                                 name="既存物件",
                                 address="名古屋市中川区9-9"),
                          m1_row(f"K-{TAG}-MX2", f"B-{TAG}-MX2",
                                 name="混合物件"),
                      ]), manifest=manifest_for("M1"))
walk_to_approved(mix_job)
status, body = execute(mix_job)
mix_roots = sql1("SELECT COUNT(*) FROM master_source_registry "
                 f"WHERE job_id={mix_job}")
mix_building = sql1("SELECT COUNT(*) FROM buildings "
                    f"WHERE building_code IN ('B-{TAG}-MX1', "
                    f"'B-{TAG}-MX2')")
check("posting: warning-held rows are not posted; valid siblings are",
      status == 200 and mix_roots == "1" and mix_building == "1",
      f"{status} roots={mix_roots} buildings={mix_building}")

print(f"SUMMARY pass={h.PASS_COUNT} fail={len(h.FAILURES)}")
if h.FAILURES:
    print("FAILURES: " + ", ".join(h.FAILURES))
    sys.exit(1)
