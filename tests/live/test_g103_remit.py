"""G1-03 B4 live tests: remittance practice (section 8) + reports (9).

EX-05 obligation uniqueness/idempotency, EX-06 approval binding,
EX-09 zengin fixed-length file, EX-10 partial failure residual resend,
EX-11 partial arrival P_d + CONFIRMED condition, EX-21 return up to
arrived amount + independent difference fact, EX-22 UNKNOWN handling,
EX-27 report five-way separation, B3 pending resolution.
Stack: g103test (127.0.0.1:18299, DB sb_g103). Exit = failure count.
"""
import base64
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
activate_cutover()
account_id = make_account("B4-RMT")
profile_id = make_profile()
# B5: an ACTIVE destination for the payee may already exist (the
# settle suite registers one as a finalize gate fact); reuse it --
# only one ACTIVE destination per payee/effective date is allowed.
_existing_dest = sql("SELECT id FROM remittance_destinations "
                     f"WHERE payee_party_id={PAYEE_PARTY} "
                     "AND status='ACTIVE' ORDER BY id LIMIT 1")
dest_id = int(_existing_dest) if _existing_dest else \
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
sql(f"""UPDATE remittance_destinations
        SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
        WHERE id={dest_id} AND bank_name_kana IS NULL""")

# --- EX-05: obligation generated in the finalize transaction -------------
_contract, stl1, body = build_finalized_settlement(
    "RM1", 68750, account_id=account_id, profile_id=profile_id)
check("EX-05a finalize no longer pending when gate facts exist",
      body.get("remittance_obligation_pending") is False, str(body)[:240])
ob1 = obligation_of(stl1)
check("EX-05b obligation generated uniquely with payable amount",
      ob1 is not None and ob1["amount"] == 68750
      and ob1["status"] == "OPEN"
      and ob1["idempotency_key"] == f"remit-obligation:{stl1}",
      str(ob1)[:240])
check("EX-05c snapshot frozen from destination at generation",
      ob1["destination_snapshot"]["bank_account_number"] == "7654321",
      str(ob1["destination_snapshot"])[:200])
status, body = finance.call("GET", f"{G103}/settlements-obligations-pending")
check("EX-05d pending list no longer contains the settlement",
      all(item["id"] != stl1 for item in body["items"]), str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/settlements/{stl1}/generate-obligation", {})
check("EX-05e regeneration is idempotent (same obligation)",
      status == 201 and body.get("obligation_id") == ob1["id"]
      and sql("SELECT COUNT(*) FROM remittance_obligations "
              f"WHERE settlement_id={stl1}") == "1", str(body)[:200])
oid1 = ob1["id"]

# --- batch draft + EX-06 approval binding ---------------------------------
status, batch1 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [oid1]})
check("B4-01 batch draft picks executable amount per obligation (no merge)",
      status == 201 and batch1["total_amount"] == 68750
      and batch1["row_count"] == 1
      and batch1["lines"][0]["attempt_amount"] == 68750, str(batch1)[:240])
batch1_id = batch1["id"]
attempt1 = batch1["lines"][0]["id"]
status, body = finance.call("POST", f"{G103}/remittance-batches/{batch1_id}/approve", {})
check("EX-06a approval requires executive", status == 403, str(status))
status, body = exec1.call("POST", f"{G103}/remittance-batches/{batch1_id}/approve", {})
check("EX-06b executive (not creator) approves, hash bound",
      status == 200 and body["batch_status"] == "APPROVED"
      and body["content_hash"] == batch1["content_hash"], str(body)[:200])
status, body = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [oid1]})
check("EX-06c lines immutable: open attempt blocks any new batch",
      status == 422 and len(blockers_of(body)) > 0, str(body)[:200])

# --- EX-09: zengin file ----------------------------------------------------
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch1_id}/generate-file", {})
check("EX-09a file generated after approval", status == 200
      and body["file_hash"], str(body)[:200])
file_hash1 = body["file_hash"]
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch1_id}/generate-file", {})
check("EX-09b regeneration returns the identical file hash (idempotent)",
      status == 200 and body["file_hash"] == file_hash1
      and body.get("idempotent") is True, str(body)[:200])
sql("""UPDATE auth_sessions SET step_up_at =
       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
       WHERE user_id=4 AND revoked_at IS NULL""")
status, dl = exec1.call("GET", f"{G103}/remittance-batches/{batch1_id}/file")
raw = base64.b64decode(dl["content_base64"])
records = raw.decode("shift_jis").split("\r\n")
records = [r for r in records if r]
widths_ok = all(len(r.encode("shift_jis")) == 120 for r in records)
trailer = records[-2]
check("EX-09c every record is exactly 120 bytes, trailer totals match",
      widths_ok and trailer[0] == "8" and int(trailer[1:7]) == 1
      and int(trailer[7:19]) == 68750 and records[-1][0] == "9",
      str([len(r.encode('shift_jis')) for r in records]))
