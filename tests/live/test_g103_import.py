"""G1-03 B2 live tests: bank statement import (section 3).

Four-way precheck classification (EX-13 mixed file), file-level
idempotency, HELD gate on CONFIRMED, judgement survival across
re-precheck, opening-cutoff cash prevention (EX-27 import side),
isolation -> classification -> conversion without double cash,
conversion cancellation and the superseding re-conversion chain, and
OUT matching uniqueness with the unmatched anomaly queue.

Runs against the isolated g103test stack (127.0.0.1:18299, DB sb_g103).
Exit code = number of failures.
"""
import base64
import http.cookiejar
import json
import subprocess
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:18299"
FAILURES = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def sql(statement):
    out = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:120]}")
    return out.stdout.strip()


def guard_environment():
    out = subprocess.run(["docker", "exec", "g103test-app", "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g103test", out.stdout
    assert sql("SELECT DATABASE()") == "sb_g103"
    print("environment guard OK")


class Client:
    def __init__(self):
        self._login = None
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        # Under libfaketime the app's monotonic clock is frozen, so the
        # sample write limiter's 60s window never drains within a session.
        # Auth routes are exempt from the limiter: on 429, re-login to get
        # a fresh session bucket and retry (B3 harness fix, same as the
        # B3 suites).
        status, body = None, None
        for _attempt in range(6):
            status, body = self._call_once(method, path, payload)
            if status == 429 and self._login is not None:
                lmethod, lpath, lpayload = self._login
                self._call_once(lmethod, lpath, lpayload)
                continue
            return status, body
        return status, body

    def _call_once(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", BASE)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(req) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return error.code, {"raw": raw}


def guest():
    client = Client()
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    client._login = ("POST", "/api/auth/guest-login", {})
    return client


def demo(account_id):
    client = Client()
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    client._login = ("POST", "/api/auth/demo-login",
                     {"account_id": account_id})
    return client


def blockers_of(body):
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        return detail.get("blockers", [])
    return []


guard_environment()
# The demo seed closes 2026-11 and prepares 2026-12; B2 exercises the
# November books, so the seed close rows are removed for this suite
# (B1 suites, which assert the CLOSED behaviour, run before B2).
sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
exec1 = guest()
finance = demo(3)
G103 = "/api/rental/g103"

# --- fixtures: real account + CSV profile ---------------------------------
status, body = exec1.call("POST", f"{G103}/fund-accounts", {
    "account_code": "B2-IMP", "account_name": "B2取込口座",
    "account_type": "OWNER_FUNDS", "is_simulated": False,
    "bank_code": "0010", "branch_code": "010",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "ビーツー",
    "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
check("I01 import account created", status == 201, str(body)[:200])
account_id = body["id"]

MAPPING = {"transaction_date": "取引日", "amount_in": "入金額",
           "amount_out": "出金額", "balance_after": "残高",
           "counterparty_name": "名義", "description": "摘要",
           "bank_transaction_ref": "取引ID"}
status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
    "bank_code": "0010", "profile_name": "B2テスト行", "encoding": "UTF-8",
    "header_row_index": 0, "column_mapping": MAPPING,
    "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
check("I02 profile v1 created", status == 201 and body["profile_version"] == 1,
      str(body)[:200])
profile_id = body["id"]
status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
    "bank_code": "0010", "profile_name": "B2テスト行", "encoding": "UTF-8",
    "header_row_index": 0, "column_mapping": MAPPING,
    "date_format": "%Y/%m/%d", "amount_sign_rule": "IN_OUT_COLUMNS"})
check("I03 profile change creates a new version row (v2)",
      status == 201 and body["profile_version"] == 2, str(body)[:200])

HEADER = "取引日,入金額,出金額,残高,名義,摘要,取引ID"


def upload(csv_text, name="stmt.csv", **extra):
    payload = {"fund_account_id": account_id, "profile_id": profile_id,
               "filename": name,
               "content_base64": base64.b64encode(
                   csv_text.encode()).decode()}
    payload.update(extra)
    return finance.call("POST", f"{G103}/bank-imports", payload)


def parses_of(file_id):
    status, body = finance.call("GET", f"{G103}/bank-imports/{file_id}")
    assert status == 200, (status, body)
    return body["lines"]


def txn_count(where):
    return int(sql(f"SELECT COUNT(*) FROM bank_transactions WHERE {where}"))


def cash_net(txn_id):
    return int(sql(f"""SELECT COALESCE(SUM(CASE direction WHEN 'IN'
                       THEN amount ELSE -amount END),0)
                       FROM fund_ledger_entries
                       WHERE source_type IN ('BANK_TXN','BANK_TXN_RECLASS',
                           'BANK_TXN_REVERSAL') AND source_id={txn_id}"""))


# --- file 1: two IN + one OUT ----------------------------------------------
csv1 = "\n".join([HEADER,
                  "2026/11/05,85000,,85000,テストタロウ,家賃,TXN-B2-001",
                  "2026/11/06,50000,,135000,テストタロウ,家賃,TXN-B2-002",
                  "2026/11/07,,12000,123000,スイドウキョク,水道料金,TXN-B2-003"])
status, body = upload(csv1, "f1.csv", coverage_from="2026-11-01",
                      coverage_to="2026-11-30",
                      balance_as_of_date="2026-11-07", closing_balance=123000)
check("I04 file1 uploaded", status == 201 and body["duplicate"] is False
      and body["file"]["status"] == "UPLOADED"
      and body["file"]["row_count"] == 3, str(body)[:240])
file1 = body["file"]["id"]
status, body = upload(csv1, "f1-again.csv")
check("I05 same hash re-upload returns existing file (file-level idempotency)",
      status == 201 and body["duplicate"] is True
      and body["file"]["id"] == file1, str(body)[:200])
status, body = finance.call("POST", f"{G103}/bank-imports/{file1}/precheck", {})
counts = body["classification_counts"]
check("I06 precheck: 2 NORMAL + 1 NEEDS_CONFIRM (OUT)",
      counts.get("NORMAL") == 2 and counts.get("NEEDS_CONFIRM") == 1,
      str(counts))
status, body = finance.call("POST", f"{G103}/bank-imports/{file1}/confirm", {})
check("I07 CONFIRMED blocked while a HELD/NEEDS_CONFIRM row remains (EX-13 gate)",
      status == 422 and len(blockers_of(body)) >= 1, str(body)[:240])
lines = parses_of(file1)
out_parse = [l for l in lines if l["bank_transaction_ref"] == "TXN-B2-003"][0]
status, body = finance.call(
    "POST", f"{G103}/bank-imports/parses/{out_parse['parse_id']}/judge",
    {"decision": "CONFIRM_NEEDS", "note": "OUT突合対象として確認"})
check("I08 OUT row judged", status == 200, str(body)[:200])
status, body = finance.call("POST", f"{G103}/bank-imports/{file1}/precheck", {})
counts = body["classification_counts"]
check("I09 re-precheck does not overwrite the human judgement",
      counts.get("NEEDS_CONFIRM") == 1, str(counts))
judged = sql(f"""SELECT judged_by IS NOT NULL FROM bank_statement_line_parses
                 WHERE id={out_parse['parse_id']}""")
check("I10 judgement persisted on the parse revision", judged == "1", judged)
status, body = finance.call("POST", f"{G103}/bank-imports/{file1}/confirm", {})
check("I11 file1 CONFIRMED once every row is terminal",
      status == 200 and body["status"] == "CONFIRMED", str(body)[:200])

# --- EX-13 mixed file: ref match / ref conflict -----------------------------
csv2 = "\n".join([HEADER,
                  "2026/11/05,85000,,85000,テストタロウ,家賃,TXN-B2-001",
                  "2026/11/06,99999,,99999,テストタロウ,家賃,TXN-B2-002"])
status, body = upload(csv2, "f2.csv")
file2 = body["file"]["id"]
before = txn_count("bank_transaction_ref='TXN-B2-001'")
status, body = finance.call("POST", f"{G103}/bank-imports/{file2}/precheck", {})
counts = body["classification_counts"]
check("I12 EX-13: identical ref row is REF_MATCH, conflicting ref row is REF_CONFLICT",
      counts.get("REF_MATCH") == 1 and counts.get("REF_CONFLICT") == 1,
      str(counts))
check("I13 REF_MATCH creates no new normative transaction",
      txn_count("bank_transaction_ref='TXN-B2-001'") == before)
check("I14 REF_CONFLICT creates no second transaction for the same ref",
      txn_count("bank_transaction_ref='TXN-B2-002'") == 1)
status, body = finance.call("POST", f"{G103}/bank-imports/{file2}/confirm", {})
check("I15 CONFIRMED blocked while REF_CONFLICT is unresolved",
      status == 422, str(body)[:200])
lines = parses_of(file2)
conflict_parse = [l for l in lines
                  if l["classification"] == "REF_CONFLICT"][0]
status, body = finance.call(
    "POST", f"{G103}/bank-imports/parses/{conflict_parse['parse_id']}/judge",
    {"decision": "CONCLUDE_LINK", "note": "銀行照会の結果、既存取引の別表現"})
check("I16 conflict investigation concluded and linked as CONFLICT_EVIDENCE",
      status == 200 and sql(f"""SELECT relation FROM bank_transaction_sources
          WHERE statement_line_id={conflict_parse['line_id']}""")
      == "CONFLICT_EVIDENCE", str(body)[:200])
status, body = finance.call("POST", f"{G103}/bank-imports/{file2}/confirm", {})
check("I17 file2 CONFIRMED after investigation conclusion",
      status == 200 and body["status"] == "CONFIRMED", str(body)[:200])

# --- EX-07(1)/EX-13: real double vs true duplicate ---------------------------
csv3 = "\n".join([HEADER, "2026/11/10,30000,,30000,テストジロウ,家賃,"])
status, body = upload(csv3, "f3.csv")
file3 = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{file3}/precheck", {})
finance.call("POST", f"{G103}/bank-imports/{file3}/confirm", {})
base_doubles = txn_count(
    "transaction_date='2026-11-10' AND amount=30000 AND counterparty_name='テストジロウ'")
check("I18 first no-ref row imported", base_doubles == 1, str(base_doubles))
csv4 = "\n".join([HEADER, "2026/11/10,30000,,60000,テストジロウ,家賃（再掲）,"])
status, body = upload(csv4, "f4.csv")
file4 = body["file"]["id"]
status, body = finance.call("POST", f"{G103}/bank-imports/{file4}/precheck", {})
check("I19 identical no-ref row is SUSPECT_DUP (never auto-excluded)",
      body["classification_counts"].get("SUSPECT_DUP") == 1, str(body)[:240])
lines = parses_of(file4)
status, body = finance.call(
    "POST", f"{G103}/bank-imports/parses/{lines[0]['parse_id']}/judge",
    {"decision": "REAL_TRANSACTION", "note": "同日同名同額の実在双筆（別口座振替）"})
check("I20 real double judged as a separate transaction",
      status == 200 and txn_count(
          "transaction_date='2026-11-10' AND amount=30000 AND counterparty_name='テストジロウ'") == 2,
      str(body)[:200])
finance.call("POST", f"{G103}/bank-imports/{file4}/confirm", {})
csv5 = "\n".join([HEADER, "2026/11/10,30000,,90000,テストジロウ,家賃（三度目）,"])
status, body = upload(csv5, "f5.csv")
file5 = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{file5}/precheck", {})
lines = parses_of(file5)
status, body = finance.call(
    "POST", f"{G103}/bank-imports/parses/{lines[0]['parse_id']}/judge",
    {"decision": "CONFIRMED_DUPLICATE", "note": "二重导出と確認"})
check("I21 true duplicate judged CONFIRMED_DUPLICATE, no new transaction",
      status == 200 and txn_count(
          "transaction_date='2026-11-10' AND amount=30000 AND counterparty_name='テストジロウ'") == 2,
      str(body)[:200])

# --- format error file: whole file returned ---------------------------------
csv6 = "\n".join([HEADER, "2026-13-40,1000,,1000,テスト,家賃,"])
status, body = upload(csv6, "f6.csv")
file6 = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{file6}/precheck", {})
lines = parses_of(file6)
check("I22 unparseable date row is FORMAT_ERROR (class 3)",
      lines[0]["classification"] == "FORMAT_ERROR", str(lines)[:200])
status, body = finance.call("POST", f"{G103}/bank-imports/{file6}/confirm", {})
check("I23 file with a format error cannot be confirmed (no partial import)",
      status == 422, str(body)[:200])
status, body = finance.call("POST", f"{G103}/bank-imports/{file6}/cancel",
                            {"reason": "形式エラーのため差戻し"})
check("I24 rejected-path file can be CANCELLED with evidence retained",
      status == 200 and body["status"] == "CANCELLED"
      and sql(f"SELECT COUNT(*) FROM bank_statement_lines WHERE statement_file_id={file6}") != "0",
      str(body)[:200])

# --- account identity mismatch ----------------------------------------------
status, body = upload(csv1.replace("TXN-B2-001", "TXN-B2-009"), "f7.csv",
                      file_account_number="9999999")
lines = parses_of(body["file"]["id"])
check("I25 account identity mismatch marks rows as precheck errors",
      all(l["classification"] == "FORMAT_ERROR" for l in lines),
      str(lines)[:200])

# --- row limit ----------------------------------------------------------------
big = "\n".join([HEADER] + ["2026/11/20,100,,100,テスト,家賃,"] * 50001)
status, body = upload(big, "big.csv")
check("I26 import.max_csv_rows=50000 exceeded is rejected before import",
      status == 422 and len(blockers_of(body)) >= 1, str(body)[:200])

# --- balance continuity break -> NEEDS_CONFIRM --------------------------------
csv7 = "\n".join([HEADER,
                  "2026/11/21,10000,,50000,テストサブロウ,家賃,TXN-B2-021",
                  "2026/11/22,10000,,99999,テストサブロウ,家賃,TXN-B2-022"])
status, body = upload(csv7, "f8.csv")
file8 = body["file"]["id"]
status, body = finance.call("POST", f"{G103}/bank-imports/{file8}/precheck", {})
check("I27 balance continuity break is flagged NEEDS_CONFIRM (class 4)",
      body["classification_counts"].get("NEEDS_CONFIRM", 0) >= 1,
      str(body["classification_counts"]))

# --- isolation -> classify -> convert: cash exactly once ----------------------
csv8 = "\n".join([HEADER, "2026/11/25,42000,,42000,ミシキシャ,家賃,TXN-B2-025"])
status, body = upload(csv8, "f9.csv")
file9 = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{file9}/precheck", {})
finance.call("POST", f"{G103}/bank-imports/{file9}/confirm", {})
txn9 = int(sql("SELECT id FROM bank_transactions WHERE bank_transaction_ref='TXN-B2-025'"))
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn9}/isolate", {})
check("I28 unidentified arrival isolated once into UNIDENTIFIED",
      status == 200 and cash_net(txn9) == 42000, str(body)[:200])
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn9}/isolate", {})
check("I29 isolation re-run books no second cash entry",
      status == 200 and cash_net(txn9) == 42000, str(body)[:200])
finance.call("POST", f"{G103}/bank-transactions/{txn9}/classify",
             {"nature_kind": "RENT_COLLECTION"})
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn9}/convert", {})
check("I30 conversion after isolation creates payment without new cash",
      status == 200 and body["payment"]["status"] == "UNALLOCATED"
      and cash_net(txn9) == 42000, str(body)[:240])

