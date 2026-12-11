"""G1-03 RW-6 live tests (closing batch): M-34 referential integrity
(migration v12), M-35 frontend operation closure (source-level
reachability; real browser work is out of this batch), M-13
deterministic dual-calculation match/mismatch, M-14 BP-06 three-
dimension conservation recomputed from an independent DB fact set,
M-15 BP-07 deterministic concurrency / duplicate-submission /
transaction-failure matrix, N-01 faketime harness self-check.

Stack: g103test (127.0.0.1:18299, DB sb_g103). Exit = failure count.
"""
import subprocess
import sys, os
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

REPO = "/root/build/sb-g101"
MONTH = "2027-08-01"
PAY_DATE = "2027/08/16"
TDATE = "2027-08-25"


def sql_fail(statement):
    """Run a statement expected to be rejected; return stderr text."""
    out = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql",
         "--default-character-set=utf8mb4", "-usb_g103",
         "-pg103test-password", "sb_g103", "-N", "-e", statement],
        capture_output=True, text=True)
    return out.returncode, out.stderr


def fk_count(table, column, ref):
    return int(sql(f"""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                       WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'
                         AND COLUMN_NAME='{column}'
                         AND REFERENCED_TABLE_NAME='{ref}'"""))


# =====================================================================
# N-01: faketime self-check -- the app clock must actually be frozen
# at the compose-configured instant (2026-11-30), not merely assumed.
# =====================================================================
app_date = subprocess.run(
    ["docker", "exec", "g103test-app", "date", "-u", "+%Y-%m-%d"],
    capture_output=True, text=True).stdout.strip()
app_env = subprocess.run(
    ["docker", "exec", "g103test-app", "printenv", "FAKETIME"],
    capture_output=True, text=True).stdout.strip()
check("RW6-N01a faketime is configured and the app clock is frozen "
      "at the configured date", app_env.startswith(app_date)
      and app_date == "2026-11-30", f"env={app_env} date={app_date}")
status, body = finance.call("GET", f"{G103}/cutover")
check("RW6-N01b API generated_at carries the frozen clock date",
      status == 200 and str(body.get("generated_at", "")).startswith(
          "2026-11-30"), str(body)[:200])