check("EX-09d download persisted exposure (section 8.4 boundary)",
      sql(f"SELECT exposed_by IS NOT NULL FROM remittance_batches "
          f"WHERE id={batch1_id}") == "1")
status, body = finance.call("POST", f"{G103}/remittance-batches/{batch1_id}/cancel", {"reason": "提出前取消テスト"})
check("EX-21a exposed batch cannot be cancelled as unexecuted",
      status == 422 and any("RESULT_PENDING" in b for b in blockers_of(body)),
      str(body)[:240])
status, body = finance.call("POST", f"{G103}/remittance-batches/{batch1_id}/submit",
                            {"bank_reference": "BANK-REF-1"})
check("B4-02 submission registered", status == 200
      and body["batch_status"] == "SUBMITTED", str(body)[:200])

# success result -> CONFIRMED (spec EX-29 conservation)
import_result([{"attempt_id": attempt1, "result": "SUCCEEDED",
                "actual_amount": 68750, "debit_confirmed": True,
                "bank_value_date": "2026-11-25"}])
ob1 = obligation_of(stl1)
dims = ob1["dimensions"]
check("EX-29 obligation CONFIRMED with F=O, N_out=O, remaining 0",
      ob1["status"] == "CONFIRMED" and dims["fulfilled"] == 68750
      and dims["net_cash_out"] == 68750
      and dims["executable_remaining"] == 0, str(dims))

# --- EX-27: reports ---------------------------------------------------------
status, rep = finance.call("GET", f"{G103}/reports/remittance-statement?settlement_id={stl1}")
facts = rep["facts"]
check("EX-27a statement separates collected/fee/expense/adjustment/payable",
      facts["collected_amount"] == 68750 and facts["payable_amount"] == 68750
      and "management_fee_amount" in facts and "expense_amount" in facts
      and "adjustment_amount" in facts
      and facts["remittance"]["dimensions"]["fulfilled"] == 68750,
      str(facts)[:300])
status, rep2 = finance.call("GET", f"{G103}/reports/remittance-statement?settlement_id={stl1}")
check("EX-27b regeneration from same facts is byte-identical in content",
      rep2["content_hash"] == rep["content_hash"], rep2["content_hash"])
status, annual = finance.call(
    "GET", f"{G103}/reports/annual-summary?management_contract_id={_contract}&year=2026")
nov = [m for m in annual["months"] if m["period_month"] == "2026-11-01"]
check("EX-27c annual summary separates payable/debit/confirmed/remaining",
      len(nov) == 1 and nov[0]["payable_amount"] == 68750
      and nov[0]["bank_debit_amount"] == 68750
      and nov[0]["confirmed_amount"] == 68750
      and nov[0]["unremitted_remaining"] == 0, str(annual["months"])[:300])

# --- EX-10: partial failure -> residual-only resend -------------------------
_contract2, stl2, _b = build_finalized_settlement(
    "RM2", 100000, pay_date="2026/11/17", account_id=account_id, profile_id=profile_id)
ob2 = obligation_of(stl2)
status, batch2 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [ob2["id"]]})
attempt2 = batch2["lines"][0]["id"]
import_result([{"attempt_id": attempt2, "result": "NOT_EXECUTED",
                "actual_amount": 0, "debit_confirmed": False}])
ob2 = obligation_of(stl2)
check("EX-10a NOT_EXECUTED frees the obligation (FAILED, full remaining)",
      ob2["status"] == "FAILED"
      and ob2["dimensions"]["executable_remaining"] == 100000, str(ob2)[:240])
status, resend = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob2['id']}/resend",
    {"amount": 100001, "transfer_date": "2026-11-26"})
check("EX-10b resend above executable_remaining is blocked",
      status == 422, str(body)[:160])
status, resend = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob2['id']}/resend",
    {"amount": 40000, "transfer_date": "2026-11-26"})
check("EX-10c residual resend creates a NEW attempt",
      status == 201 and resend["attempt_id"] != attempt2, str(resend)[:200])
import_result([{"attempt_id": resend["attempt_id"], "result": "SUCCEEDED",
                "actual_amount": 40000, "debit_confirmed": True}])
ob2 = obligation_of(stl2)
check("EX-10d partial success leaves only the residual executable; "
      "original line amount unchanged",
      ob2["dimensions"]["fulfilled"] == 40000
      and ob2["dimensions"]["executable_remaining"] == 60000
      and sql(f"SELECT attempt_amount FROM remittance_attempts "
              f"WHERE id={attempt2}") == "100000", str(ob2["dimensions"]))

