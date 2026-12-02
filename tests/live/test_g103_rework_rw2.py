"""G1-03 RW-2 live tests: remittance / bank P0 rework
(M-03, M-04, M-05, M-06, M-38, M-39).

Runs LAST among the g103 suites. Stack: g103test.
Exit = failure count.
"""
import base64
import hashlib
import subprocess
import sys, os
import threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

activate_cutover()
account_id = make_account("RW2-MAIN")
profile_id = make_profile()
_existing = sql("SELECT id FROM remittance_destinations "
                f"WHERE payee_party_id={PAYEE_PARTY} "
                "AND status='ACTIVE' ORDER BY id LIMIT 1")
dest_id = int(_existing) if _existing else \
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
sql("DELETE FROM month_closes WHERE period IN ('2027-04','2027-06')")
# The destination version applicable in 2027-04 is the one the remit
# suite deliberately registered with a kanji holder (EX-09e, already
# run): normalize its holder to kana so RW-2 file flows can generate.
sql("""UPDATE remittance_destinations SET bank_account_holder='ﾀﾅｶﾀﾛｳ'
       WHERE bank_account_holder='田中太郎'""")


def draft(oid, date="2027-04-25"):
    return finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account_id, "transfer_date": date,
        "obligation_ids": [oid]})


def import_lines(lines, client=None, etype="BANK_RESULT_FILE"):
    return (client or finance).call(
        "POST", f"{G103}/remittance-results/import",
        {"evidence_type": etype, "lines": lines})


def attempts_of(oid):
    return int(sql("SELECT COUNT(*) FROM remittance_attempts "
                   f"WHERE obligation_id={oid}"))


def step_up(user_id=4):
    sql(f"""UPDATE auth_sessions SET step_up_at =
           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
           WHERE user_id={user_id} AND revoked_at IS NULL""")


def clear_step_up(user_id=4):
    sql(f"""UPDATE auth_sessions SET step_up_at=NULL
           WHERE user_id={user_id} AND revoked_at IS NULL""")


# =====================================================================
# M-04: duplicate obligation ids refused; concurrent drafts create
# exactly one attempt (lock-held guard).
# =====================================================================
_c, stl_a, _b = build_finalized_settlement(
    "RW2A", 50000, month="2027-04-01", pay_date="2027/04/16",
    account_id=account_id, profile_id=profile_id)
ob_a = obligation_of(stl_a)
oid_a = ob_a["id"]
status, body = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2027-04-25",
    "obligation_ids": [oid_a, oid_a]})
check("RW2-M04a duplicate obligation id in one batch is refused",
      status == 422, str(status) + str(body)[:200])
check("RW2-M04b refused draft created no attempt",
      attempts_of(oid_a) == 0)

results = []

def _worker():
    client = demo(3)
    s, _bb = client.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account_id, "transfer_date": "2027-04-25",
        "obligation_ids": [oid_a]})
    results.append(s)

threads = [threading.Thread(target=_worker) for _ in range(2)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("RW2-M04c concurrent drafts: exactly one succeeds, one attempt",
      results.count(201) == 1 and attempts_of(oid_a) == 1,
      str(results))

# =====================================================================
# M-03: resend shares the unresolved-attempt guard with batch draft.
# =====================================================================
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{oid_a}/resend",
    {"amount": 1000, "transfer_date": "2027-04-26"})
check("RW2-M03a resend refused while an attempt is unresolved",
      status == 422, str(status) + str(body)[:200])
check("RW2-M03b refused resend created no attempt",
      attempts_of(oid_a) == 1)
batch_a = int(sql("SELECT batch_id FROM remittance_attempts "
                  f"WHERE obligation_id={oid_a}"))
finance.call("POST", f"{G103}/remittance-batches/{batch_a}/cancel",
             {"reason": "RW2 M-03 検証のため取消"})
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{oid_a}/resend",
    {"amount": 50000, "transfer_date": "2027-04-26"})
check("RW2-M03c after cancel, resend creates the new attempt",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{oid_a}/resend",
    {"amount": 1, "transfer_date": "2027-04-26"})
check("RW2-M03d the resend's own unresolved attempt blocks another",
      status == 422, str(status) + str(body)[:200])