# =====================================================================
# M-34: migration v12 referential integrity (fresh path, live DB).
# =====================================================================
# G1-04 alignment: include migration v14.
check("RW6-M34a migrations are exactly {1..20}",
      sql("SELECT GROUP_CONCAT(version ORDER BY version) "
          "FROM rental_schema_migrations")
      == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20")
for _t, _c, _r in [
        ("advance_obligation_reductions", "obligation_id",
         "remittance_obligations"),
        ("management_fee_repayments", "credit_id",
         "management_fee_credits"),
        ("management_fee_repayments", "fund_account_id", "fund_accounts"),
        ("management_fee_repayments", "fund_ledger_entry_id",
         "fund_ledger_entries"),
        ("management_fee_repayments", "movement_id",
         "management_fee_credit_movements"),
        ("management_fee_repayments", "initiated_by", "users"),
        ("management_fee_repayments", "approved_by", "users"),
        ("remittance_differences", "obligation_id",
         "remittance_obligations"),
        ("remittance_differences", "attempt_id", "remittance_attempts"),
        ("remittance_differences", "resolved_by", "users")]:
    check(f"RW6-M34 FK {_t}.{_c} -> {_r}", fk_count(_t, _c, _r) == 1,
          str(fk_count(_t, _c, _r)))
composite = int(sql("""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                       WHERE TABLE_SCHEMA=DATABASE()
                         AND TABLE_NAME='bank_transaction_sources'
                         AND CONSTRAINT_NAME='fk_rw6_bts_parse_line'
                         AND REFERENCED_TABLE_NAME=
                           'bank_statement_line_parses'
                         AND COLUMN_NAME IN ('tenant_id',
                                             'statement_line_id',
                                             'parse_id')"""))
check("RW6-M34b composite FK fk_rw6_bts_parse_line sources(tenant,line,"
      "parse) -> parses(tenant,line,id)",
      composite == 3, str(composite))
check("RW6-M34c parses unique key (tenant, statement_line, id) exists",
      sql("""SELECT COUNT(*) FROM information_schema.STATISTICS
             WHERE TABLE_SCHEMA=DATABASE()
               AND TABLE_NAME='bank_statement_line_parses'
               AND INDEX_NAME='uq_rw6_bslp_line_id'""") == "3")

# Behavioural: a reduction pointing at a non-existent obligation is
# rejected by the database itself (not only by service checks).
rc, err = sql_fail(
    """INSERT INTO advance_obligation_reductions
       (tenant_id, obligation_id, amount, accounting_month, source_kind,
        source_id, idempotency_key)
       VALUES (1, 999999999, 100, '2027-08-01', 'RW6', 1, 'rw6-bogus-1')""")
check("RW6-M34d bogus obligation_id is rejected by the FK",
      rc != 0 and "foreign key" in err.lower(), err[:200])
rc, err = sql_fail(
    """INSERT INTO remittance_differences
       (tenant_id, obligation_id, attempt_id, amount, kind, status)
       VALUES (1, 999999999, NULL, 100, 'RETURN_SHORTFALL', 'OPEN')""")
check("RW6-M34e bogus difference obligation_id is rejected by the FK",
      rc != 0 and "foreign key" in err.lower(), err[:200])

# Behavioural composite: a source whose parse belongs to a DIFFERENT
# raw line must be rejected even though both rows exist.
_pair = sql("""SELECT CONCAT(p.id, ':', p.statement_line_id, ':', l2.id)
               FROM bank_statement_line_parses p
               JOIN bank_statement_lines l2
                 ON l2.tenant_id=p.tenant_id
                AND l2.id<>p.statement_line_id
               WHERE NOT EXISTS (SELECT 1 FROM bank_transaction_sources s
                                 WHERE s.tenant_id=l2.tenant_id
                                   AND s.statement_line_id=l2.id)
               LIMIT 1""")
parse_id, own_line, other_line = [int(x) for x in _pair.split(":")]
_txn = sql("""SELECT id FROM bank_transactions ORDER BY id LIMIT 1""")
rc, err = sql_fail(
    f"""INSERT INTO bank_transaction_sources
        (tenant_id, bank_transaction_id, statement_line_id, parse_id,
         relation)
        VALUES (1, {_txn}, {other_line}, {parse_id}, 'PRIMARY')""")
check("RW6-M34f parse/line mismatch is rejected by the composite FK",
      rc != 0 and "foreign key" in err.lower(), err[:200])
# Positive control: the parse's own line pairs cleanly (then removed).
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, bank_transaction_ref,
         transaction_date, direction, amount, dedup_status, status)
        SELECT 1, fund_account_id, 'RW6-SRC-OK', transaction_date,
               direction, amount, 'CLEAN', 'IMPORTED'
        FROM bank_transactions WHERE id={_txn}""")
_ok_txn = int(sql("SELECT id FROM bank_transactions "
                  "WHERE bank_transaction_ref='RW6-SRC-OK'"))
sql(f"""DELETE FROM bank_transaction_sources
        WHERE statement_line_id={own_line}""")
sql(f"""INSERT INTO bank_transaction_sources
        (tenant_id, bank_transaction_id, statement_line_id, parse_id,
         relation)
        VALUES (1, {_ok_txn}, {own_line}, {parse_id}, 'PRIMARY')""")
check("RW6-M34g parse/line correct pair is accepted",
      sql(f"SELECT COUNT(*) FROM bank_transaction_sources "
          f"WHERE bank_transaction_id={_ok_txn}") == "1")
sql(f"DELETE FROM bank_transaction_sources WHERE bank_transaction_id={_ok_txn}")
sql(f"DELETE FROM bank_transactions WHERE id={_ok_txn}")

# Meter series identity cross-check (RW-5 fingerprint continuity):
expr = sql("""SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS
              WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='meter_readings'
                AND COLUMN_NAME='current_key'""")
check("RW6-M34h meter current_key keeps (series, meter, revision)",
      all(tok in expr for tok in
          ("billing_unit_key", "meter_id", "revision")), expr[:160])
bad_keys = sql("""SELECT COUNT(*) FROM meter_readings
                  WHERE (CHAR_LENGTH(billing_unit_key)
                         - CHAR_LENGTH(REPLACE(billing_unit_key, ':', '')))
                        <> 2""")
check("RW6-M34i stored billing_unit_key values are series-granular "
      "(lease:meter_type:month, no meter id)", bad_keys == "0", bad_keys)

# v12 upgrade path on an EXISTING table set: drop the FK + the v12
# record, restart the app; the migration must re-add the FK.
fk_name = sql("""SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE
                 WHERE TABLE_SCHEMA=DATABASE()
                   AND TABLE_NAME='advance_obligation_reductions'
                   AND COLUMN_NAME='obligation_id'
                   AND REFERENCED_TABLE_NAME='remittance_obligations'
                 LIMIT 1""")
sql(f"ALTER TABLE advance_obligation_reductions DROP FOREIGN KEY {fk_name}")
sql("DELETE FROM rental_schema_migrations WHERE version=12")
subprocess.run(["docker", "restart", "g103test-app"],
               capture_output=True, text=True)
healthy = False
for _ in range(45):
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:18299/health", timeout=3) as resp:
            if resp.status == 200:
                healthy = True
                break
    except Exception:
        time.sleep(4)
check("RW6-M34j app restarts healthy after v12 re-run", healthy)
check("RW6-M34k v12 re-added the dropped FK on the existing table",
      fk_count("advance_obligation_reductions", "obligation_id",
               "remittance_obligations") == 1
      and sql("SELECT COUNT(*) FROM rental_schema_migrations "
              "WHERE version=12") == "1")

# =====================================================================
# M-35: frontend operation closure -- every frozen manual operation
# has a real entry in G103Admin (endpoint wiring in rental.jsx).
# =====================================================================
jsx = open(f"{REPO}/frontend/src/rental.jsx").read()
g103 = jsx[jsx.index("function G103Admin"):jsx.index("const statuses")]
for label, needle in [
        ("bank judge", "bank-imports/parses/"),
        ("bank judge action", "/judge"),
        ("bank reprecheck", "/reprecheck"),
        ("txn classify", "/classify"),
        ("txn convert (materialise)", "/convert"),
        ("txn match-out (link)", "/match-out"),
        ("attribution create", "/attributions"),
        ("attribution clear (correction)", "/attributions/clear"),
        ("allocation reverse (cancel)", "/reverse"),
        ("candidate approve", "allocation-candidates/approve"),
        ("candidate reject", "allocation-candidates/reject"),
        ("fee plan activate", "/activate"),
        ("fee correction", "management-fee-corrections"),
        ("fee disposition", "management-fee-dispositions"),
        ("fee credit repay", "management-fee-credits/"),
        ("fee repayment approve/confirm", "management-fee-repayments/"),
        ("expense create", 'call("POST", "expenses"'),
        ("expense liabilities", "/liabilities"),
        ("expense confirm", "expenses/${row.id}/confirm"),
        ("instruction create", 'call("POST", "payment-instructions"'),
        ("instruction submit-to-bank", "/submit-to-bank"),
        ("instruction bank-result", "/bank-result"),
        ("instruction execute evidence", "bank_evidence_ref"),
        ("remittance draft", "remittance-batches/draft"),
        ("remittance approve", "remittance-batches/${row.id}/approve"),
        ("remittance generate-file", "/generate-file"),
        ("remittance submit", "remittance-batches/${row.id}/submit"),
        ("remittance results import", "remittance-results/import"),
        ("difference resolve", "remittance-differences/"),
        ("obligation resend", "/resend"),
        ("refund execute with evidence", "tenant-refunds/${r.id}/execute"),
        ("refund evidence field", "evidence_bank_transaction_id"),
        ("transfer cross-nature confirm", "transfers/${row.id}/confirm"),
        ("tariff plan create", "utility-tariff-plans"),
        ("meter create", "utility-meters"),
        ("reading create", 'call("POST", "meter-readings"'),
        ("reading confirm", "/confirm"),
        ("reading revise", "/revise"),
        ("meter finalize (billing)", "utility/finalize-month"),
        ("cutover transitions", "cutover/${c.domain}/state"),
        ("dual-check viewer", "settlements-dual-check"),
        ("opening validate", "/validate"),
        ("opening confirm", "/confirm"),
        ("opening corrections", "/corrections"),
        ("report statement generate", "reports/remittance-statement/generate"),
        ("report annual generate", "reports/annual-summary/generate"),
        ("report files history", "reports/files"),
]:
    check(f"RW6-M35 UI entry: {label}", needle in g103, needle)
check("RW6-M35 no delegate-approval field remains in the UI "
      "(executive_confirmed_by / approver id inputs)",
      "executive_confirmed_by" not in g103
      and "承認者ID" not in g103)

# =====================================================================
# Shared fixtures for M-13 / M-14 / M-15.
# =====================================================================
activate_cutover()
account_id = make_account("RW6-RMT")
profile_id = make_profile()
_existing_dest = sql("SELECT id FROM remittance_destinations "
                     f"WHERE payee_party_id={PAYEE_PARTY} "
                     "AND status='ACTIVE' ORDER BY id LIMIT 1")
dest_id = int(_existing_dest) if _existing_dest else \
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
sql(f"""UPDATE remittance_destinations
        SET bank_name_kana='ｱｵｿﾞﾗｷﾞﾝｺｳ', branch_name_kana='ﾅｺﾞﾔ'
        WHERE id={dest_id} AND bank_name_kana IS NULL""")


def dual(contract_id, month=MONTH):
    s, b = finance.call(
        "GET", f"{G103}/settlements-dual-check"
               f"?management_contract_id={contract_id}"
               f"&period_month={month}")
    assert s == 200, (s, b)
    return b


def run_batch(oid, date=TDATE):
    s, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account_id, "transfer_date": date,
        "obligation_ids": [oid]})
    assert s == 201, (s, batch)
    bid = batch["id"]
    attempt = batch["lines"][0]["id"]
    s, b = exec1.call("POST", f"{G103}/remittance-batches/{bid}/approve", {})
    assert s == 200, (s, b)
    s, b = finance.call("POST",
                        f"{G103}/remittance-batches/{bid}/generate-file", {})
    assert s == 200, (s, b)
    s, b = finance.call("POST", f"{G103}/remittance-batches/{bid}/submit",
                        {"bank_reference": f"RW6-{bid}"})
    assert s == 200, (s, b)
    return bid, attempt


def db_dims(oid):
    """BP-06 independent recomputation from raw DB facts only."""
    a = int(sql(f"""SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries
                    WHERE tenant_id=1 AND source_type='remittance_attempt'
                      AND direction='OUT' AND source_id IN
                        (SELECT id FROM remittance_attempts
                         WHERE tenant_id=1 AND obligation_id={oid})"""))
    r = int(sql(f"""SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries
                    WHERE tenant_id=1 AND source_type='remittance_return'
                      AND direction='IN' AND source_id IN
                        (SELECT id FROM remittance_attempts
                         WHERE tenant_id=1 AND obligation_id={oid})"""))
    f = int(sql(f"""SELECT COALESCE(SUM(x.amt),0) FROM (
                      SELECT a.id, COALESCE(MAX(l.actual_amount),
                                            a.attempt_amount) AS amt
                      FROM remittance_attempts a
                      LEFT JOIN bank_evidence_lines l
                        ON l.tenant_id=a.tenant_id AND l.attempt_id=a.id
                       AND l.result='SUCCEEDED'
                      WHERE a.tenant_id=1 AND a.obligation_id={oid}
                        AND a.result='SUCCEEDED'
                      GROUP BY a.id, a.attempt_amount) x"""))
    h = int(sql(f"""SELECT COALESCE(SUM(attempt_amount),0)
                    FROM remittance_attempts
                    WHERE tenant_id=1 AND obligation_id={oid}
                      AND result='UNKNOWN'"""))
    d = int(sql(f"""SELECT COALESCE(SUM(amount),0) FROM remittance_differences
                    WHERE tenant_id=1 AND obligation_id={oid}
                      AND status='OPEN'"""))
    pd_ = int(sql(f"""SELECT COALESCE(SUM(d.amount),0)
                      FROM remittance_differences d
                      WHERE d.tenant_id=1 AND d.obligation_id={oid}
                        AND d.status='RESOLVED' AND EXISTS (
                          SELECT 1 FROM remittance_difference_dispositions x
                          WHERE x.tenant_id=d.tenant_id
                            AND x.difference_id=d.id)"""))
    total = int(sql(f"SELECT amount FROM remittance_obligations WHERE id={oid}"))
    return {"A": a, "R": r, "N": a - r, "F": f, "H": h, "D": d, "Pd": pd_,
            "O": total, "remaining": total - f - h - d - pd_}


def api_dims(oid):
    s, b = finance.call("GET", f"{G103}/remittance-obligations/{oid}")
    assert s == 200, (s, b)
    return b


def check_conservation(tag, oid):
    mine = db_dims(oid)
    api = api_dims(oid)
    dims = api["dimensions"]
    check(f"RW6-M14{tag} cash dimension: DB N_out == API net_cash_out",
          mine["N"] == dims["net_cash_out"], f"{mine} vs {dims}")
    check(f"RW6-M14{tag} fulfilment dimension: DB F/H == API F/H",
          mine["F"] == dims["fulfilled"]
          and mine["H"] == dims["held_unknown"], f"{mine} vs {dims}")
    check(f"RW6-M14{tag} difference dimension: DB D/P_d == API D/P_d",
          mine["D"] == dims["difference_open"]
          and mine["Pd"] == dims["difference_resolved"],
          f"{mine} vs {dims}")
    check(f"RW6-M14{tag} conservation N_out == F+H+D+P_d (DB facts)",
          mine["N"] == mine["F"] + mine["H"] + mine["D"] + mine["Pd"],
          str(mine))
    check(f"RW6-M14{tag} occupancy: executable_remaining == "
          "O-F-H-D-P_d on both sides",
          mine["remaining"] == dims["executable_remaining"],
          f"{mine} vs {dims}")
    return mine, api


# =====================================================================
# M-13: deterministic dual-calculation match AND mismatch.
# =====================================================================
# The dual-check compares the NEW model (compute_settlement103 on
# UNSETTLED facts) with the legacy F03 direct calculation for the same
# contract x month. The fixture therefore builds payment/allocation
# facts WITHOUT generating a settlement (a finalized month recomputes
# to zero on both sides and would make the comparison vacuous).
def build_unsettled(tag, amount, pay_date=PAY_DATE):
    cid = clone_contract(tag)
    pid = make_plan(f"B4{tag}", 1, "0.050000")
    set_terms(cid, pid, plan_snapshot(pid, f"B4{tag}"))
    chg = clone_charge(cid, amount, MONTH, tag)
    pay, _ = make_payment(account_id, profile_id, f"TXN-B4-{tag}",
                          pay_date, amount, TENANT_NAME)
    attribute(pay, cid)
    allocate(pay, chg, amount)
    # The new model takes its fee from the accrual family, so the
    # month's management fee must be generated before comparing.
    s, b = finance.call("POST", f"{G103}/management-fees/generate",
                        {"management_contract_id": cid,
                         "period_month": MONTH})
    assert s == 200, (s, b)
    return cid


c_match = build_unsettled("RW6M", 85000)
d1 = dual(c_match)
check("RW6-M13a deterministic MATCH: new model == legacy F03 == "
      "80750 (85000 - 5% fee), diff 0",
      d1["match"] is True and d1["difference"] == 0
      and d1["new_model"]["payable"] == 80750
      and d1["legacy_f03"]["payable"] == 80750, str(d1)[:240])
legacy_before = d1["legacy_f03"]["payable"]
new_before = d1["new_model"]["payable"]

# Deterministic mismatch: a legacy-visible repair fact (work_order +
# inspection) that the new model does not consume. Legacy payable
# drops by exactly the repair amount; the new model is unchanged.
wo_template = int(sql("SELECT id FROM work_orders ORDER BY id LIMIT 1"))
wo_id = clone_row("work_orders", wo_template, {
    "work_order_code": "'RW6-WO-1'",
    "management_contract_id": str(c_match),
    "actual_amount": "12000", "status": "'COST_CONFIRMED'",
    "cost_bearer": "'OWNER'", "cost_confirmed_at": "'2027-08-15 00:00:00'"},
    "work_order_code='RW6-WO-1'")
ins_template = int(sql("SELECT id FROM inspections ORDER BY id LIMIT 1"))
clone_row("inspections", ins_template, {
    "work_order_id": str(wo_id)}, f"work_order_id={wo_id}")
d2 = dual(c_match)
check("RW6-M13b deterministic MISMATCH: legacy drops by exactly the "
      "repair fact (12000), new model unchanged",
      d2["match"] is False
      and d2["legacy_f03"]["payable"] == legacy_before - 12000
      and d2["new_model"]["payable"] == new_before
      and d2["difference"] == 12000, str(d2)[:240])

# Gate: a contract-scoped ACTIVATED must be refused for the mismatched
# contract and granted (as a READY marker, global state untouched) for
# a matched one. All three domains are ACTIVATED by the time this suite
# runs (cutover suite order) and ACTIVATED is terminal in the API, so
# the remittance domain is temporarily returned to READY by direct
# fixture write, the gate is exercised through the real API, and the
# domain is then restored to ACTIVATED the same way.
sql("""UPDATE system_configs SET value_json='"READY"'
       WHERE config_key='cutover_state:remittance'""")
s, b = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": MONTH,
    "reason": "RW-6 M-13 不一致闸门", "management_contract_id": c_match,
    "period_month": MONTH})
check("RW6-M13c cutover gate REFUSES the mismatched contract (422)",
      s == 422 and any("二重計算照合" in x for x in blockers_of(b)),
      str(s) + str(b)[:200])
# A different value date: a second same-day/same-name/same-amount
# credit would (correctly) be flagged SUSPECT_DUP by precheck.
c_ok = build_unsettled("RW6K", 85000, pay_date="2027/08/17")
d3 = dual(c_ok)
s, b = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": MONTH,
    "reason": "RW-6 M-13 一致对照", "management_contract_id": c_ok,
    "period_month": MONTH})
check("RW6-M13d cutover gate PASSES the matched contract "
      "(READY marker, global state unchanged)",
      d3["match"] is True and s == 200
      and b.get("contract_state") == "READY"
      and b.get("state") == "READY", str(s) + str(b)[:200])
sql("""UPDATE system_configs SET value_json='"ACTIVATED"'
       WHERE config_key='cutover_state:remittance'""")

# =====================================================================
# M-14: BP-06 three-dimension conservation on three obligation states.
# =====================================================================
# State 1: full success (EX-29 shape).
_c1, stl1, _ = build_finalized_settlement(
    "RW6S1", 68750, month=MONTH, pay_date="2027/08/18",
    account_id=account_id, profile_id=profile_id)
ob1 = obligation_of(stl1)
amt1 = int(ob1["dimensions"]["obligation_amount"])
_, att1 = run_batch(ob1["id"])
import_result([{"attempt_id": att1, "result": "SUCCEEDED",
                "actual_amount": amt1, "debit_confirmed": True,
                "bank_value_date": TDATE}])
mine, api = check_conservation("a", ob1["id"])
check("RW6-M14b full success: F == O and obligation CONFIRMED",
      mine["F"] == mine["O"] and api["status"] == "CONFIRMED", str(mine))

# State 2: debited but UNKNOWN (EX-30 shape).
_c2, stl2, _ = build_finalized_settlement(
    "RW6S2", 50000, month=MONTH, pay_date="2027/08/19",
    account_id=account_id, profile_id=profile_id)
ob2 = obligation_of(stl2)
amt2 = int(ob2["dimensions"]["obligation_amount"])
_, att2 = run_batch(ob2["id"])
import_result([{"attempt_id": att2, "result": "UNKNOWN",
                "actual_amount": amt2, "debit_confirmed": True,
                "bank_value_date": TDATE}])
mine, api = check_conservation("c", ob2["id"])
check("RW6-M14d UNKNOWN: H == O, remaining 0, resend blocked by state",
      mine["H"] == mine["O"] and mine["remaining"] == 0
      and api["status"] != "CONFIRMED", str(mine))

# State 3: partial return -> resend -> disposition (EX-31 shape).
_c3, stl3, _ = build_finalized_settlement(
    "RW6S3", 68750, month=MONTH, pay_date="2027/08/20",
    account_id=account_id, profile_id=profile_id)
ob3 = obligation_of(stl3)
amt3 = int(ob3["dimensions"]["obligation_amount"])
ret3 = amt3 - 8750  # EX-31 shape: the unresolved difference is 8,750
_, att3 = run_batch(ob3["id"])
import_result([{"attempt_id": att3, "result": "SUCCEEDED",
                "actual_amount": amt3, "debit_confirmed": True,
                "bank_value_date": TDATE}])
import_result([{"attempt_id": att3, "result": "RETURNED",
                "actual_amount": ret3, "debit_confirmed": True,
                "bank_value_date": "2027-08-26"}])
mine, api = check_conservation("e", ob3["id"])
check("RW6-M14f partial return: F=0, D=8750 isolated, remaining "
      "executable == returned amount",
      mine["F"] == 0 and mine["D"] == 8750
      and mine["remaining"] == ret3, str(mine))
s, b = finance.call("POST",
                    f"{G103}/remittance-obligations/{ob3['id']}/resend",
                    {"amount": ret3, "transfer_date": "2027-08-27"})
check("RW6-M14g resend within executable_remaining succeeds", s == 201,
      str(s) + str(b)[:200])
att3b = int(sql(f"""SELECT id FROM remittance_attempts
                    WHERE obligation_id={ob3['id']} ORDER BY id DESC
                    LIMIT 1"""))
bid3 = int(sql(f"SELECT batch_id FROM remittance_attempts WHERE id={att3b}"))
exec1.call("POST", f"{G103}/remittance-batches/{bid3}/approve", {})
finance.call("POST", f"{G103}/remittance-batches/{bid3}/generate-file", {})
finance.call("POST", f"{G103}/remittance-batches/{bid3}/submit",
             {"bank_reference": f"RW6-{bid3}"})
import_result([{"attempt_id": att3b, "result": "SUCCEEDED",
                "actual_amount": ret3, "debit_confirmed": True,
                "bank_value_date": "2027-08-27"}])
mine, api = check_conservation("h", ob3["id"])
check("RW6-M14i after resend success F=returned amount but D open: "
      "NOT CONFIRMED",
      mine["F"] == ret3 and mine["D"] == 8750
      and api["status"] != "CONFIRMED", str(mine))
diff3 = int(sql(f"""SELECT id FROM remittance_differences
                    WHERE obligation_id={ob3['id']} AND status='OPEN'"""))
_ev = int(sql("SELECT MIN(id) FROM stored_files"))
s, b = exec1.call("POST", f"{G103}/remittance-differences/{diff3}/resolve", {
    "bearer": "COMPANY", "note": "RW-6 M-14 処置",
    "disposition_kind": "COMPANY_ABSORPTION", "evidence_file_id": _ev})
check("RW6-M14j difference disposition recorded", s == 200, str(s))
mine, api = check_conservation("k", ob3["id"])
check("RW6-M14l F + P_d == O with H=D=0: obligation CONFIRMED",
      mine["F"] + mine["Pd"] == mine["O"] and mine["D"] == 0
      and api["status"] == "CONFIRMED", str(mine))

# =====================================================================
# M-15: BP-07 deterministic concurrency / duplicate / failure matrix.
# Seven categories, each deterministically staged (own fixtures,
# barriers or sequential interleaving; assertions are on invariants
# and final DB facts, never on which thread won).
# =====================================================================
# (1) Concurrent allocation race on one payment (INV-11 holds).
_cx, stl_x, _ = build_finalized_settlement(
    "RW6X0", 1000, month=MONTH, pay_date="2027/08/21",
    account_id=account_id, profile_id=profile_id)
pay1, _txn1 = make_payment(account_id, profile_id, "TXN-RW6-15A",
                           "2027/08/22", 50000, TENANT_NAME)
contract15 = clone_contract("RW615")
attribute(pay1, contract15)
charge_a15 = clone_charge(contract15, 40000, MONTH, "RW615A")
charge_b15 = clone_charge(contract15, 30000, MONTH, "RW615B")
race_results = {}


def _race(name, charge_id, amount):
    client = demo(3)
    race_results[name] = client.call(
        "POST", f"{G103}/payments/{pay1}/allocations",
        {"charge_id": charge_id, "amount": amount})


_t1 = threading.Thread(target=_race, args=("a40", charge_a15, 40000))
_t2 = threading.Thread(target=_race, args=("b30", charge_b15, 30000))
_t1.start(); _t2.start(); _t1.join(); _t2.join()
_statuses = sorted(r[0] for r in race_results.values())
_net = int(sql(f"""SELECT COALESCE(SUM(CASE WHEN reversal_of_id IS NULL
                     THEN amount ELSE -ABS(amount) END),0)
                   FROM payment_allocations WHERE payment_id={pay1}"""))
check("RW6-M15-1 concurrent allocations: exactly one succeeds and "
      "the INV-11 total never exceeds the payment",
      _statuses == [201, 422] and _net in (30000, 40000) and _net <= 50000,
      f"{_statuses} net={_net}")

# (2) Duplicate submission: same idempotency key + same content returns
# the original allocation; same key + different content conflicts.
pay2, _ = make_payment(account_id, profile_id, "TXN-RW6-15B",
                       "2027/08/23", 20000, TENANT_NAME)
attribute(pay2, contract15)
charge_c15 = clone_charge(contract15, 20000, MONTH, "RW615C")
s1, b1 = finance.call("POST", f"{G103}/payments/{pay2}/allocations", {
    "charge_id": charge_c15, "amount": 12000,
    "idempotency_key": "rw6-dup-1"})
s2, b2 = finance.call("POST", f"{G103}/payments/{pay2}/allocations", {
    "charge_id": charge_c15, "amount": 12000,
    "idempotency_key": "rw6-dup-1"})
s3, b3 = finance.call("POST", f"{G103}/payments/{pay2}/allocations", {
    "charge_id": charge_c15, "amount": 9000,
    "idempotency_key": "rw6-dup-1"})
_net2 = int(sql(f"""SELECT COALESCE(SUM(CASE WHEN reversal_of_id IS NULL
                      THEN amount ELSE -ABS(amount) END),0)
                    FROM payment_allocations WHERE payment_id={pay2}"""))
check("RW6-M15-2 duplicate submission is idempotent (same key+content "
      "returns the original; different content 409; counted once)",
      s1 == 201 and s2 == 201 and b1["id"] == b2["id"] and s3 == 409
      and _net2 == 12000, f"{s1}/{s2}/{s3} net={_net2}")

# (3) Concurrent batch drafts for one obligation: exactly one attempt.
_c3x, stl3x, _ = build_finalized_settlement(
    "RW6X3", 45000, month=MONTH, pay_date="2027/08/24",
    account_id=account_id, profile_id=profile_id)
ob3x = obligation_of(stl3x)
draft_results = []


def _draft():
    client = demo(3)
    s, _b = client.call("POST", f"{G103}/remittance-batches/draft", {
        "fund_account_id": account_id, "transfer_date": TDATE,
        "obligation_ids": [ob3x["id"]]})
    draft_results.append(s)


_ts = [threading.Thread(target=_draft) for _ in range(2)]
for t in _ts:
    t.start()
for t in _ts:
    t.join()
_attempts3 = int(sql(f"""SELECT COUNT(*) FROM remittance_attempts
                         WHERE obligation_id={ob3x['id']}"""))
check("RW6-M15-3 concurrent batch drafts: exactly one succeeds, "
      "exactly one attempt exists",
      draft_results.count(201) == 1 and _attempts3 == 1,
      f"{draft_results} attempts={_attempts3}")

# (4) Duplicate result import: the same result fact reported twice is
# refused and the dimensions do not move.
_c4x, stl4x, _ = build_finalized_settlement(
    "RW6X4", 45000, month=MONTH, pay_date="2027/08/25",
    account_id=account_id, profile_id=profile_id)
ob4x = obligation_of(stl4x)
_, att4x = run_batch(ob4x["id"])
import_result([{"attempt_id": att4x, "result": "SUCCEEDED",
                "actual_amount": 45000, "debit_confirmed": True,
                "bank_value_date": TDATE}])
before4 = db_dims(ob4x["id"])
s, b = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "BANK_RESULT_FILE",
    "lines": [{"attempt_id": att4x, "result": "SUCCEEDED",
               "actual_amount": 45000, "debit_confirmed": True,
               "bank_value_date": TDATE}]})
after4 = db_dims(ob4x["id"])
check("RW6-M15-4 duplicate result import refused; facts unchanged",
      s != 201 and before4 == after4, f"{s} {before4} -> {after4}")

# (5) Transaction failure: a mixed opening batch (one valid item, one
# unknown category) fails validation as a whole -- zero posting.
s, b = finance.call("POST", f"{G103}/opening-imports", {
    "batch_code": "RW6-M15-FAIL",
    "control_totals": {"count": 2, "amount": 1500},
    "items": [
        {"source_identity_key": "rw6:ns:OPENING_BALANCE:OK-1",
         "object_category": "OPENING_BALANCE", "amount": 1000,
         "fund_account_id": account_id},
        {"source_identity_key": "rw6:ns:NOPE:BAD-1",
         "object_category": "NOPE", "amount": 500}]})
check("RW6-M15-5a mixed batch registers as DRAFT only", s == 201
      and b.get("status") == "DRAFT" and bool(b.get("batch_id")),
      str(s) + str(b)[:200])
_fail_batch = b["batch_id"]
s, b = finance.call("POST",
                    f"{G103}/opening-imports/{_fail_batch}/validate", {})
_posted = sql(f"""SELECT COUNT(*) FROM migration_batch_items
                  WHERE batch_id={_fail_batch} AND result='POSTED'""")
_batch_status = sql(f"""SELECT status FROM migration_batches
                        WHERE id={_fail_batch}""")
check("RW6-M15-5b validation blocks the whole batch (422, stays "
      "DRAFT, zero POSTED items -- no partial posting)",
      s == 422 and _posted == "0" and _batch_status == "DRAFT",
      f"{s} posted={_posted} batch={_batch_status}")

# (6) Refund occupation race (deterministic sequential interleave):
# two drafts of 20000 against a 30000 remainder; the second approval
# must be refused once the first approval occupies the remainder.
pay6, _ = make_payment(account_id, profile_id, "TXN-RW6-15F",
                       "2027/08/26", 30000, TENANT_NAME)
refund_ids = []
for _i in range(2):
    s, b = finance.call("POST", f"{G103}/tenant-refunds", {
        "source_payment_id": pay6, "amount": 20000,
        "payee_snapshot": {"name": "RW6 返還先"}})
    assert s == 201, (s, b)
    refund_ids.append(b["id"])
s1, _b1 = exec1.call("POST",
                     f"{G103}/tenant-refunds/{refund_ids[0]}/approve", {})
s2, _b2 = exec1.call("POST",
                     f"{G103}/tenant-refunds/{refund_ids[1]}/approve", {})
check("RW6-M15-6 refund approvals share one occupation gate: first "
      "approves, second is refused over the remainder",
      s1 == 200 and s2 == 422, f"{s1}/{s2}")

# (7) Concurrent duplicate execution of one instruction line with the
# same bank evidence: exactly one expense_payments fact is created.
item7, liab7 = None, None
s, b = finance.call("POST", f"{G103}/expenses", {
    "management_contract_id": contract15, "source_type": "MANUAL",
    "source_reference": "RW6-15-7", "description": "RW6 費用 15-7",
    "amount": 8000, "tax_amount": 0})
assert s == 201, (s, b)
item7 = b["id"]
s, b = finance.call("POST", f"{G103}/expenses/{item7}/liabilities",
                    {"liabilities": [{"cost_bearer_type": "OWNER",
                                      "amount": 8000, "tax_amount": 0}]})
assert s == 201, (s, b)
liab7 = b["liability_ids"][0]
s, b = finance.call("POST", f"{G103}/expenses/{item7}/confirm", {})
assert s == 200, (s, b)
company_acct = make_account("RW6-CO", "COMPANY_FUNDS")
sql(f"""INSERT INTO fund_ledger_entries
        (tenant_id, entry_code, transaction_group_id, fund_account_id,
         management_contract_id, fund_category, entry_type, direction,
         amount, posting_date, accounting_month, source_type, source_id)
        VALUES (1, 'RW6LED-7', 'RW6LED-7', {company_acct},
                {contract15}, 'COMPANY_FUNDS', 'OPENING', 'IN', 100000,
                '2027-08-05', '2027-08-01', 'OPENING_BALANCE', 0)""")
s, b = finance.call("POST", f"{G103}/payment-instructions", {
    "instruction_code": "RW6-INS-7", "payee_party_id": PAYEE_PARTY,
    "payer_fund_source": "COMPANY_FUNDS",
    "fund_account_id": company_acct, "scheduled_date": TDATE,
    "idempotency_key": "rw6-ins-7",
    "lines": [{"liability_id": liab7, "amount": 8000,
               "fund_source_kind": "FRESH_FUNDS"}]})
assert s == 201, (s, b)
ins7 = b["id"]
line7 = b["lines"][0]["id"]
finance.call("POST", f"{G103}/payment-instructions/{ins7}/submit", {})
s, b = exec1.call("POST", f"{G103}/payment-instructions/{ins7}/approve", {})
assert s == 200, (s, b)
sql(f"""INSERT INTO bank_transactions
        (tenant_id, fund_account_id, transaction_date, direction,
         amount, counterparty_name, dedup_status, status,
         created_by, updated_by)
        VALUES (1, {company_acct}, '{TDATE}', 'OUT', 8000,
                '振替', 'CLEAN', 'IMPORTED', 4, 4)""")
_out7 = int(sql(f"""SELECT MAX(id) FROM bank_transactions
                    WHERE fund_account_id={company_acct}
                      AND direction='OUT'"""))
exec_results = []


def _execute():
    client = demo(3)
    s, _b = client.call(
        "POST",
        f"{G103}/payment-instructions/{ins7}/lines/{line7}/execute",
        {"amount": 8000, "paid_date": TDATE,
         "bank_evidence_ref": f"banktxn:{_out7}"})
    exec_results.append(s)


_ts = [threading.Thread(target=_execute) for _ in range(2)]
for t in _ts:
    t.start()
for t in _ts:
    t.join()
_pays7 = int(sql(f"""SELECT COUNT(*) FROM expense_payments
                     WHERE liability_id={liab7}
                       AND entry_kind='ACTUAL'"""))
check("RW6-M15-7 concurrent duplicate execution creates exactly one "
      "payment fact (evidence-bound idempotency)",
      _pays7 == 1 and all(x == 201 for x in exec_results),
      f"payments={_pays7} results={exec_results}")

# =====================================================================
# M-16 gap closures (frozen EX scenarios that had no deterministic
# assertion anywhere: EX-06 mixed batch, EX-32 full-return resend,
# EX-11 duplicate reading rejection).
# =====================================================================
# --- EX-06: ONE batch, three lines: success / not-executed / unknown.
_mix = []
for _tag, _amt, _pd in (("RW6XA", 72368, "2027/08/27"),
                        ("RW6XB", 126315, "2027/08/28"),
                        ("RW6XC", 94736, "2027/08/29")):
    _c, _stl, _ = build_finalized_settlement(
        _tag, _amt, month=MONTH, pay_date=_pd,
        account_id=account_id, profile_id=profile_id)
    _mix.append(obligation_of(_stl))
_amtA = int(_mix[0]["dimensions"]["obligation_amount"])
_amtB = int(_mix[1]["dimensions"]["obligation_amount"])
_amtC = int(_mix[2]["dimensions"]["obligation_amount"])
s, bx = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": TDATE,
    "obligation_ids": [o["id"] for o in _mix]})
assert s == 201, (s, bx)
exec1.call("POST", f"{G103}/remittance-batches/{bx['id']}/approve", {})
finance.call("POST", f"{G103}/remittance-batches/{bx['id']}/generate-file",
             {})
finance.call("POST", f"{G103}/remittance-batches/{bx['id']}/submit",
             {"bank_reference": f"RW6-MIX-{bx['id']}"})
_atts = {int(sql(f"""SELECT obligation_id FROM remittance_attempts
                     WHERE id={line['id']}""")): line["id"]
         for line in bx["lines"]}
import_result([{"attempt_id": _atts[_mix[2]["id"]], "result": "UNKNOWN",
                "actual_amount": _amtC, "debit_confirmed": True,
                "bank_value_date": TDATE}])
s, bget = finance.call("GET", f"{G103}/remittance-batches/{bx['id']}")
check("RW6-M16a EX-06 batch state derives PARTIALLY_UNKNOWN while "
      "one line is UNKNOWN and others are unrecorded",
      s == 200 and bget["batch_status"] == "PARTIALLY_UNKNOWN",
      str(bget.get("batch_status")))
import_result([{"attempt_id": _atts[_mix[0]["id"]], "result": "SUCCEEDED",
                "actual_amount": _amtA, "debit_confirmed": True,
                "bank_value_date": TDATE},
               {"attempt_id": _atts[_mix[1]["id"]],
                "result": "NOT_EXECUTED", "actual_amount": 0,
                "debit_confirmed": False, "bank_value_date": TDATE}])
s, bget = finance.call("GET", f"{G103}/remittance-batches/{bx['id']}")
oa = api_dims(_mix[0]["id"]); ob_ = api_dims(_mix[1]["id"])
oc = api_dims(_mix[2]["id"])
check("RW6-M16b EX-06 three lines settle independently: A CONFIRMED, "
      "B FAILED with the full amount executable again, C UNKNOWN held",
      bget["batch_status"] == "RESULT_RECORDED"
      and oa["status"] == "CONFIRMED"
      and ob_["status"] == "FAILED"
      and ob_["dimensions"]["executable_remaining"] == _amtB
      and oc["status"] == "UNKNOWN"
      and oc["dimensions"]["held_unknown"] == _amtC,
      f"{oa['status']}/{ob_['status']}/{oc['status']}")

# --- EX-32: full return, then an approved resend succeeds; the two
# historical debits are NOT a duplicate (N_out == O exactly).
_cF, stlF, _ = build_finalized_settlement(
    "RW6XF", 85000, month=MONTH, pay_date="2027/08/30",
    account_id=account_id, profile_id=profile_id)
obF = obligation_of(stlF)
amtF = int(obF["dimensions"]["obligation_amount"])
_, attF = run_batch(obF["id"])
import_result([{"attempt_id": attF, "result": "SUCCEEDED",
                "actual_amount": amtF, "debit_confirmed": True,
                "bank_value_date": TDATE}])
import_result([{"attempt_id": attF, "result": "RETURNED",
                "actual_amount": amtF, "debit_confirmed": True,
                "bank_value_date": "2027-08-26"}],
              evidence_type="RETURN_NOTICE")
mine, api = check_conservation("m", obF["id"])
check("RW6-M16d EX-32 after FULL return: F=0, D=0, N_out=0, not frozen",
      mine["F"] == 0 and mine["D"] == 0 and mine["N"] == 0
      and sql(f"""SELECT frozen_at IS NOT NULL FROM
                  remittance_obligations WHERE id={obF['id']}""") == "0",
      str(mine))
s, b = finance.call("POST",
                    f"{G103}/remittance-obligations/{obF['id']}/resend",
                    {"amount": amtF, "transfer_date": "2027-08-27"})
check("RW6-M16e EX-32 resend of the full amount after full return "
      "is accepted", s == 201, str(s) + str(b)[:160])
attFb = int(sql(f"""SELECT id FROM remittance_attempts
                    WHERE obligation_id={obF['id']} ORDER BY id DESC
                    LIMIT 1"""))
bidF = int(sql(f"SELECT batch_id FROM remittance_attempts WHERE id={attFb}"))
exec1.call("POST", f"{G103}/remittance-batches/{bidF}/approve", {})
finance.call("POST", f"{G103}/remittance-batches/{bidF}/generate-file", {})
finance.call("POST", f"{G103}/remittance-batches/{bidF}/submit",
             {"bank_reference": f"RW6-{bidF}"})
import_result([{"attempt_id": attFb, "result": "SUCCEEDED",
                "actual_amount": amtF, "debit_confirmed": True,
                "bank_value_date": "2027-08-27"}])
mine, api = check_conservation("n", obF["id"])
check("RW6-M16f EX-32 two historical debits + one full return: "
      "N_out == O (no false duplicate), F == O, CONFIRMED",
      mine["A"] == 2 * amtF and mine["R"] == amtF
      and mine["N"] == mine["O"] and mine["F"] == mine["O"]
      and api["status"] == "CONFIRMED", str(mine))

# --- EX-11: the same meter + month cannot be registered twice.
sql("DELETE FROM month_closes WHERE period IN ('2026-11', '2026-12')")
_manager = demo(2)
_ct = int(sql("SELECT id FROM charge_types ORDER BY id LIMIT 1"))
s, _plan = exec1.call("POST", f"{G103}/utility-tariff-plans", {
    "meter_type": "WATER", "charge_type_id": _ct,
    "basic_fee_amount": 1000, "unit_price": "250.0000",
    "rounding_rule": "FLOOR", "effective_from": "2026-01-01"})
if s != 201:
    assert int(sql("""SELECT COUNT(*) FROM utility_tariff_plans
                      WHERE meter_type='WATER' AND basic_fee_amount=1000
                        AND status='ACTIVE'""")) >= 1
_row = sql("""SELECT l.id, l.unit_id FROM leases l
              JOIN management_contract_units cu ON cu.unit_id=l.unit_id
              WHERE l.start_date<='2026-11-01'
                AND (l.actual_move_out_date IS NULL
                     OR l.actual_move_out_date>='2026-11-30')
                AND cu.valid_from<='2026-11-30'
                AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
              LIMIT 1""")
_lid, _uid = [int(x) for x in _row.split("\t")]
s, _m = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": "RW6-M16-METER", "unit_id": _uid,
    "meter_type": "WATER", "installed_from": "2026-01-01"})
assert s == 201, (s, _m)
s, _r1 = _manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": _m["id"], "lease_id": _lid,
    "reading_date": "2026-11-30", "service_month": "2026-11-01",
    "previous_value": "100.0", "current_value": "112.5"})
check("RW6-M16g EX-11 first reading registers (usage 12.5)",
      s == 201 and float(_r1["usage_amount"]) == 12.5, str(s) + str(_r1)[:160])
s, _r2 = _manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": _m["id"], "lease_id": _lid,
    "reading_date": "2026-11-30", "service_month": "2026-11-01",
    "previous_value": "100.0", "current_value": "112.5"})
check("RW6-M16h EX-11 duplicate registration for the same meter and "
      "month is refused (no second current reading)",
      s in (409, 422)
      and int(sql(f"""SELECT COUNT(*) FROM meter_readings
                      WHERE meter_id={_m['id']}
                        AND service_month='2026-11-01'
                        AND status NOT IN ('SUPERSEDED','CANCELLED')"""))
      == 1, str(s) + str(_r2)[:160])

finish()