# --- EX-11: partial arrival -> D, resolution -> P_d -> CONFIRMED ------------
_contract3, stl3, _b = build_finalized_settlement(
    "RM3", 68750, pay_date="2026/11/18", account_id=account_id, profile_id=profile_id)
ob3 = obligation_of(stl3)
status, batch3 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [ob3["id"]]})
attempt3 = batch3["lines"][0]["id"]
import_result([{"attempt_id": attempt3, "result": "SUCCEEDED",
                "actual_amount": 60000, "debit_confirmed": True}])
ob3 = obligation_of(stl3)
dims = ob3["dimensions"]
check("EX-11a partial arrival: F=arrived, shortfall isolated as D, "
      "not CONFIRMED",
      dims["fulfilled"] == 60000 and dims["difference_open"] == 8750
      and ob3["status"] != "CONFIRMED", str(dims))
diff_id = int(sql("SELECT id FROM remittance_differences "
                  f"WHERE obligation_id={ob3['id']} AND status='OPEN'"))
_evidence_file = int(sql("SELECT MIN(id) FROM stored_files"))
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_id}/resolve",
    {"bearer": "BANK_FEE", "note": "手数料差額として処置確定",
     "disposition_kind": "BANK_FEE_WAIVER",
     "evidence_file_id": _evidence_file})
ob3 = obligation_of(stl3)
check("EX-11b resolved difference becomes P_d and completes CONFIRMED",
      status == 200 and ob3["status"] == "CONFIRMED"
      and ob3["dimensions"]["difference_resolved"] == 8750, str(body)[:240])

# --- zengin validation failure blocks per line ------------------------------
make_destination(PAYEE_PARTY, "田中太郎", number="7654322", effective_from="2026-11-02")
_contract9, stl9, _b = build_finalized_settlement(
    "RM9", 50000, pay_date="2026/11/22", account_id=account_id, profile_id=profile_id)
ob9 = obligation_of(stl9)
status, batch9 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [ob9["id"]]})
exec1.call("POST", f"{G103}/remittance-batches/{batch9['id']}/approve", {})
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch9['id']}/generate-file", {})
check("EX-09e kanji payee name blocks generation with a per-line reason",
      status == 422 and any("明細 1" in b for b in blockers_of(body)),
      str(body)[:300])
finance.call("POST", f"{G103}/remittance-batches/{batch9['id']}/cancel",
             {"reason": "検証失敗のため取消"})
check("B4-03 unexposed batch cancel returns lines to draft state",
      sql(f"SELECT batch_status FROM remittance_batches "
          f"WHERE id={batch9['id']}") == "CANCELLED"
      and obligation_of(stl9)["status"] == "OPEN")

# --- EX-21/EX-24/EX-31: return after success --------------------------------
_contract4, stl4, _b = build_finalized_settlement(
    "RM4", 68750, pay_date="2026/11/19", account_id=account_id, profile_id=profile_id)
ob4 = obligation_of(stl4)
status, batch4 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [ob4["id"]]})
attempt4 = batch4["lines"][0]["id"]
import_result([{"attempt_id": attempt4, "result": "SUCCEEDED",
                "actual_amount": 68750, "debit_confirmed": True}])
check("B4-04 full success first", obligation_of(stl4)["status"] == "CONFIRMED")
import_result([{"attempt_id": attempt4, "result": "RETURNED",
                "actual_amount": 60000, "debit_confirmed": False}],
              evidence_type="RETURN_NOTICE")
ob4 = obligation_of(stl4)
dims = ob4["dimensions"]
check("EX-21/31 return cancels success in full: F=0, D=8750, R=60000, "
      "executable=60000, not CONFIRMED",
      dims["fulfilled"] == 0 and dims["difference_open"] == 8750
      and dims["cash_returned_total"] == 60000
      and dims["net_cash_out"] == 8750
      and dims["executable_remaining"] == 60000
      and ob4["status"] != "CONFIRMED", str(dims))
status, resend4 = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob4['id']}/resend",
    {"amount": 68750, "transfer_date": "2026-11-27"})
check("EX-24a resend of the full original amount is refused while D open",
      status == 422, str(status))
status, resend4 = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob4['id']}/resend",
    {"amount": 60000, "transfer_date": "2026-11-27"})
import_result([{"attempt_id": resend4["attempt_id"], "result": "SUCCEEDED",
                "actual_amount": 60000, "debit_confirmed": True}])
ob4 = obligation_of(stl4)
check("EX-31a resend success alone does not confirm while D unresolved",
      ob4["status"] != "CONFIRMED"
      and ob4["dimensions"]["fulfilled"] == 60000, str(ob4["dimensions"]))
diff4 = int(sql("SELECT id FROM remittance_differences "
                f"WHERE obligation_id={ob4['id']} AND status='OPEN'"))