# --- conversion, cancellation, superseding re-conversion ----------------------
txn1 = int(sql("SELECT id FROM bank_transactions WHERE bank_transaction_ref='TXN-B2-001'"))
finance.call("POST", f"{G103}/bank-transactions/{txn1}/classify",
             {"nature_kind": "RENT_COLLECTION"})
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn1}/convert", {})
payment1 = body["payment"]["id"]
check("I31 first conversion books cash once and links the payment",
      status == 200 and cash_net(txn1) == 85000
      and body["payment"]["idempotency_key"] == f"banktxn:{txn1}",
      str(body)[:240])
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn1}/convert", {})
check("I32 conversion re-run returns the current payment (idempotent)",
      status == 200 and body["idempotent"] is True
      and body["payment"]["id"] == payment1 and cash_net(txn1) == 85000,
      str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn1}/cancel-conversion",
    {"reason": "金額誤りのため入金取消"})
check("I33 conversion cancellation reverses payment and cash",
      status == 200 and cash_net(txn1) == 0
      and sql(f"SELECT status FROM payments WHERE id={payment1}") == "REVERSED",
      str(body)[:200])
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn1}/convert", {})
check("I34 re-conversion creates a superseding payment; exactly one live payment",
      status == 200 and body["payment"]["id"] != payment1
      and body["payment"]["idempotency_key"] == f"banktxn:{txn1}:c1"
      and sql(f"""SELECT COUNT(*) FROM payments
                  WHERE idempotency_key LIKE 'banktxn:{txn1}%%'
                    AND status<>'REVERSED'""") == "1"
      and cash_net(txn1) == 85000, str(body)[:240])

