"""G1-07 FIX-C live suite: parking entities (F-X2-4).

Frozen spec basis (G1-07 spec 3.2 / M-014-R4 (4) / M-015):
- parking lots P-01..P-38; P-01..P-20 belong to B-01, P-21..P-38 to B-02
- lot rent is uniformly JPY 8,000 / month
- contracted lots are the 31 lots P-01..P-31; contract ids PK-001..PK-031
  are assigned in lot-number order (PK-00n <-> P-0n / P-n)
- the entities are MASTER-track objects (M-015): landed through the
  regular onboarding import path (plan -> job -> xlsx upload -> validate
  -> approve -> execute-posting) with source-identity registration in
  master_source_registry (G1-06 spec 2.5); re-import must be idempotent
  (no second root).

Spec gap (disclosed in the FIX-C review package): the X1 fixture
generator fixes NO counterparty assignment rule for PK-001..031 (its
parking contracts carry only contract_id / lot_id / rent). This suite
therefore assigns counterparties deterministically on the test side --
party PT-00n to contract PK-00n -- following the existing LEASE pattern
(contract = unit/lot + party + period + monthly amount). The product
design invents no new concept: a parking contract references an
existing party row, exactly as a lease references its tenant party.

Negative forms (within the scope the spec and existing patterns fix):
- duplicate lot (same lot_code in one job, and against a landed entity)
- contract referencing a nonexistent lot / nonexistent party (HELD,
  W-REF-UNRESOLVED, never landed)
- lot referencing a nonexistent building (HELD, never landed)
- second ACTIVE contract on an already-contracted lot (E-DUP-BIZKEY,
  in-job and against the DB)
- re-import of a landed lot key with a diverging payload (E-DUP-ROOT,
  POST_FAILED, original untouched)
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
SYSTEM = f"FC-{TAG}"
NS = f"NS-{TAG}"
TEMPLATE_CODE = f"STD-{TAG}"
CUTOFF = "2026-03-31"
FIRST_OPEN = "2026-04-01"

DICTIONARY = {
    "building_type": {"APARTMENT": "マンション", "HOUSE": "戸建",
                      "OFFICE": "事務所"},
    "structure_type": {"RC": "RC造", "WOOD": "木造", "STEEL": "鉄骨造"},
    "party_type": {"INDIVIDUAL": "個人", "CORPORATION": "法人"},
    "layout_type": {"1K": "1K", "1LDK": "1LDK", "2LDK": "2LDK"},
    "acquisition_reason": {"INITIAL": "期初", "PURCHASE": "購入",
                           "INHERITANCE": "相続"},
}
SHEET_KINDS = {"M1": "BUILDING", "M3": "PARTY", "M7": "PARKING_LOT",
               "M8": "PARKING_CONTRACT"}

M1_H = ["物件キー", "物件コード", "物件名", "郵便番号", "住所",
        "建物種別", "構造", "建築年月", "階数", "管理開始日",
        "営業所コード", "備考"]
M3_H = ["当事者キー", "当事者コード", "区分", "氏名／法人名",
        "フリガナ", "郵便番号", "住所", "電話", "メール", "担当者名",
        "代表者名", "登録番号", "送金先口座名義", "送金先参照", "備考"]
M7_H = ["区画キー", "区画コード", "物件キー", "区画賃料", "状態", "備考"]
M8_H = ["駐車契約キー", "契約コード", "区画キー", "当事者キー",
        "開始日", "終了日", "区画賃料", "状態", "備考"]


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


def row(headers, **values):
    return [values.get(header) if values.get(header) is not None else ""
            for header in headers]


# -- shared fixtures ------------------------------------------------------
exec_c.call("POST", f"{G106}/source-namespaces", {
    "source_system": SYSTEM, "name": NS,
    "description": "fixc fixture namespace"})
manager.call("POST", f"{G106}/templates", {
    "template_code": TEMPLATE_CODE, "template_version": 1,
    "sheet_kinds": SHEET_KINDS, "dictionary": DICTIONARY,
    "description": "fixc fixture template"})

PARTY_KEYS = [f"PT-{i:03d}" for i in range(1, 32)]
LOT_KEYS = [f"P-{i:02d}" for i in range(1, 39)]
CONTRACT_KEYS = [f"PK-{i:03d}" for i in range(1, 32)]


def mk_plan():
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": f"PLFC-{TAG}", "customer_name": "FIXC Fixture KK",
        "cutoff_date": CUTOFF, "first_open_month": FIRST_OPEN,
        "required_scopes": {
            "BUILDING": {"status": "REQUIRED",
                         "identity_keys": ["B-01", "B-02"]},
            "PARTY": {"status": "REQUIRED", "identity_keys": PARTY_KEYS},
            "PARKING_LOT": {"status": "REQUIRED",
                            "identity_keys": LOT_KEYS},
            "PARKING_CONTRACT": {"status": "REQUIRED",
                                 "identity_keys": CONTRACT_KEYS}}})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


PLAN_ID = mk_plan()


def mk_job():
    code = f"FC-{uuid.uuid4().hex[:8]}"
    status, body = manager.call("POST", f"{G106}/jobs", {
        "job_code": code, "plan_id": PLAN_ID, "track": "MASTER",
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "fixc fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
        "cutoff_date": CUTOFF, "first_open_month": FIRST_OPEN})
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


def upload(client, job_id, filename, content):
    boundary = "----fc" + uuid.uuid4().hex
    body = (f"--{boundary}\r\n".encode()
            + f'Content-Disposition: form-data; name="file"; '
              f'filename="{filename}"\r\n'.encode()
            + b"Content-Type: application/octet-stream\r\n\r\n"
            + content + b"\r\n"
            + f"--{boundary}--\r\n".encode())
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


def make_xlsx(sheets):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "__meta"
    ws.append(["template_code", TEMPLATE_CODE])
    ws.append(["template_version", "1"])
    for kind, rows in sheets.items():
        sheet = wb.create_sheet(kind)
        for r in rows:
            sheet.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def row_flag(job_id, key):
    return sql1(
        "SELECT CONCAT(row_status, ':', candidate_flag) "
        "FROM import_staging_rows WHERE job_id={} "
        "AND source_record_key='{}'".format(job_id, esc(key)))


def errors_of(job_id, key=None):
    where = f"WHERE job_id={job_id}"
    if key is not None:
        where += (" AND staging_row_id IN (SELECT id FROM "
                  "import_staging_rows WHERE job_id={} AND "
                  "source_record_key='{}')".format(job_id, esc(key)))
    return sql1("SELECT GROUP_CONCAT(error_code) FROM import_errors "
                + where)


def lot_count():
    return _int(sql1("SELECT COUNT(*) FROM parking_lots "
                     "WHERE tenant_id=1"))


def contract_count():
    return _int(sql1("SELECT COUNT(*) FROM parking_contracts "
                     "WHERE tenant_id=1"))


def building_row(code, name):
    return row(M1_H, **{"物件キー": code, "物件コード": code,
                        "物件名": name, "住所": "名古屋市中川区1-1",
                        "建物種別": "APARTMENT", "構造": "RC",
                        "管理開始日": "2026-04-01"})


def party_row(i):
    key = f"PT-{i:03d}"
    return row(M3_H, **{"当事者キー": key, "当事者コード": key,
                        "区分": "INDIVIDUAL",
                        "氏名／法人名": f"駐車契約者{i:02d}",
                        "フリガナ": f"チュウシャケイヤクシャ{i:02d}"})


def lot_row(i, rent=8000, building=None, key=None, code=None):
    code = code or f"P-{i:02d}"
    building = building or ("B-01" if i <= 20 else "B-02")
    return row(M7_H, **{"区画キー": key or code, "区画コード": code,
                        "物件キー": building, "区画賃料": rent,
                        "状態": "ACTIVE"})


def contract_row(i, lot=None, tenant=None, rent=8000, key=None,
                 code=None):
    code = code or f"PK-{i:03d}"
    lot = lot or f"P-{i:02d}"
    tenant = tenant or f"PT-{i:03d}"
    return row(M8_H, **{"駐車契約キー": key or code, "契約コード": code,
                        "区画キー": lot, "当事者キー": tenant,
                        "開始日": "2026-04-01", "区画賃料": rent,
                        "状態": "ACTIVE"})


def master_job(sheets):
    job_id = mk_job()
    upload(manager, job_id, "import.xlsx", make_xlsx(sheets))
    walk_to_approved(job_id)
    return job_id


# ==========================================================================
# S: schema / migration 36
# ==========================================================================
table_total = _int(sql1(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"))
parking_tables = _int(sql1(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
    "('parking_lots','parking_contracts')"))
check("FIXC-S01 schema: parking_lots + parking_contracts exist and the "
      "table total is 261 (baseline 259 + 2)",
      parking_tables == 2 and table_total == 261,
      f"parking_tables={parking_tables} total={table_total}")
mig36 = sql1("SELECT version FROM rental_schema_migrations "
             "WHERE version=36")
check("FIXC-S02 schema: migration 36 is recorded as applied",
      mig36 == "36", f"mig36={mig36!r}")

# ==========================================================================
# POS: the full opening set lands through the MASTER track, staged the
# way the product's own import convention stages reference-bearing rows
# (X2 executor precedent: master1 = buildings/parties/units/shares,
# master2 = contracts/leases -- a LEASE row whose unit arrives only in
# the same job is HELD at validation, so contracts are imported in a
# later job than their targets; PARKING_CONTRACT follows the LEASE
# pattern, PARKING_LOT lots are imported after their buildings).
# ==========================================================================
def staged_opening():
    job_b = master_job({
        "M1": [M1_H, building_row("B-01", "さくら荘B-01"),
               building_row("B-02", "さくら荘B-02")],
        "M3": [M3_H] + [party_row(i) for i in range(1, 32)],
    })
    st_b, _b = execute(job_b)
    job_l = master_job({
        "M7": [M7_H] + [lot_row(i) for i in range(1, 39)],
    })
    st_l, _l = execute(job_l)
    job_c = master_job({
        "M8": [M8_H] + [contract_row(i) for i in range(1, 32)],
    })
    st_c, body_c = execute(job_c)
    return (job_b, st_b, job_l, st_l, job_c, st_c, body_c)


job_pos_b, st_pos_b, job_pos, st_pos_l, job_pos_c, st, body = \
    staged_opening()
check("FIXC-P01 POS: staged MASTER jobs (buildings+parties, then lots, "
      "then contracts) all post completely (POSTED)",
      st_pos_b == 200 and job_status(job_pos_b) == "POSTED"
      and st_pos_l == 200 and job_status(job_pos) == "POSTED"
      and st == 200 and job_status(job_pos_c) == "POSTED",
      f"b={st_pos_b}/{job_status(job_pos_b)} "
      f"l={st_pos_l}/{job_status(job_pos)} "
      f"c={st}/{job_status(job_pos_c)} {detail_of(body)}")
check("FIXC-P02 POS: 38 parking lots landed", lot_count() == 38,
      f"lots={lot_count()}")
per_building = sql1(
    "SELECT CONCAT(b.building_code, '=', COUNT(*)) FROM parking_lots pl "
    "JOIN buildings b ON b.tenant_id=pl.tenant_id AND b.id=pl.building_id "
    "WHERE pl.tenant_id=1 GROUP BY b.building_code "
    "ORDER BY b.building_code")
check("FIXC-P03 POS: lot attribution is B-01=20 / B-02=18 "
      "(P-01..P-20 -> B-01, P-21..P-38 -> B-02)",
      per_building == "B-01=20\nB-02=18", f"{per_building!r}")
rent_ok = _int(sql1(
    "SELECT COUNT(*) FROM parking_lots WHERE tenant_id=1 "
    "AND monthly_rent=8000"))
check("FIXC-P04 POS: every lot rent is JPY 8,000/month",
      rent_ok == 38, f"rent8000={rent_ok}")
check("FIXC-P05 POS: 31 parking contracts landed",
      contract_count() == 31, f"contracts={contract_count()}")
pairs = sql1(
    "SELECT CONCAT(pc.contract_code, '<->', pl.lot_code) "
    "FROM parking_contracts pc JOIN parking_lots pl "
    "ON pl.tenant_id=pc.tenant_id AND pl.id=pc.parking_lot_id "
    "WHERE pc.tenant_id=1 ORDER BY pc.contract_code")
expected_pairs = "\n".join(
    f"PK-{i:03d}<->P-{i:02d}" for i in range(1, 32))
check("FIXC-P06 POS: contract<->lot correspondence is PK-00n <-> P-0n "
      "for all 31 contracts", pairs == expected_pairs,
      f"pairs_head={pairs[:120]!r}")
contract_facts = sql1(
    "SELECT CONCAT(COUNT(*), '/', SUM(monthly_rent=8000), '/', "
    "SUM(tenant_party_id IS NOT NULL), '/', SUM(status='ACTIVE')) "
    "FROM parking_contracts WHERE tenant_id=1")
check("FIXC-P07 POS: all 31 contracts carry rent 8,000, a counterparty "
      "party and ACTIVE status", contract_facts == "31/31/31/31",
      f"{contract_facts!r}")
roots = _int(sql1(
    "SELECT COUNT(*) FROM master_source_registry WHERE tenant_id=1 "
    f"AND job_id IN ({job_pos},{job_pos_c}) AND target_entity_type IN "
    "('PARKING_LOT','PARKING_CONTRACT')"))
check("FIXC-P08 POS: source-identity roots registered for all 69 "
      "parking entities (38 lots + 31 contracts)", roots == 69,
      f"roots={roots}")
root_lot = sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    f"AND source_identity_key='{esc(SYSTEM)}:{esc(NS)}:PARKING_LOT:P-01'")
lot_id = sql1(
    "SELECT id FROM parking_lots WHERE tenant_id=1 AND lot_code='P-01'")
st_r, body_r = manager.call(
    "GET", f"{G106}/registry/roots/{root_lot or -1}")
check("FIXC-P09 POS: registry root readback for P-01 resolves to the "
      "landed parking_lots row (native identity form)",
      st_r == 200 and isinstance(body_r, dict)
      and body_r.get("target_entity_type") == "PARKING_LOT"
      and str(body_r.get("target_entity_id")) == lot_id
      and body_r.get("source_identity_key")
      == f"{SYSTEM}:{NS}:PARKING_LOT:P-01",
      f"{st_r} {detail_of(body_r)} root={root_lot} lot={lot_id}")

# ==========================================================================
# POS-IDEM: identical re-import is idempotent (no second root).
# ==========================================================================
_ib, _isb, _il, _isl, job_idem, st, body_c2 = staged_opening()
roots_total = _int(sql1(
    "SELECT COUNT(*) FROM master_source_registry WHERE tenant_id=1 "
    "AND target_entity_type IN ('PARKING_LOT','PARKING_CONTRACT')"))
check("FIXC-P10 POS-IDEM: identical re-import posts idempotently -- "
      "still 38 lots / 31 contracts / 69 roots, no second root",
      st == 200 and job_status(job_idem) == "POSTED"
      and lot_count() == 38 and contract_count() == 31
      and roots_total == 69,
      f"{st} status={job_status(job_idem)} lots={lot_count()} "
      f"contracts={contract_count()} roots={roots_total}")

# ==========================================================================
# NEG-DUP-EXISTING: a lot_code that already landed is refused at
# validation when it arrives under a new source key (E-DUP-BIZKEY).
# ==========================================================================
job_dup = master_job({
    "M7": [M7_H, lot_row(1, key="P-01-AGAIN", code="P-01")],
})
check("FIXC-N01 NEG: duplicate lot_code P-01 under a new source key is "
      "REJECTED with E-DUP-BIZKEY and never lands",
      row_flag(job_dup, "P-01-AGAIN").startswith("REJECTED")
      and "E-DUP-BIZKEY" in errors_of(job_dup, "P-01-AGAIN")
      and lot_count() == 38,
      f"flag={row_flag(job_dup, 'P-01-AGAIN')} "
      f"errors={errors_of(job_dup, 'P-01-AGAIN')} lots={lot_count()}")

# ==========================================================================
# NEG-DUP-INJOB: the same new lot_code twice in one job -- the second
# row is refused at validation (E-DUP-BIZKEY); the job is not executed.
# ==========================================================================
job_injob = mk_job()
upload(manager, job_injob, "import.xlsx", make_xlsx({
    "M7": [M7_H, lot_row(40, key="P-40A", code="P-40"),
           lot_row(40, key="P-40B", code="P-40")],
}))
check("FIXC-N02 NEG: second in-job row with lot_code P-40 is REJECTED "
      "with E-DUP-BIZKEY (first row stays VALID)",
      row_flag(job_injob, "P-40A") == "VALID:1"
      and row_flag(job_injob, "P-40B").startswith("REJECTED")
      and "E-DUP-BIZKEY" in errors_of(job_injob, "P-40B"),
      f"A={row_flag(job_injob, 'P-40A')} B={row_flag(job_injob, 'P-40B')} "
      f"errors={errors_of(job_injob, 'P-40B')}")

# ==========================================================================
# NEG-DUP-ROOT: re-import of the landed P-01 key with a diverging
# payload is refused at posting (E-DUP-ROOT, POST_FAILED, untouched).
# ==========================================================================
job_root = master_job({
    "M7": [M7_H, lot_row(1, rent=9000)],
})
st, body = execute(job_root)
rent_p01 = _int(sql1(
    "SELECT monthly_rent FROM parking_lots WHERE tenant_id=1 "
    "AND lot_code='P-01'"))
check("FIXC-N03 NEG: diverging re-import of P-01 is refused with "
      "E-DUP-ROOT; job POST_FAILED; landed lot untouched (rent 8,000)",
      st == 409 and "E-DUP-ROOT" in detail_of(body)
      and job_status(job_root) == "POST_FAILED"
      and lot_count() == 38 and rent_p01 == 8000,
      f"{st} {detail_of(body)} status={job_status(job_root)} "
      f"rent={rent_p01}")

# ==========================================================================
# NEG-NOLOT / NEG-NOTENANT: contracts whose lot or party does not
# exist are HELD (W-REF-UNRESOLVED) and never land.
# ==========================================================================
job_nolot = master_job({
    "M8": [M8_H, contract_row(901, lot="P-99", tenant="PT-001",
                              key="PK-901", code="PK-901")],
})
st, body = execute(job_nolot)
check("FIXC-N04 NEG: contract for nonexistent lot P-99 is HELD with "
      "W-REF-UNRESOLVED and does not land",
      row_flag(job_nolot, "PK-901").startswith("HELD")
      and "W-REF-UNRESOLVED" in errors_of(job_nolot, "PK-901")
      and contract_count() == 31,
      f"flag={row_flag(job_nolot, 'PK-901')} "
      f"errors={errors_of(job_nolot, 'PK-901')} "
      f"contracts={contract_count()}")
job_notenant = master_job({
    "M8": [M8_H, contract_row(902, lot="P-32", tenant="PT-999",
                              key="PK-902", code="PK-902")],
})
st, body = execute(job_notenant)
check("FIXC-N05 NEG: contract for nonexistent party PT-999 is HELD "
      "with W-REF-UNRESOLVED and does not land",
      row_flag(job_notenant, "PK-902").startswith("HELD")
      and "W-REF-UNRESOLVED" in errors_of(job_notenant, "PK-902")
      and contract_count() == 31,
      f"flag={row_flag(job_notenant, 'PK-902')} "
      f"errors={errors_of(job_notenant, 'PK-902')} "
      f"contracts={contract_count()}")

# ==========================================================================
# NEG-NOBUILDING: a lot whose building does not exist is HELD and
# never lands.
# ==========================================================================
job_nob = master_job({
    "M7": [M7_H, lot_row(41, building="B-99", key="P-41", code="P-41")],
})
st, body = execute(job_nob)
check("FIXC-N06 NEG: lot for nonexistent building B-99 is HELD with "
      "W-REF-UNRESOLVED and does not land",
      row_flag(job_nob, "P-41").startswith("HELD")
      and "W-REF-UNRESOLVED" in errors_of(job_nob, "P-41")
      and lot_count() == 38,
      f"flag={row_flag(job_nob, 'P-41')} "
      f"errors={errors_of(job_nob, 'P-41')} lots={lot_count()}")

# ==========================================================================
# NEG-DOUBLE: a second ACTIVE contract on an already-contracted lot
# is refused. First a legitimate contract lands on the free lot P-32;
# a second one (in a later job, and in-job) is refused.
# ==========================================================================
job_first = master_job({
    "M8": [M8_H, contract_row(903, lot="P-32", tenant="PT-001",
                              key="PK-903", code="PK-903")],
})
st, body = execute(job_first)
check("FIXC-N07 NEG setup: first contract on free lot P-32 lands "
      "(contracts 31 -> 32)",
      st == 200 and job_status(job_first) == "POSTED"
      and contract_count() == 32,
      f"{st} status={job_status(job_first)} "
      f"contracts={contract_count()}")
job_second = master_job({
    "M8": [M8_H, contract_row(904, lot="P-32", tenant="PT-002",
                              key="PK-904", code="PK-904")],
})
st, body = execute(job_second)
p32 = _int(sql1(
    "SELECT COUNT(*) FROM parking_contracts pc JOIN parking_lots pl "
    "ON pl.tenant_id=pc.tenant_id AND pl.id=pc.parking_lot_id "
    "WHERE pc.tenant_id=1 AND pl.lot_code='P-32'"))
check("FIXC-N08 NEG: second ACTIVE contract on P-32 is REJECTED with "
      "E-DUP-BIZKEY; P-32 still has exactly one contract",
      row_flag(job_second, "PK-904").startswith("REJECTED")
      and "E-DUP-BIZKEY" in errors_of(job_second, "PK-904")
      and p32 == 1 and contract_count() == 32,
      f"flag={row_flag(job_second, 'PK-904')} "
      f"errors={errors_of(job_second, 'PK-904')} p32={p32}")
job_injob2 = mk_job()
upload(manager, job_injob2, "import.xlsx", make_xlsx({
    "M8": [M8_H, contract_row(905, lot="P-33", tenant="PT-001",
                              key="PK-905", code="PK-905"),
           contract_row(906, lot="P-33", tenant="PT-002",
                        key="PK-906", code="PK-906")],
}))
check("FIXC-N09 NEG: two contracts for the same lot P-33 in one job "
      "-- the second is REJECTED with E-DUP-BIZKEY",
      row_flag(job_injob2, "PK-905") == "VALID:1"
      and row_flag(job_injob2, "PK-906").startswith("REJECTED")
      and "E-DUP-BIZKEY" in errors_of(job_injob2, "PK-906"),
      f"905={row_flag(job_injob2, 'PK-905')} "
      f"906={row_flag(job_injob2, 'PK-906')} "
      f"errors={errors_of(job_injob2, 'PK-906')}")

# ==========================================================================
# NEG-REVOCATION (freeze precondition, FIX-C verdict P2): a party that is
# the counterparty (tenant_party_id) of a landed parking contract must be
# blocked at the ENTITY revocation layer with E-REVOCATION-REFERENCED,
# exactly as a lease counterparty is. Before the freeze fix the PARTY
# reference list omitted parking_contracts and this attempt passed
# through unblocked.
# ==========================================================================
root_party1 = sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    f"AND source_identity_key='{esc(SYSTEM)}:{esc(NS)}:PARTY:PT-001'")
pid_party1 = sql1(
    "SELECT id FROM parties WHERE tenant_id=1 AND party_code='PT-001'")
st_rv, body_rv = exec_c.call(
    "POST", f"{G106}/registry/roots/{root_party1 or -1}/revoke-entity",
    {"reason": "freeze regression: parking counterparty revocation"})
check("FIXC-N10 NEG-REVOCATION: ENTITY-layer revocation of a party "
      "referenced as tenant_party_id by a landed parking contract is "
      "blocked with E-REVOCATION-REFERENCED (party and root untouched)",
      st_rv in (400, 409, 422)
      and "E-REVOCATION-REFERENCED" in detail_of(body_rv)
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={pid_party1 or -1}") == "NULL"
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={root_party1 or -1}") == "ACTIVE",
      f"{st_rv} {detail_of(body_rv)} root={root_party1} party={pid_party1}")

h.finish()