# =====================================================================
# M-05: evidence qualification, strict types, transition matrix,
# UNKNOWN qualification is an executive act on final evidence.
# =====================================================================
_c, stl_b, _b = build_finalized_settlement(
    "RW2B", 60000, month="2027-04-01", pay_date="2027/04/17",
    account_id=account_id, profile_id=profile_id)
ob_b = obligation_of(stl_b)
status, batch_b = draft(ob_b["id"])
attempt_b = batch_b["lines"][0]["id"]

status, body = import_lines([{
    "attempt_id": attempt_b, "result": "SUCCEEDED",
    "actual_amount": 60000, "debit_confirmed": False}])
check("RW2-M05a SUCCEEDED without a confirmed debit is refused",
      status == 422, str(status) + str(body)[:200])
# RW-7 correction (GPT R2 M-05 ruling): an actual debit ABOVE the
# attempt amount is a real bank fact and MUST be recorded (the
# obligation then freezes under section 8.7); the RW-2-era refusal
# expectation is superseded. Exercised on a throwaway obligation so
# the qualification scenario below keeps its resultless attempt.
_cx, stl_x, _bx = build_finalized_settlement(
    "RW2X", 10000, month="2027-05-01", pay_date="2027/05/17",
    account_id=account_id, profile_id=profile_id)
ob_x = obligation_of(stl_x)
status, batch_x = draft(ob_x["id"])
attempt_x = batch_x["lines"][0]["id"]
status, body = import_lines([{
    "attempt_id": attempt_x, "result": "SUCCEEDED",
    "actual_amount": 10001, "debit_confirmed": True}])
check("RW2-M05b SUCCEEDED above the attempt amount is RECORDED "
      "and freezes the obligation (R2 M-05; was: refused)",
      status == 201
      and obligation_of(stl_x)["frozen_at"] is not None,
      str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_b, "result": "SUCCEEDED",
    "actual_amount": "60000", "debit_confirmed": True}])
check("RW2-M05c string actual_amount is refused (strict type)",
      status == 422, str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_b, "result": "NOT_EXECUTED",
    "actual_amount": 0, "debit_confirmed": True}])
check("RW2-M05d NOT_EXECUTED with a debit is refused",
      status == 422, str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_b, "result": "UNKNOWN",
    "actual_amount": 60000, "debit_confirmed": False}])
check("RW2-M05e UNKNOWN without a confirmed debit is refused",
      status == 422, str(status) + str(body)[:200])
check("RW2-M05f refused lines left the attempt resultless",
      sql(f"SELECT result IS NULL FROM remittance_attempts "
          f"WHERE id={attempt_b}") == "1")

status, body = import_lines([{
    "attempt_id": attempt_b, "result": "UNKNOWN",
    "actual_amount": 60000, "debit_confirmed": True}])
check("RW2-M05g debit-confirmed UNKNOWN registers and holds",
      status == 201 and obligation_of(stl_b)["status"] == "UNKNOWN",
      str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_b, "result": "SUCCEEDED",
    "actual_amount": 60000, "debit_confirmed": True,
    "bank_reference": "RW2-M05-FIN"}])
check("RW2-M05h finance may NOT qualify an UNKNOWN attempt",
      status == 422, str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_b, "result": "SUCCEEDED",
    "actual_amount": 60000, "debit_confirmed": True}],
    client=exec1)
check("RW2-M05i executive qualification still needs final evidence",
      status == 422, str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_b, "result": "SUCCEEDED",
    "actual_amount": 60000, "debit_confirmed": True,
    "bank_reference": "RW2-M05-FIN"}], client=exec1)
ob_b2 = obligation_of(stl_b)
check("RW2-M05j executive + bank reference qualifies UNKNOWN; "
      "debit fact written exactly once",
      status == 201 and ob_b2["status"] == "CONFIRMED"
      and sql("SELECT COUNT(*) FROM fund_ledger_entries "
              "WHERE source_type='remittance_attempt' "
              f"AND source_id={attempt_b} AND direction='OUT'") == "1",
      str(status) + str(body)[:200])

# --- M-05: a second REAL debit of the same attempt is its own fact ---
_c, stl_c, _b = build_finalized_settlement(
    "RW2C", 30000, month="2027-04-01", pay_date="2027/04/18",
    account_id=account_id, profile_id=profile_id)