# --- OUT matching: uniqueness + anomaly queue ---------------------------------
status, body = finance.call("GET", f"{G103}/bank-transactions/out-unmatched")
queue_ids = [item["id"] for item in body["items"]]
txn_out = int(sql("SELECT id FROM bank_transactions WHERE bank_transaction_ref='TXN-B2-003'"))
check("I35 unmatched OUT row sits in the reconciliation anomaly queue",
      txn_out in queue_ids, str(queue_ids))
status, acct2 = exec1.call("POST", f"{G103}/fund-accounts", {
    "account_code": "B2-IMP2", "account_name": "B2振替先口座",
    "account_type": "OWNER_FUNDS", "is_simulated": False,
    "bank_code": "0010", "branch_code": "011",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654322",
    "bank_account_holder": "ビーツー",
    "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
status, item = finance.call("POST", f"{G103}/transfers", {
    "from_account_id": account_id, "to_account_id": acct2["id"],
    "amount": 12000, "reason": "B2 OUT突合テスト振替",
    "management_contract_id": 4, "fund_category": "UNALLOCATED",
    "idempotency_key": "b2-out-match-1"})
if status == 201:
    transfer_id = item["id"]
    status, body = finance.call(
        "POST", f"{G103}/bank-transactions/{txn_out}/match-out",
        {"fact_type": "TRANSFER", "fact_id": transfer_id})
    check("I36 OUT row matched to the transfer out-leg fact",
          status == 200 and body["nature_kind"] == "OUT_MATCHED",
          f"match={status} {str(body)[:160]}")
    # a second OUT row cannot take the same fact (unique association)
    csv_out2 = "\n".join([HEADER,
                          "2026/11/08,,12000,111000,スイドウキョク,水道料金,TXN-B2-013"])
    _s, b2f = upload(csv_out2, "f11.csv")
    finance.call("POST", f"{G103}/bank-imports/{b2f['file']['id']}/precheck", {})
    lines = parses_of(b2f["file"]["id"])
    finance.call("POST",
                 f"{G103}/bank-imports/parses/{lines[0]['parse_id']}/judge",
                 {"decision": "CONFIRM_NEEDS", "note": "確認"})
    finance.call("POST", f"{G103}/bank-imports/{b2f['file']['id']}/confirm", {})
    txn_out2 = int(sql("SELECT id FROM bank_transactions WHERE bank_transaction_ref='TXN-B2-013'"))
    status, body = finance.call(
        "POST", f"{G103}/bank-transactions/{txn_out2}/match-out",
        {"fact_type": "TRANSFER", "fact_id": transfer_id})
    check("I36b the same OUT fact cannot be matched twice",
          status == 422, str(body)[:200])
else:
    check("I36 OUT row matched to the transfer out-leg fact", False,
          f"transfer fixture failed: {status} {str(item)[:160]}")
    check("I36b the same OUT fact cannot be matched twice", False, "no fixture")
status, body = finance.call("GET", f"{G103}/bank-transactions/out-unmatched")
check("I37 matched OUT row leaves the anomaly queue",
      txn_out not in [item["id"] for item in body["items"]], str(body)[:200])

# --- EX-27: opening cutoff prevents new cash ----------------------------------
sql("""INSERT INTO migration_batches (tenant_id, batch_code, migration_kind,
       source_description, cutoff_date, first_open_month, status,
       control_totals, created_actor_type)
       VALUES (1, 'B2-CUT', 'INITIAL_ONBOARDING', 'B2 cutoff fixture', '2026-11-15',
               '2026-11-01', 'POSTED', '{}', 'USER')""")
csv9 = "\n".join([HEADER, "2026/11/10,77000,,77000,テストシロウ,家賃,TXN-B2-010"])
status, body = upload(csv9, "f10.csv")
file10 = body["file"]["id"]
finance.call("POST", f"{G103}/bank-imports/{file10}/precheck", {})
lines = parses_of(file10)
if lines and lines[0]["classification"] == "NEEDS_CONFIRM":
    finance.call("POST",
                 f"{G103}/bank-imports/parses/{lines[0]['parse_id']}/judge",
                 {"decision": "CONFIRM_NEEDS", "note": "期間重複を確認"})
s_conf, b_conf = finance.call(
    "POST", f"{G103}/bank-imports/{file10}/confirm", {})
assert s_conf == 200, (s_conf, b_conf)
txn10 = int(sql("SELECT id FROM bank_transactions WHERE bank_transaction_ref='TXN-B2-010'"))
finance.call("POST", f"{G103}/bank-transactions/{txn10}/classify",
             {"nature_kind": "RENT_COLLECTION"})
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn10}/convert", {})
check("I38 EX-27: pre-cutoff IN without an opening match is HELD, no new cash",
      status == 422 and cash_net(txn10) == 0
      and sql(f"SELECT status FROM bank_transactions WHERE id={txn10}") == "HELD",
      str(body)[:240])
sql("DELETE FROM migration_batches WHERE batch_code='B2-CUT'")
status, body = finance.call("POST", f"{G103}/bank-transactions/{txn10}/convert", {})
check("I39 after cutoff removal the same transaction converts normally",
      status == 200 and cash_net(txn10) == 77000, str(body)[:200])

# --- B5: fixed-length (zengin) statement import via profile dispatch --------
# The sample uses the SAME 120-byte record layout as the remittance
# result side (parser offsets), built in Shift_JIS.
def _zrec(fields):
    buf = [" "] * 120
    for start, text in fields:
        for i, ch in enumerate(text):
            buf[start + i] = ch
    encoded = "".join(buf).encode("shift_jis")
    assert len(encoded) == 120, len(encoded)
    return "".join(buf)


def _zdata(amount, cust, name):
    return _zrec([(0, "2"), (1, "0010"), (20, "010"), (43, "7654321"),
                  (50, name), (80, f"{amount:010d}"), (91, cust)])


zengin_text = "\r\n".join([
    _zrec([(0, "1"), (3, "1234567890"), (53, "1116"), (57, "0010"),
           (76, "010"), (95, "7654321")]),
    _zdata(85000, "ZIN0000001", "\uff83\uff7d\uff84\uff80\uff9b\uff73"),
    _zdata(50000, "ZIN0000002", "\uff83\uff7d\uff84\uff80\uff9b\uff73"),
    _zrec([(0, "8"), (1, "000002"), (7, "000000135000")]),
    _zrec([(0, "9")]),
]) + "\r\n"
zengin_bytes = zengin_text.encode("shift_jis")

status, body = finance.call("POST", f"{G103}/bank-csv-profiles", {
    "bank_code": "0010", "profile_name": "B5固定長", "encoding": "UTF-8",
    "header_row_index": 0, "column_mapping": {"format": "ZENGIN_FIXED"},
    "date_format": "%Y%m%d", "amount_sign_rule": "ZENGIN_FIXED"})
check("I40 B5: fixed-length profile created (format lives on the profile)",
      status == 201
      and body["column_mapping"].get("format") == "ZENGIN_FIXED"
      and body["amount_sign_rule"] == "ZENGIN_FIXED", str(body)[:240])
fixed_profile_id = body["id"]

status, body = finance.call("POST", f"{G103}/bank-imports", {
    "fund_account_id": account_id, "profile_id": fixed_profile_id,
    "filename": "zengin.txt",
    "content_base64": base64.b64encode(zengin_bytes).decode()})
check("I41 B5: fixed-length file uploaded through the same pipeline",
      status == 201 and body["duplicate"] is False
      and body["file"]["status"] == "UPLOADED"
      and body["file"]["row_count"] == 2
      and body["file"]["total_in_amount"] == 135000, str(body)[:240])
fixed_file = body["file"]["id"]
check("I42 B5: evidence lines keep the raw 120-byte records verbatim",
      sql(f"""SELECT COUNT(*) FROM bank_statement_lines
              WHERE statement_file_id={fixed_file} AND row_seq>0
                AND CHAR_LENGTH(raw_content)=120""") == "2")
status, body = finance.call(
    "POST", f"{G103}/bank-imports/{fixed_file}/precheck", {})
counts = body["classification_counts"]
check("I43 B5: fixed-length rows pass the same precheck classification",
      counts.get("NORMAL") == 2, str(counts))
status, body = finance.call(
    "POST", f"{G103}/bank-imports/{fixed_file}/confirm", {})
check("I44 B5: fixed-length file CONFIRMED", status == 200
      and body["status"] == "CONFIRMED", str(body)[:200])
txn_fixed = int(sql("SELECT id FROM bank_transactions "
                    "WHERE bank_transaction_ref='ZIN0000001'"))
finance.call("POST", f"{G103}/bank-transactions/{txn_fixed}/classify",
             {"nature_kind": "RENT_COLLECTION"})
status, body = finance.call(
    "POST", f"{G103}/bank-transactions/{txn_fixed}/convert", {})
check("I45 B5: fixed-length IN row converts to a payment, cash booked once",
      status == 200 and cash_net(txn_fixed) == 85000, str(body)[:200])

# Dispatch is by profile, never by sniffing: CSV bytes under the fixed
# profile are rejected, and the CSV profile still parses CSV (regression).
csv_r = "\n".join([HEADER,
                   "2026/11/20,33000,,33000,テストタロウ,家賃,TXN-B5-CSV"])
status, body = finance.call("POST", f"{G103}/bank-imports", {
    "fund_account_id": account_id, "profile_id": fixed_profile_id,
    "filename": "not-fixed.csv",
    "content_base64": base64.b64encode(csv_r.encode()).decode()})
check("I46 B5: CSV bytes under a fixed-length profile are REJECTED "
      "(no format guessing)",
      status == 201 and body["file"]["status"] == "REJECTED",
      str(body)[:200])
csv_r2 = "\n".join([HEADER,
                    "2026/11/21,34000,,34000,テストタロウ,家賃,TXN-B5-CSV2"])
status, body = upload(csv_r2, "f-b5-csv.csv")
file_csv = body["file"]["id"]
status, body = finance.call(
    "POST", f"{G103}/bank-imports/{file_csv}/precheck", {})
counts = body["classification_counts"]
check("I47 B5: CSV path regression -- CSV profile still classifies NORMAL",
      counts.get("NORMAL") == 1, str(counts))

print()
print(f"{len(FAILURES)} FAILURES" if FAILURES else "ALL PASS")
sys.exit(len(FAILURES))
