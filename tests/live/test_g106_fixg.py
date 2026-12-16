"""FIX-G live suite: export generate robustness for fields larger than
the Python csv module default field limit (131,072 bytes).

F-03 (RUN-002 finding, DEF/P2): b8_build_archive round-trips every
RETURNABLE table through csv.writer/csv.reader; a legitimate
onboarding_import_jobs.result_summary of 151,098 bytes raised
_csv.Error -> HTTP 500 and left the package stuck in GENERATING.
The RUN-002 workaround was a field-level classification exclusion;
this suite proves generation succeeds WITHOUT any exclusion for
result_summary, and that the large field survives the round trip
byte-for-byte (read back from the produced archive).

Checks:
  FIXG-01 classifications seeded+approved; result_summary NOT excluded
  FIXG-02 control package (normal-size data) generates GENERATED
  FIXG-03 fixture rows carry result_summary of >=151,098 and >=300,000
          bytes (OCTET_LENGTH measured in DB)
  FIXG-04 generate with the large fields succeeds (no 500, no stuck
          GENERATING): package GENERATED, attempt SUCCEEDED
  FIXG-05 archive readback: onboarding_import_jobs.csv parses and the
          result_summary cells equal the DB values byte-for-byte;
          manifest row_count matches the DB row count
  FIXG-06 control invariance: a second normal package still generates
          and its manifest integrity flags are all true
"""
import csv as _csv
import hashlib
import io
import json
import sys
import urllib.error
import urllib.request
import uuid
import zipfile

sys.path.insert(0, ".")
import g104harness as h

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
G106 = "/api/rental/g106"
B8B = G106

# Suite-side reader must parse the large fields it verifies; the
# product-side limit is what is under test, not this reader.
_csv.field_size_limit(64 * 1024 * 1024)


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


def pkg_field(pkg_id, field):
    return sql1(f"SELECT {field} FROM export_packages WHERE id={int(pkg_id)}")


def mk_package(code):
    status, body = finance.call(
        "POST", f"{B8B}/export-packages",
        {"package_code": code, "reason": "FIX-G large field fixture",
         "designated_downloader_id": 3})
    return body.get("id", -1) if isinstance(body, dict) else -1


def approve_package(pkg_id):
    return exec_c.call(
        "POST", f"{B8B}/export-packages/{pkg_id}/approve", {})


def generate_package(pkg_id):
    return finance.call(
        "POST", f"{B8B}/export-packages/{pkg_id}/generate", {})