ob_c = obligation_of(stl_c)
status, batch_c = draft(ob_c["id"])
attempt_c = batch_c["lines"][0]["id"]
status, body = import_lines([{
    "attempt_id": attempt_c, "result": "SUCCEEDED",
    "actual_amount": 30000, "debit_confirmed": True,
    "bank_reference": "RW2-DBL-1"}])
check("RW2-M05k first referenced success settles the obligation",
      status == 201 and obligation_of(stl_c)["status"] == "CONFIRMED",
      str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_c, "result": "SUCCEEDED",
    "actual_amount": 30000, "debit_confirmed": True,
    "bank_reference": "RW2-DBL-1"}])
check("RW2-M05l the SAME bank fact re-reported is refused",
      status == 422, str(status) + str(body)[:200])
status, body = import_lines([{
    "attempt_id": attempt_c, "result": "SUCCEEDED",
    "actual_amount": 30000, "debit_confirmed": True,
    "bank_reference": "RW2-DBL-2"}])
ob_c2 = obligation_of(stl_c)
check("RW2-M05m a DIFFERENT real debit is recorded as its own cash "
      "fact and freezes the obligation (section 8.7)",
      status == 201
      and ob_c2["dimensions"]["net_cash_out"] == 60000
      and ob_c2["dimensions"]["attempt_overrun"] is True
      and sql(f"SELECT frozen_at IS NOT NULL FROM remittance_obligations "
              f"WHERE id={ob_c['id']}") == "1",
      str(status) + str(body)[:240])
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{ob_c['id']}/resend",
    {"amount": 1, "transfer_date": "2027-04-26"})
check("RW2-M05n frozen obligation refuses resend",
      status == 422, str(status) + str(body)[:200])

# =====================================================================
# M-06: conservation + a resolve must form a disposition fact (P_d).
# =====================================================================
_c, stl_d, _b = build_finalized_settlement(
    "RW2D", 40000, month="2027-04-01", pay_date="2027/04/19",
    account_id=account_id, profile_id=profile_id)
ob_d = obligation_of(stl_d)
status, batch_d = draft(ob_d["id"])
attempt_d = batch_d["lines"][0]["id"]
import_result([{"attempt_id": attempt_d, "result": "SUCCEEDED",
                "actual_amount": 30000, "debit_confirmed": True}])
ob_d = obligation_of(stl_d)
check("RW2-M06a partial arrival: F=30000, D=10000, not CONFIRMED",
      ob_d["dimensions"]["fulfilled"] == 30000
      and ob_d["dimensions"]["difference_open"] == 10000
      and ob_d["status"] != "CONFIRMED", str(ob_d["dimensions"]))
diff_d = int(sql("SELECT id FROM remittance_differences "
                 f"WHERE obligation_id={ob_d['id']} AND status='OPEN'"))
_evidence_file = int(sql("SELECT MIN(id) FROM stored_files"))
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_d}/resolve",
    {"bearer": "COMPANY", "note": "負担者のみ"})
check("RW2-M06b bearer-only resolve is refused (no disposition fact)",
      status == 422, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_d}/resolve",
    {"bearer": "COMPANY", "note": "証拠なし",
     "disposition_kind": "COMPANY_ABSORPTION"})
check("RW2-M06c absorption without an evidence file is refused",
      status == 422, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_d}/resolve",
    {"bearer": "OWNER", "note": "自己精算は不可",
     "disposition_kind": "SUPPLEMENTARY_SETTLEMENT",
     "supplementary_settlement_id": stl_d})
check("RW2-M06d the obligation's own settlement is not a disposition",
      status == 422, str(status) + str(body)[:200])
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_d}/resolve",
    {"bearer": "BANK_FEE", "note": "銀行手数料として確定",
     "disposition_kind": "BANK_FEE_WAIVER",
     "evidence_file_id": _evidence_file})
ob_d2 = obligation_of(stl_d)
check("RW2-M06e evidence-backed disposition forms P_d and confirms",
      status == 200 and ob_d2["status"] == "CONFIRMED"
      and ob_d2["dimensions"]["difference_resolved"] == 10000
      and sql("SELECT COUNT(*) FROM remittance_difference_dispositions "
              f"WHERE difference_id={diff_d}") == "1",
      str(status) + str(body)[:240])

# --- unbacked RESOLVED (legacy-style row) is NOT P_d and gates imports
_c, stl_e, _b = build_finalized_settlement(
    "RW2E", 40000, month="2027-04-01", pay_date="2027/04/20",
    account_id=account_id, profile_id=profile_id)
