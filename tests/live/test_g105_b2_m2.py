"""G1-05 B2 M-2 live suite: PATCH-03-02 execution_blocks gate wired
into the real g103 remittance entrances.

Points covered (spec 3.5 / PATCH-03-02 / PATCH-03-08):
 INSTRUCT  batch draft refuses (409) while an ACTIVE block exists
 EXECUTE   generate-file / first file download / submit registration
 RESUBMIT  resend refuses (409)
 RESULT_PROCESS result registration itself is NOT blocked: the bank
           fact is recorded as-is and the response carries the
           "execution_blocks_active" disclosure key (always present).

Stack: g103test (127.0.0.1:18299, DB sb_g103), b4harness fixtures.
Blocks are planted / released by direct SQL (test_g105_b2 precedent).
Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
activate_cutover()
account_id = make_account("M2-GATE")
profile_id = make_profile()
_existing_dest = sql("SELECT id FROM remittance_destinations "
                     f"WHERE payee_party_id={PAYEE_PARTY} "
                     "AND status='ACTIVE' ORDER BY id LIMIT 1")
dest_id = int(_existing_dest) if _existing_dest else \
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
sql("""UPDATE remittance_destinations
        SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
        WHERE id=""" + str(dest_id) + " AND bank_name_kana IS NULL")

_block_seq = [930000]


def set_block(obligation_id):
    _block_seq[0] += 1
    sql("INSERT INTO execution_blocks (tenant_id, block_id, obligation_id, "
        "reason, status, basis_ref, set_by, set_at, created_by, updated_by, "
        "created_actor_type) VALUES (1, " + str(_block_seq[0]) + ", "
        + str(obligation_id) + ", 'RESULT_UNCONFIRMED', 'ACTIVE', "
        "'record:m2-gate', 3, NOW(6), 3, 3, 'USER')")
    return int(sql("SELECT id FROM execution_blocks WHERE block_id="
                   + str(_block_seq[0])))


def release_block(block_row_id):
    sql("UPDATE execution_blocks SET status='RELEASED', released_by=4, "
        "released_at=NOW(6), release_reason='M2テスト解除' "
        f"WHERE id={block_row_id}")


def step_up():
    sql("""UPDATE auth_sessions SET step_up_at =
           DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)
           WHERE user_id=4 AND revoked_at IS NULL""")


def draft(oid):
    return finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account_id, "transfer_date": "2026-11-25",
        "obligation_ids": [oid]})


def obligation_status(oid):
    return sql(f"SELECT status FROM remittance_obligations WHERE id={oid}")


def attempt_count(oid):
    return sql("SELECT COUNT(*) FROM remittance_attempts "
               f"WHERE obligation_id={oid}")


def drive_to_submitted(tag, amount, pay_date):
    _c, stl, _b = build_finalized_settlement(
        tag, amount, pay_date=pay_date, account_id=account_id,
        profile_id=profile_id)
    ob = obligation_of(stl)
    s, batch = draft(ob["id"])
    assert s == 201, (s, batch)
    s, b = exec1.call(
        "POST", f"{G103}/remittance-batches/{batch['id']}/approve", {})
    assert s == 200, (s, b)
    s, b = finance.call(
        "POST", f"{G103}/remittance-batches/{batch['id']}/generate-file", {})
    assert s == 200, (s, b)
    s, b = finance.call(
        "POST", f"{G103}/remittance-batches/{batch['id']}/submit",
        {"bank_reference": f"BANK-REF-{tag}"})
    assert s == 200, (s, b)
    return ob["id"], batch["id"], batch["lines"][0]["id"]


# --- A: INSTRUCT (batch draft) ---------------------------------------------
_c, stl_a, _b = build_finalized_settlement(
    "M2A", 50000, pay_date="2026/11/16", account_id=account_id,
    profile_id=profile_id)
ob_a = obligation_of(stl_a)
oid_a = ob_a["id"]
blk_a = set_block(oid_a)
status, body = draft(oid_a)
check("M2-A1a ACTIVE block: batch draft refused 409 (INSTRUCT gate)",
      status == 409, f"{status} {str(body)[:200]}")
check("M2-A1b refused draft left no attempt and obligation still OPEN",
      attempt_count(oid_a) == "0" and obligation_status(oid_a) == "OPEN",
      f"attempts={attempt_count(oid_a)} status={obligation_status(oid_a)}")
release_block(blk_a)
status, batch_a = draft(oid_a)
check("M2-A2 after release the same obligation drafts 201 (positive)",
      status == 201, f"{status} {str(batch_a)[:200]}")

# --- B: EXECUTE (generate / first download / submit) ------------------------
_c, stl_b, _b = build_finalized_settlement(
    "M2B", 60000, pay_date="2026/11/17", account_id=account_id,
    profile_id=profile_id)
ob_b = obligation_of(stl_b)
oid_b = ob_b["id"]
status, batch_b = draft(oid_b)
assert status == 201, (status, batch_b)
attempt_b = batch_b["lines"][0]["id"]
batch_b = batch_b["id"]
status, body = exec1.call(
    "POST", f"{G103}/remittance-batches/{batch_b}/approve", {})
assert status == 200, (status, body)
blk_b = set_block(oid_b)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_b}/generate-file", {})
check("M2-B1a ACTIVE block: generate-file refused 409 (EXECUTE gate)",
      status == 409, f"{status} {str(body)[:200]}")
check("M2-B1b refused generation left batch APPROVED with no file",
      sql(f"SELECT batch_status FROM remittance_batches WHERE id={batch_b}")
      == "APPROVED"
      and sql(f"SELECT file_id IS NULL FROM remittance_batches "
              f"WHERE id={batch_b}") == "1")
release_block(blk_b)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_b}/generate-file", {})
check("M2-B2 after release generate-file succeeds 200 (positive)",
      status == 200 and body.get("file_hash"), f"{status} {str(body)[:200]}")
blk_b2 = set_block(oid_b)
step_up()
status, body = exec1.call("GET", f"{G103}/remittance-batches/{batch_b}/file")
check("M2-B3a ACTIVE block: first file download refused 409 (EXECUTE gate)",
      status == 409, f"{status} {str(body)[:200]}")
check("M2-B3b refused download recorded no exposure",
      sql(f"SELECT exposed_at IS NULL FROM remittance_batches "
          f"WHERE id={batch_b}") == "1")
release_block(blk_b2)
step_up()
status, body = exec1.call("GET", f"{G103}/remittance-batches/{batch_b}/file")
check("M2-B4a after release download succeeds 200 (positive)",
      status == 200 and body.get("content_base64"),
      f"{status} {str(body)[:160]}")
check("M2-B4b successful first download persisted exposure",
      sql(f"SELECT exposed_at IS NOT NULL FROM remittance_batches "
          f"WHERE id={batch_b}") == "1")
blk_b3 = set_block(oid_b)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_b}/submit",
    {"bank_reference": "BANK-REF-M2B"})
check("M2-B5a ACTIVE block: submit registration refused 409 (EXECUTE gate)",
      status == 409, f"{status} {str(body)[:200]}")
check("M2-B5b refused submit left batch GENERATED",
      sql(f"SELECT batch_status FROM remittance_batches WHERE id={batch_b}")
      == "GENERATED")
release_block(blk_b3)
status, body = finance.call(
    "POST", f"{G103}/remittance-batches/{batch_b}/submit",
    {"bank_reference": "BANK-REF-M2B"})
check("M2-B6 after release submit succeeds 200 (positive)",
      status == 200 and body.get("batch_status") == "SUBMITTED",
      f"{status} {str(body)[:200]}")

# --- C0: import disclosure key present (empty) without any block ------------
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE",
    "lines": [{"attempt_id": attempt_b, "result": "NOT_EXECUTED",
               "actual_amount": 0, "debit_confirmed": False}]})
check("M2-C0 import without block: 201 and execution_blocks_active == []",
      status == 201 and body.get("execution_blocks_active") == [],
      f"{status} {str(body)[:240]}")

# --- C: RESULT_PROCESS exemption + RESUBMIT gate -----------------------------
oid_c, batch_c, attempt_c = drive_to_submitted("M2C", 70000, "2026/11/18")
blk_c = set_block(oid_c)
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE",
    "lines": [{"attempt_id": attempt_c, "result": "NOT_EXECUTED",
               "actual_amount": 0, "debit_confirmed": False}]})
check("M2-C1a ACTIVE block does NOT block result registration (201)",
      status == 201, f"{status} {str(body)[:240]}")
check("M2-C1b bank fact recorded as-is: attempt NOT_EXECUTED, "
      "obligation FAILED",
      sql(f"SELECT result FROM remittance_attempts WHERE id={attempt_c}")
      == "NOT_EXECUTED" and obligation_status(oid_c) == "FAILED",
      f"result={sql(f'SELECT result FROM remittance_attempts WHERE id={attempt_c}')} "
      f"status={obligation_status(oid_c)}")
active = body.get("execution_blocks_active") if isinstance(body, dict) else None
check("M2-C1c response discloses the ACTIVE block for the touched obligation",
      isinstance(active, list) and len(active) == 1
      and active[0].get("obligation_id") == oid_c
      and "RESULT_UNCONFIRMED" in (active[0].get("reasons") or []),
      str(active)[:240])
before = attempt_count(oid_c)
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{oid_c}/resend",
    {"amount": 70000, "transfer_date": "2026-11-26"})
check("M2-C2a ACTIVE block: resend refused 409 (RESUBMIT gate)",
      status == 409, f"{status} {str(body)[:200]}")
check("M2-C2b refused resend created no new attempt",
      attempt_count(oid_c) == before,
      f"before={before} after={attempt_count(oid_c)}")
release_block(blk_c)
status, body = finance.call(
    "POST", f"{G103}/remittance-obligations/{oid_c}/resend",
    {"amount": 70000, "transfer_date": "2026-11-26"})
check("M2-C3 after release resend succeeds 201 (positive)",
      status == 201 and body.get("attempt_id"), f"{status} {str(body)[:200]}")

finish()