exec1.call("POST", f"{G103}/remittance-differences/{diff4}/resolve",
           {"bearer": "COMPANY", "note": "会社負担で処置確定",
            "disposition_kind": "COMPANY_ABSORPTION",
            "evidence_file_id": _evidence_file})
check("EX-31b only after P_d does the obligation reach CONFIRMED",
      obligation_of(stl4)["status"] == "CONFIRMED")

# --- EX-22: UNKNOWN -----------------------------------------------------------
_contract5, stl5, _b = build_finalized_settlement(
    "RM5", 90000, pay_date="2026/11/20", account_id=account_id, profile_id=profile_id)
ob5 = obligation_of(stl5)
status, batch5 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [ob5["id"]]})
attempt5 = batch5["lines"][0]["id"]
import_result([{"attempt_id": attempt5, "result": "UNKNOWN",
                "actual_amount": 90000, "debit_confirmed": True}])
ob5 = obligation_of(stl5)
dims = ob5["dimensions"]
check("EX-22a debit-confirmed but result unknown stays UNKNOWN, "
      "occupancy held, no resend possible",
      ob5["status"] == "UNKNOWN" and dims["held_unknown"] == 90000
      and dims["executable_remaining"] == 0
      and dims["fulfilled"] == 0, str(dims))
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob5['id']}/resend",
    {"amount": 1, "transfer_date": "2026-11-27"})
check("EX-22b UNKNOWN obligation refuses any new attempt",
      status == 422, str(status))
status, queue = finance.call("GET", f"{G103}/remittance-results/exceptions")
check("EX-22c UNKNOWN sits in the exception queue (no auto resend)",
      any(a["id"] == attempt5 for a in queue["unknown_attempts"]),
      str(queue)[:200])
status, body = exec1.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE",
    "lines": [{"attempt_id": attempt5, "result": "SUCCEEDED",
               "actual_amount": 90000, "debit_confirmed": True,
               "bank_reference": "BANK-REF-EX22-FINAL"}]})
assert status == 201, (status, body)
ob5 = obligation_of(stl5)
check("EX-22d final evidence settles UNKNOWN to CONFIRMED, debit fact "
      "written exactly once",
      ob5["status"] == "CONFIRMED"
      and sql("SELECT COUNT(*) FROM fund_ledger_entries "
              "WHERE source_type='remittance_attempt' "
              f"AND source_id={attempt5} AND direction='OUT'") == "1",
      str(ob5["dimensions"]))

# --- zengin fixed-length parser reuse (results + section 3.1 adapter) -------
_contract6, stl6, _b = build_finalized_settlement(
    "RM6", 30000, pay_date="2026/11/21", account_id=account_id, profile_id=profile_id)
ob6 = obligation_of(stl6)
status, batch6 = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2026-11-25",
    "obligation_ids": [ob6["id"]]})
attempt6 = batch6["lines"][0]["id"]

def sjis_record(fields):
    out = b""
    for text, width, zero in fields:
        raw = text.rjust(width, "0") if zero else text
        enc = raw.encode("shift_jis")
        assert len(enc) <= width, (text, width)
        out += enc + b" " * (width - len(enc))
    assert len(out) == 120, len(out)
    return out

header = sjis_record([("1", 1, False), ("21", 2, False), ("0", 1, False),
                      ("1234567890", 10, True), ("ｽﾏｲｶﾝﾘ", 40, False),
                      ("1125", 4, False), ("0030", 4, False),
                      ("ﾃｽﾄｷﾞﾝｺｳ", 15, False), ("030", 3, False),
                      ("ﾎﾝﾃﾝ", 15, False), ("1", 1, False),
                      ("7650099", 7, True), ("", 17, False)])
data = sjis_record([("2", 1, False), ("0030", 4, False),
                    ("ｱｵｿﾞﾗｷﾞﾝｺｳ", 15, False), ("030", 3, False),
                    ("ﾅｺﾞﾔ", 15, False), ("", 4, False), ("1", 1, False),
                    ("7654321", 7, True), ("ﾔﾏﾀﾞﾀﾛｳ", 30, False),
                    ("30000", 10, True), ("1", 1, False),
                    (f"A{attempt6:09d}", 10, False), ("", 10, False),
                    ("7", 1, False), ("1", 1, False), ("", 7, False)])
trailer = sjis_record([("8", 1, False), ("1", 6, True),
                       ("30000", 12, True), ("", 101, False)])
end = sjis_record([("9", 1, False), ("", 119, False)])
zengin_result = b"\r\n".join([header, data, trailer, end]) + b"\r\n"
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE",
    "content_base64": base64.b64encode(zengin_result).decode()})
check("B4-05 zengin result file parsed by the real fixed-length parser",
      status == 201 and obligation_of(stl6)["status"] == "CONFIRMED",
      str(body)[:240])

finish()