ob_e = obligation_of(stl_e)
status, batch_e = draft(ob_e["id"])
attempt_e = batch_e["lines"][0]["id"]
import_result([{"attempt_id": attempt_e, "result": "SUCCEEDED",
                "actual_amount": 30000, "debit_confirmed": True}])
diff_e = int(sql("SELECT id FROM remittance_differences "
                 f"WHERE obligation_id={ob_e['id']} AND status='OPEN'"))
sql(f"""UPDATE remittance_differences SET status='RESOLVED',
        bearer='COMPANY' WHERE id={diff_e}""")
ob_e2 = obligation_of(stl_e)
check("RW2-M06f unbacked RESOLVED counts as anomaly, never as P_d",
      ob_e2["dimensions"]["difference_resolved"] == 0
      and ob_e2["dimensions"]["difference_resolved_unbacked"] == 10000,
      str(ob_e2["dimensions"]))
status, body = import_lines([{
    "attempt_id": attempt_e, "result": "RETURNED",
    "actual_amount": 30000, "debit_confirmed": False}],
    etype="RETURN_NOTICE")
check("RW2-M06g conservation gate refuses imports touching an "
      "obligation with an unbacked resolution (rolled back)",
      status == 422
      and sql(f"SELECT result FROM remittance_attempts "
              f"WHERE id={attempt_e}") == "SUCCEEDED",
      str(status) + str(body)[:200])

# =====================================================================
# M-39: approval binding, regeneration, download gate, cancel.
# =====================================================================
_c, stl_f, _b = build_finalized_settlement(
    "RW2F", 45000, month="2027-04-01", pay_date="2027/04/21",
    account_id=account_id, profile_id=profile_id)
ob_f = obligation_of(stl_f)
status, batch_f = draft(ob_f["id"])
batch_f_id = batch_f["id"]
exec1.call("POST", f"{G103}/remittance-batches/{batch_f_id}/approve", {})
status, gen = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_f_id}/generate-file", {})
check("RW2-M39a file generated under approval binding",
      status == 200 and gen["file_hash"], str(status) + str(gen)[:200])
file_id_f, file_hash_f = gen["file_id"], gen["file_hash"]
sql(f"""UPDATE remittance_batches SET version_hash='{'0' * 64}'
        WHERE id={batch_f_id}""")
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_f_id}/generate-file", {})
check("RW2-M39b tampered approval hash blocks regeneration",
      status == 409, str(status) + str(body)[:200])
status, view = finance.call("GET", f"{G103}/remittance-batches/{batch_f_id}")
sql(f"""UPDATE remittance_batches SET version_hash='{view['content_hash']}'
        WHERE id={batch_f_id}""")
status, gen2 = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_f_id}/generate-file", {})
check("RW2-M39c regeneration with intact approval is idempotent, "
      "file reference unchanged",
      status == 200 and gen2.get("idempotent") is True
      and gen2["file_id"] == file_id_f, str(gen2)[:200])
clear_step_up()
status, body = exec1.call("GET", f"{G103}/remittance-batches/{batch_f_id}/file")
check("RW2-M39d download without step-up is refused 403",
      status == 403, str(status) + str(body)[:200])
step_up()
status, dl = exec1.call("GET", f"{G103}/remittance-batches/{batch_f_id}/file")
raw = base64.b64decode(dl["content_base64"]) if status == 200 else b""
check("RW2-M39e download with step-up delivers bytes whose hash "
      "matches the batch record, exposure persisted",
      status == 200
      and hashlib.sha256(raw).hexdigest() == file_hash_f
      and sql(f"SELECT exposed_by IS NOT NULL FROM remittance_batches "
              f"WHERE id={batch_f_id}") == "1",
      str(status) + str(dl)[:200])
status, body = exec1.call("GET", f"{G103}/remittance-batches/{batch_f_id}/file")
check("RW2-M39f step-up is consumed: second download refused 403",
      status == 403, str(status) + str(body)[:200])

# --- tampered file bytes block submit and download --------------------
_c, stl_g, _b = build_finalized_settlement(
    "RW2G", 20000, month="2027-04-01", pay_date="2027/04/22",
    account_id=account_id, profile_id=profile_id)