def step_up_sql(user_id):
    sql1(f"""UPDATE auth_sessions SET step_up_at =
           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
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
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode()


# -- classifications: seed + bulk approve, no field exclusion ---------
status, _ = finance.call(
    "POST", f"{B8B}/export-classifications/seed", {})
status2, _ = exec_c.call(
    "POST", f"{B8B}/export-classifications/bulk-approve", {})
oij_reg = sql1(
    "SELECT CONCAT(classification, '|', COALESCE(excluded_fields,'')) "
    "FROM data_classification_registry WHERE tenant_id=1 "
    "AND table_name='onboarding_import_jobs' AND status='APPROVED' "
    "ORDER BY version DESC LIMIT 1")
check("FIXG-01 classifications approved; onboarding_import_jobs "
      "RETURNABLE and result_summary NOT excluded",
      status == 201 and status2 == 200
      and oij_reg.startswith("RETURNABLE")
      and "result_summary" not in oij_reg,
      f"seed={status} approve={status2} reg={oij_reg[:200]}")

# -- control package on normal-size data -------------------------------
pkg_ctl = mk_package(f"FIXG-{TAG}-CTL")
approve_package(pkg_ctl)
status, body = generate_package(pkg_ctl)
check("FIXG-02 control package (normal-size data) generates GENERATED",
      status == 200 and pkg_field(pkg_ctl, "status") == "GENERATED",
      f"status={status} pkg={pkg_field(pkg_ctl, 'status')} "
      f"body={str(body)[:200]}")

# -- fixture plan (onboarding_import_jobs has an FK to plans) ----------
status, body = exec_c.call("POST", f"{G106}/plans", {
    "plan_code": f"PLG-{TAG}", "customer_name": "FIX-G Fixture KK",
    "cutoff_date": "2026-03-31", "first_open_month": "2026-04-01",
    "required_scopes": {
        "BUILDING": {"status": "REQUIRED", "identity_keys": ["BLD-1"]},
        "OPENING_ACCOUNTS": {"status": "NOT_APPLICABLE",
                             "reason": "no opening balances"}}})
PLAN_ID = body.get("id", -1) if isinstance(body, dict) else -1
exec_c.call("POST", f"{G106}/plans/{PLAN_ID}/approve", {})

# -- fixture: two import-job rows with large result_summary ------------
# JSON text: {"fixg": "<pad>"} -> stored text adds one space after ':'.
# Pad lengths target OCTET_LENGTH 151,098 (the RUN-002 measured size)
# and 300,000 (beyond it). Actual sizes are measured back from the DB.
def insert_big_job(code, target_octets):
    # The value is built inside SQL with REPEAT: a literal of this size
    # cannot travel through the harness sql() argv channel (128 KiB
    # per-argument limit). JSON_OBJECT text form measures
    # target - 13 bytes of overhead ({"fixg": "<pad>"} as stored).
    pad_len = target_octets - len('{"fixg": ""}')
    sql1(
        "INSERT INTO onboarding_import_jobs "
        "(tenant_id, job_code, plan_id, track, source_system, "
        " source_namespace, source_description, template_code, "
        " template_version, status, file_set, result_summary) "
        "VALUES (1, '" + esc(code) + "', " + str(_int(PLAN_ID)) + ", "
        "'MASTER', 'FIXG', 'FIXG-NS', 'FIX-G large field fixture', "
        "'STD-FIXG', 1, 'POSTED', '{\"files\": []}', "
        "JSON_OBJECT('fixg', REPEAT('x', " + str(pad_len) + ")))")
    return sql1(
        "SELECT OCTET_LENGTH(result_summary) FROM "
        "onboarding_import_jobs WHERE tenant_id=1 AND job_code='"
        + esc(code) + "'")


size_a = _int(insert_big_job(f"FIXG-A-{TAG}", 151098))
size_b = _int(insert_big_job(f"FIXG-B-{TAG}", 300000))
check("FIXG-03 fixture rows carry result_summary >= 151,098 and "
      ">= 300,000 bytes (DB OCTET_LENGTH)",
      size_a >= 151098 and size_b >= 300000,
      f"size_a={size_a} size_b={size_b}")

# -- generate with the large fields present ----------------------------
pkg_big = mk_package(f"FIXG-{TAG}-BIG")
approve_package(pkg_big)
status, body = generate_package(pkg_big)
attempt = sql1(
    "SELECT CONCAT(status, ':', attempt_no) FROM job_executions "
    f"WHERE tenant_id=1 AND idempotency_key='export-package:{_int(pkg_big)}' "
    "ORDER BY attempt_no DESC LIMIT 1")
check("FIXG-04 generate with large result_summary succeeds without "
      "classification exclusion (GENERATED, attempt SUCCEEDED, "
      "not stuck in GENERATING)",
      status == 200 and pkg_field(pkg_big, "status") == "GENERATED"
      and attempt.startswith("SUCCEEDED"),
      f"status={status} pkg={pkg_field(pkg_big, 'status')} "
      f"attempt={attempt} body={str(body)[:200]}")

# -- archive readback: field survives byte-for-byte ---------------------
step_up_sql(3)
dl_status, raw = raw_download(finance, pkg_big)
cells = {}
manifest = {}
if dl_status == 200 and raw[:2] == b"PK":
    zf = zipfile.ZipFile(io.BytesIO(raw))
    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    text = zf.read("tables/onboarding_import_jobs.csv").decode("utf-8")
    rows = list(_csv.reader(io.StringIO(text)))
    header = rows[0]
    code_idx = header.index("job_code")
    summ_idx = header.index("result_summary")
    for row in rows[1:]:
        if row and row[code_idx].startswith("FIXG-"):
            cells[row[code_idx]] = row[summ_idx]


def db_summary(code):
    return sql1(
        "SELECT CAST(result_summary AS CHAR) FROM "
        "onboarding_import_jobs WHERE tenant_id=1 AND job_code='"
        + esc(code) + "'")


exp_a = db_summary(f"FIXG-A-{TAG}")
exp_b = db_summary(f"FIXG-B-{TAG}")
got_a = cells.get(f"FIXG-A-{TAG}", "")
got_b = cells.get(f"FIXG-B-{TAG}", "")
oij_manifest = next(
    (t for t in manifest.get("tables", [])
     if t.get("table") == "onboarding_import_jobs"), {})
db_oij_count = _int(sql1(
    "SELECT COUNT(*) FROM onboarding_import_jobs WHERE tenant_id=1"))
check("FIXG-05 archive readback: result_summary cells equal DB values "
      "byte-for-byte (sha256) and manifest row_count matches DB",
      dl_status == 200
      and hashlib.sha256(got_a.encode()).hexdigest()
      == hashlib.sha256(exp_a.encode()).hexdigest()
      and hashlib.sha256(got_b.encode()).hexdigest()
      == hashlib.sha256(exp_b.encode()).hexdigest()
      and len(got_a) >= 151098 and len(got_b) >= 300000
      and oij_manifest.get("row_count") == db_oij_count,
      f"dl={dl_status} len_a={len(got_a)}/{len(exp_a)} "
      f"len_b={len(got_b)}/{len(exp_b)} "
      f"manifest_rows={oij_manifest.get('row_count')} db={db_oij_count}")

# -- control invariance after the large-field generation ----------------
pkg_ctl2 = mk_package(f"FIXG-{TAG}-CT2")
approve_package(pkg_ctl2)
status, body = generate_package(pkg_ctl2)
integ = body.get("integrity") if isinstance(body, dict) else None
check("FIXG-06 control invariance: normal package still generates "
      "GENERATED with all integrity layers true",
      status == 200 and pkg_field(pkg_ctl2, "status") == "GENERATED"
      and isinstance(integ, dict)
      and integ.get("table_level") is True
      and integ.get("row_level") is True
      and integ.get("file_level") is True,
      f"status={status} pkg={pkg_field(pkg_ctl2, 'status')} "
      f"integrity={integ}")

h.finish()
