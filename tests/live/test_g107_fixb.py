"""G1-07 FIX-B live suite: OPENING posting atomicity (F-X2-3).

Verdict invariants (G1-07 X2 review verdict, ruling 2 / FIX-B):
1. All-or-nothing: an OPENING job that claims completeness (its plan
   declares REQUIRED scopes for OPENING categories, or the job carries
   declared_totals) and still holds a HELD / non-candidate family
   lands NOTHING -- no segment, no payment, no batch -- and stays in
   the re-enterable POST_FAILED state.
2. Pre-landing reconciliation: before any landing, the job's declared
   totals (count / amount, total and per category) are reconciled
   against ALL staging rows; a VALID-flagged row whose amount diverges
   from the declared canonical totals stops the posting itself.

Forms covered:
- POS: a fully VALID opening with declared totals lands completely.
- AMT: amount tampering (X2 injection shape: one VALID F2 row's amount
  inflated) is blocked by the totals reconciliation, zero landing.
- COUNT: count tampering (a declared row dropped from the copy) is
  blocked, zero landing.
- HELD: X2 reproduction shape -- a VALID row plus a HELD row in the
  same job (ghost contract attribution) is blocked by the
  non-candidate gate even though the declared totals match the copy,
  zero landing.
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

TAG = uuid.uuid4().hex[:8]
SYSTEM = f"FB-{TAG}"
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

F1_H = ["口座キー", "証明額", "未識別額", "証拠ファイルID", "備考"]
F2_H = ["入金キー", "入金日", "支払人名義", "金額", "保管口座キー",
        "銀行明細参照", "帰属契约キー", "証拠ファイルID", "備考"]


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
NS = f"NS-{TAG}"
exec_c.call("POST", f"{G106}/source-namespaces", {
    "source_system": SYSTEM, "name": NS,
    "description": "fixb fixture namespace"})
manager.call("POST", f"{G106}/templates", {
    "template_code": TEMPLATE_CODE, "template_version": 1,
    "sheet_kinds": SHEET_KINDS, "dictionary": DICTIONARY,
    "description": "fixb fixture template"})

JOB_CODES = {}


def mk_plan(code, acct_code, pay_keys):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "FIXB Fixture KK",
        "cutoff_date": CUTOFF, "first_open_month": FIRST_OPEN,
        "required_scopes": {
            "OPENING_BALANCE": {"status": "REQUIRED",
                                "identity_keys": [acct_code]},
            "UNALLOCATED_PAYMENT": {"status": "REQUIRED",
                                    "identity_keys": list(pay_keys)}}})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


def mk_job(plan_id, declared):
    code = f"FB-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id, "track": "OPENING",
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "fixb fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
        "cutoff_date": CUTOFF, "first_open_month": FIRST_OPEN,
        "declared_totals": declared,
    }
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


def declare(job_id):
    return manager.call(
        "POST", f"{G106}/jobs/{job_id}/completeness-declaration",
        {"declarations": [{"contract_key": "MC-1",
                           "status": "ITEMS_DECLARED"}]})


def upload(client, job_id, filename, content):
    boundary = "----fb" + uuid.uuid4().hex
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


def mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    return body.get("id", -1) if isinstance(body, dict) else -1


def f1(acct, proven):
    return row(F1_H, **{"口座キー": acct, "証明額": proven,
                        "証拠ファイルID": 1})


def f2(key, acct, amount, contract=None):
    values = {"入金キー": key, "入金日": "2026-11-15",
              "支払人名義": "不明入金", "金額": amount,
              "保管口座キー": acct, "銀行明細参照": f"BANK-{key}",
              "証拠ファイルID": 1}
    if contract:
        values["帰属契约キー"] = contract
    return row(F2_H, **values)


def landing_counts(acct_id, job_id):
    batch = sql1("SELECT id FROM migration_batches WHERE tenant_id=1 "
                 f"AND batch_code='OPN-{JOB_CODES.get(job_id, '')}'")
    return {
        "batch": batch,
        "entries": _int(sql1(
            "SELECT COUNT(*) FROM fund_ledger_entries WHERE "
            f"fund_account_id={acct_id}")),
        "segments": _int(sql1(
            "SELECT COUNT(*) FROM opening_fund_segments s JOIN "
            "fund_ledger_entries e ON e.id=s.fund_entry_id WHERE "
            f"e.fund_account_id={acct_id}")),
        "payments": _int(sql1(
            "SELECT COUNT(*) FROM payments WHERE "
            f"fund_account_id={acct_id}")),
        "items": _int(sql1(
            "SELECT COUNT(*) FROM migration_batch_items WHERE "
            f"batch_id={batch or -1}")),
        "balance": _int(sql1(
            "SELECT balance_amount FROM fund_accounts WHERE "
            f"id={acct_id}")),
    }


def row_flag(job_id, key):
    return sql1(
        "SELECT CONCAT(row_status, ':', candidate_flag) "
        "FROM import_staging_rows WHERE job_id={} "
        "AND source_record_key='{}'".format(job_id, esc(key)))


def errors_of(job_id):
    return sql1("SELECT GROUP_CONCAT(error_code) FROM import_errors "
                f"WHERE job_id={job_id}")


def opening_job(acct_code, pay_rows, declared, plan_id, f1_amount=1000000):
    job_id = mk_job(plan_id, declared)
    sheets = {"F1": [F1_H, f1(acct_code, f1_amount)], "F2": [F2_H] + pay_rows}
    upload(manager, job_id, "import.xlsx", make_xlsx(sheets))
    declare(job_id)
    walk_to_approved(job_id)
    return job_id


DECLARED = {"count": 3, "amount": 1500000,
            "counts": {"OPENING_BALANCE": 1, "UNALLOCATED_PAYMENT": 2},
            "amounts": {"OPENING_BALANCE": 1000000,
                        "UNALLOCATED_PAYMENT": 500000}}

# ==========================================================================
# POS: fully VALID opening lands completely.
# ==========================================================================
acct_pos = f"FB{TAG[:4]}-POS"
acct_pos_id = mk_account(acct_pos, "7000011")
plan_pos = mk_plan(f"PLFB-POS-{TAG}", acct_pos, ["PAY-P1", "PAY-P2"])
job_pos = opening_job(
    acct_pos,
    [f2("PAY-P1", acct_pos, 400000), f2("PAY-P2", acct_pos, 100000)],
    DECLARED, plan_pos)
st, body = execute(job_pos)
pos = landing_counts(acct_pos_id, job_pos)
check("G107B-P01 POS: fully VALID opening posts completely (POSTED, "
      "batch + entry + 2 payments)",
      st == 200 and job_status(job_pos) == "POSTED"
      and pos["batch"] != "" and pos["entries"] == 1
      and pos["payments"] == 2 and pos["items"] == 3,
      f"{st} {detail_of(body)} {pos}")
seg_sum = _int(sql1(
    "SELECT COALESCE(SUM(s.amount),0) FROM opening_fund_segments s "
    "JOIN fund_ledger_entries e ON e.id=s.fund_entry_id WHERE "
    f"e.fund_account_id={acct_pos_id} AND s.status='ACTIVE'"))
pool_sum = _int(sql1(
    "SELECT COALESCE(SUM(s.amount),0) FROM opening_fund_segments s "
    "JOIN fund_ledger_entries e ON e.id=s.fund_entry_id WHERE "
    f"e.fund_account_id={acct_pos_id} AND s.purpose='UNALLOCATED_POOL'"))
check("G107B-P02 POS: segments reconcile to the F1 root "
      "(pool 500,000 + residual 500,000 = 1,000,000)",
      seg_sum == 1000000 and pool_sum == 500000
      and pos["balance"] == 1000000,
      f"seg={seg_sum} pool={pool_sum} bal={pos['balance']}")

# ==========================================================================
# AMT: amount tampering on a VALID row (X2 injection shape).
# Declared canonical totals say PAY-A1 = 400,000; the copy carries
# 40,000,000. The row itself is VALID -- only the pre-landing totals
# reconciliation can catch it.
# ==========================================================================
acct_amt = f"FB{TAG[:4]}-AMT"
acct_amt_id = mk_account(acct_amt, "7000022")
plan_amt = mk_plan(f"PLFB-AMT-{TAG}", acct_amt, ["PAY-A1", "PAY-A2"])
declared_amt = {"count": 3, "amount": 48750000,
                "counts": {"OPENING_BALANCE": 1, "UNALLOCATED_PAYMENT": 2},
                "amounts": {"OPENING_BALANCE": 48250000,
                            "UNALLOCATED_PAYMENT": 500000}}
job_amt = opening_job(
    acct_amt,
    [f2("PAY-A1", acct_amt, 40000000), f2("PAY-A2", acct_amt, 100000)],
    declared_amt, plan_amt, f1_amount=48250000)
check("G107B-A01 AMT: tampered row is VALID-flagged before execute "
      "(detection must come from the totals reconciliation)",
      row_flag(job_amt, "PAY-A1") == "VALID:1",
      row_flag(job_amt, "PAY-A1"))
before_amt = landing_counts(acct_amt_id, job_amt)
st, body = execute(job_amt)
after_amt = landing_counts(acct_amt_id, job_amt)
check("G107B-A02 AMT: execute is refused with E-CTRL-TOTAL and the "
      "job stays re-enterable (POST_FAILED)",
      st == 409 and "E-CTRL-TOTAL" in detail_of(body)
      and job_status(job_amt) == "POST_FAILED"
      and "E-CTRL-TOTAL" in errors_of(job_amt),
      f"{st} {detail_of(body)} status={job_status(job_amt)} "
      f"errors={errors_of(job_amt)}")
check("G107B-A03 AMT: zero landing -- batch/entry/segment/payment "
      "counts and balance identical to before execute",
      after_amt == before_amt and after_amt["batch"] == ""
      and after_amt["segments"] == 0 and after_amt["payments"] == 0,
      f"before={before_amt} after={after_amt}")
st, body = transition(job_amt, "APPROVED")
check("G107B-A04 AMT: POST_FAILED job can be re-approved "
      "(re-enterable state, not a dead end)",
      st == 200 and job_status(job_amt) == "APPROVED",
      f"{st} {detail_of(body)} status={job_status(job_amt)}")

# ==========================================================================
# COUNT: count tampering -- a declared row is dropped from the copy.
# ==========================================================================
acct_cnt = f"FB{TAG[:4]}-CNT"
acct_cnt_id = mk_account(acct_cnt, "7000033")
plan_cnt = mk_plan(f"PLFB-CNT-{TAG}", acct_cnt, ["PAY-C1", "PAY-C2"])
job_cnt = opening_job(
    acct_cnt, [f2("PAY-C1", acct_cnt, 400000)], DECLARED, plan_cnt)
before_cnt = landing_counts(acct_cnt_id, job_cnt)
st, body = execute(job_cnt)
after_cnt = landing_counts(acct_cnt_id, job_cnt)
check("G107B-C01 COUNT: execute is refused (totals / identity "
      "reconciliation) and the job is POST_FAILED",
      st == 409 and job_status(job_cnt) == "POST_FAILED",
      f"{st} {detail_of(body)} status={job_status(job_cnt)}")
check("G107B-C02 COUNT: zero landing",
      after_cnt == before_cnt and after_cnt["batch"] == ""
      and after_cnt["segments"] == 0 and after_cnt["payments"] == 0,
      f"before={before_cnt} after={after_cnt}")

# ==========================================================================
# HELD: X2 reproduction shape -- VALID row + HELD row in one job.
# Declared totals match the copy exactly, so only the non-candidate
# (family completeness) gate can stop the partial landing.
# ==========================================================================
acct_hld = f"FB{TAG[:4]}-HLD"
acct_hld_id = mk_account(acct_hld, "7000044")
plan_hld = mk_plan(f"PLFB-HLD-{TAG}", acct_hld, ["PAY-H1", "PAY-H2"])
declared_hld = {"count": 3, "amount": 1500000,
                "counts": {"OPENING_BALANCE": 1,
                           "UNALLOCATED_PAYMENT": 2},
                "amounts": {"OPENING_BALANCE": 1000000,
                            "UNALLOCATED_PAYMENT": 500000}}
job_hld = opening_job(
    acct_hld,
    [f2("PAY-H1", acct_hld, 400000),
     f2("PAY-H2", acct_hld, 100000, contract="MC-GHOST")],
    declared_hld, plan_hld)
check("G107B-H01 HELD: setup reproduces the X2 shape (one VALID row, "
      "one HELD row in the same family)",
      row_flag(job_hld, "PAY-H1") == "VALID:1"
      and row_flag(job_hld, "PAY-H2").startswith("HELD"),
      f"H1={row_flag(job_hld, 'PAY-H1')} H2={row_flag(job_hld, 'PAY-H2')}")
before_hld = landing_counts(acct_hld_id, job_hld)
st, body = execute(job_hld)
after_hld = landing_counts(acct_hld_id, job_hld)
check("G107B-H02 HELD: execute is refused with "
      "E-OPENING-NONCANDIDATE and the job is POST_FAILED",
      st == 409 and "E-OPENING-NONCANDIDATE" in detail_of(body)
      and job_status(job_hld) == "POST_FAILED"
      and "E-OPENING-NONCANDIDATE" in errors_of(job_hld),
      f"{st} {detail_of(body)} status={job_status(job_hld)} "
      f"errors={errors_of(job_hld)}")
check("G107B-H03 HELD: zero landing -- the VALID row's segment / "
      "payment did NOT land ahead of the HELD row",
      after_hld == before_hld and after_hld["batch"] == ""
      and after_hld["segments"] == 0 and after_hld["payments"] == 0,
      f"before={before_hld} after={after_hld}")

h.finish()