ob_g = obligation_of(stl_g)
status, batch_g = draft(ob_g["id"])
batch_g_id = batch_g["id"]
exec1.call("POST", f"{G103}/remittance-batches/{batch_g_id}/approve", {})
status, gen_g = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_g_id}/generate-file", {})
storage_key = sql("SELECT storage_key FROM stored_files "
                  f"WHERE id={gen_g['file_id']}")
storage_dir = subprocess.run(
    ["docker", "exec", "g103test-app", "printenv",
     "ATTACHMENT_STORAGE_DIR"], capture_output=True, text=True).stdout.strip() \
    or "/app/attachments"
subprocess.run(["docker", "exec", "g103test-app", "sh", "-c",
                f"printf x >> {storage_dir}/{storage_key}"],
               check=True, capture_output=True, text=True)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_g_id}/submit",
    {"bank_reference": "RW2-TAMPER"})
check("RW2-M39g submit refuses when the file bytes no longer match",
      status == 422, str(status) + str(body)[:200])
step_up()
status, body = exec1.call("GET", f"{G103}/remittance-batches/{batch_g_id}/file")
check("RW2-M39h download refuses when the file bytes no longer match",
      status == 422 and "content_base64" not in body,
      str(status) + str(body)[:200])

# --- cancel clears the file reference; cancelled never downloads -------
_c, stl_h, _b = build_finalized_settlement(
    "RW2H", 15000, month="2027-04-01", pay_date="2027/04/23",
    account_id=account_id, profile_id=profile_id)
ob_h = obligation_of(stl_h)
status, batch_h = draft(ob_h["id"])
batch_h_id = batch_h["id"]
exec1.call("POST", f"{G103}/remittance-batches/{batch_h_id}/approve", {})
status, gen_h = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_h_id}/generate-file", {})
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_h_id}/cancel",
    {"reason": "RW2 M-39 取消検証"})
check("RW2-M39i cancel clears the file reference and deletes the file",
      status == 200
      and sql(f"SELECT file_id IS NULL FROM remittance_batches "
              f"WHERE id={batch_h_id}") == "1"
      and sql(f"SELECT status FROM stored_files "
              f"WHERE id={gen_h['file_id']}") == "DELETED",
      str(status) + str(body)[:200])
step_up()
status, body = exec1.call("GET", f"{G103}/remittance-batches/{batch_h_id}/file")
check("RW2-M39j a cancelled batch never delivers its file",
      status in (409, 422) and "content_base64" not in body,
      str(status) + str(body)[:200])

# =====================================================================
# M-38: destination version is chosen by the settlement month's
# effective date (never simply the newest ACTIVE), and the payout
# account must actually hold the contract's eligible funds.
# =====================================================================
future_dest = make_destination(PAYEE_PARTY, "ﾐﾗｲﾀﾛｳ",
                               number="7654399",
                               effective_from="2027-06-01")
_c, stl_nov, _b = build_finalized_settlement(
    "RW2N", 50000, month="2027-04-01", pay_date="2027/04/24",
    account_id=account_id, profile_id=profile_id)
ob_nov = obligation_of(stl_nov)
expected_nov = int(sql(
    f"""SELECT id FROM remittance_destinations
        WHERE payee_party_id={PAYEE_PARTY} AND status='ACTIVE'
          AND effective_from<='2027-04-30'
        ORDER BY effective_from DESC, destination_version DESC LIMIT 1"""))
check("RW2-M38a April obligation uses the version effective in "
      "April, not the newest ACTIVE version",
      ob_nov["payee_destination_id"] == expected_nov
      and ob_nov["payee_destination_id"] != future_dest,
      str(ob_nov["payee_destination_id"]) + " vs " + str(expected_nov))
_c, stl_jan, _b = build_finalized_settlement(
    "RW2J", 50000, month="2027-06-01", pay_date="2027/06/16",
    account_id=account_id, profile_id=profile_id)
ob_jan = obligation_of(stl_jan)
check("RW2-M38b June obligation uses the version effective "
      "2027-06-01",
      ob_jan["payee_destination_id"] == future_dest,
      str(ob_jan["payee_destination_id"]) + " vs " + str(future_dest))

# --- funds qualification: an UNVERIFIABLE obligation freezes new
# obligation generation (section 7.1 gate table), and the section 9.2
# pool is recomputed inside the finalize transaction (M-38). --------
contract_q = clone_contract("RW2Q")
plan_q = make_plan("B4RW2Q", 1, "0.050000")
set_terms(contract_q, plan_q, plan_snapshot(plan_q, "B4RW2Q"))
charge_q = clone_charge(contract_q, 300000, "2027-04-01", "RW2Q")
pay_q, _t = make_payment(account_id, profile_id, "TXN-RW2-Q",
                         "2027/04/27", 300000, TENANT_NAME)
attribute(pay_q, contract_q)
allocate(pay_q, charge_q, 300000)
status, stl_q = finance.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": contract_q, "period_month": "2027-04-01"})
stl_q_id = stl_q["id"]
finance.call("POST", f"{G103}/settlements/{stl_q_id}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl_q_id}/approve", {})

def opening_import(payload):
    """M-32 (RW-5) lifecycle driver (same as the cutover suite)."""
    items = payload["items"]
    control = {"count": len(items),
               "amount": sum(int(i["amount"]) for i in items)}
    status, body = finance.call("POST", f"{G103}/opening-imports",
                                {**payload, "control_totals": control})
    assert status == 201, (status, body)
    batch_id = body["batch_id"]
    s2, b2 = finance.call(
        "POST", f"{G103}/opening-imports/{batch_id}/validate", {})
    assert s2 == 200, (s2, b2)
    s3, b3 = exec1.call(
        "POST", f"{G103}/opening-imports/{batch_id}/confirm", {})
    assert s3 == 201, (s3, b3)
    return s3, b3

status, body = opening_import({
    "batch_code": "RW2-OPEN-Q",
    "items": [{"source_identity_key": "rw2:OPENING_OBLIGATION:Q1",
               "object_category": "OPENING_REMITTANCE_UNKNOWN",
               "amount": 10000, "management_contract_id": contract_q,
               "settlement_month": "2026-10-01",
               "payee_party_id": PAYEE_PARTY, "bank_code": "0030",
               "branch_code": "030", "bank_account_type": "ORDINARY",
               "bank_account_number": "7654321",
               "bank_account_holder": "ﾔﾏﾀﾞﾀﾛｳ",
               "fund_account_id": account_id}]})
check("RW2-M38c UNVERIFIABLE opening obligation imported for the "
      "contract", status == 201
      and body["totals"]["posted_count"] == 1,
      str(status) + str(body)[:240])
status, body = finance.call(
    "POST", f"{G103}/settlements/{stl_q_id}/finalize", {})
check("RW2-M38d finalize refused after the UNVERIFIABLE obligation "
      "appears (approval invalidated by the changed source facts)",
      status == 422, str(status) + str(body)[:240])
# Re-generating the draft after the import puts the freeze into the
# settlement's own gate snapshot: submit (formal calculation) must
# now be refused by the UNVERIFIABLE gate itself.
finance.call("POST", f"{G103}/settlements/generate",
             {"management_contract_id": contract_q,
              "period_month": "2027-04-01"})
status, body = finance.call(
    "POST", f"{G103}/settlements/{stl_q_id}/submit", {})
check("RW2-M38e submit refused while an UNVERIFIABLE obligation "
      "freezes the contract (gate re-verified from live facts)",
      status == 422
      and any("UNVERIFIABLE" in b for b in blockers_of(body)),
      str(status) + str(body)[:240])
check("RW2-M38f the settlement did NOT finalize and no obligation "
      "was generated (atomic refusal)",
      sql(f"SELECT status FROM owner_settlements "
          f"WHERE id={stl_q_id}") != "FINALIZED"
      and obligation_of(stl_q_id) is None)
sql("""UPDATE remittance_obligations SET debit_evidence_status=
       'DEBIT_CONFIRMED' WHERE settlement_id IN
       (SELECT id FROM owner_settlements
        WHERE management_contract_id=""" + str(contract_q) + """)
       AND status='UNKNOWN'""")
finance.call("POST", f"{G103}/settlements/generate",
             {"management_contract_id": contract_q,
              "period_month": "2027-04-01"})
finance.call("POST", f"{G103}/settlements/{stl_q_id}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl_q_id}/approve", {})
status, body = finance.call(
    "POST", f"{G103}/settlements/{stl_q_id}/finalize", {})
check("RW2-M38g finalize succeeds once the freeze is lifted, and "
      "the obligation is generated",
      status == 200 and obligation_of(stl_q_id) is not None,
      str(status) + str(body)[:240])

finish()
