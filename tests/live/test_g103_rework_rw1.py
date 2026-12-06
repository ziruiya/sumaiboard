"""G1-03 RW-1 live tests: period locks / reopen scope / cutover gate /
legacy entrances (M-09, M-18, M-10, M-31).

Runs LAST among the g103 suites (cutover management_fee + expenses are
already ACTIVATED by the settle suite; remittance is READY after the
cutover suite). Stack: g103test. Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403


def make_fact_source(account, direction, amount, date, file_id, fact_ref):
    path = f"{G103}/transfers/fact-sources"
    status, body = finance.call("POST", path, {
        "account_id": account, "direction": direction, "amount": amount,
        "funds_date": date, "evidence_file_id": file_id, "fact_ref": fact_ref})
    if status == 422:
        # RW-14 fixture alignment (product assertion unchanged): the
        # RW-14 duplicate-registration guard refuses re-registering
        # the identical source. leg() registers one source per leg,
        # but the M-18 cases call leg() repeatedly for the same leg:
        # period-lock refusals (423) fire before the manual
        # confirmation segment, so the first attempt's source stays
        # VERIFIED and unconsumed -- reuse that existing source
        # (identified by the guard's existing-ID hint) for the retry.
        import re
        match = re.search(r"来源 ID: (\d+)", str(body))
        assert match, (status, body)
        existing_id = int(match.group(1))
        s2, rows = finance.call("GET", f"{path}?status=VERIFIED")
        assert s2 == 200 and any(r["id"] == existing_id for r in rows), \
            (s2, existing_id)
        return existing_id
    assert status == 201 and body["status"] == "PENDING", (status, body)
    source_id = body["id"]
    status, body = exec1.call("POST", f"{path}/{source_id}/verify", {})
    assert status == 200 and body["status"] == "VERIFIED", (status, body)
    return source_id

RENTAL = "/api/rental"

# =====================================================================
# M-18: REOPENED scope authorization is exact, current-record only,
# and never sourced from free-text reasons. Driven through the real
# transfer-leg entrance (scope="transfer") on month 2027-02.
# =====================================================================
sql("DELETE FROM month_closes WHERE period='2027-02'")
acc_a = make_account("RW1-M18-A")
acc_b = make_account("RW1-M18-B")
# fund the source account with contract-attributed money so the OUT
# leg's attributed-funds check can pass once the period gate lets it
profile_18 = make_profile()
pay_18, _txn_18 = make_payment(acc_a, profile_18, "TXN-RW1-M18H",
                               "2027/02/20", 5000, TENANT_NAME)
attribute(pay_18, BASE_CONTRACT)

def make_transfer(tag):
    status, body = finance.call("POST", f"{G103}/transfers", {
        "from_account_id": acc_a, "to_account_id": acc_b, "amount": 1000,
        "management_contract_id": BASE_CONTRACT,
        "reason": f"RW1 {tag}", "idempotency_key": f"rw1-m18-{tag}"})
    assert status == 201, (status, body)
    return body["id"]

def set_reopen(version, scope_ref, reason):
    sql(f"""INSERT INTO month_closes (id, period, snapshot_version, status,
           snapshot_json, snapshot_sha256, prepared_by, prepared_at,
           origin_scope_ref, reopen_reason)
           VALUES ('rw1-m18-v{version}', '2027-02', {version}, 'REOPENED',
                   '{{}}', 'x', 3, UTC_TIMESTAMP(6),
                   '{scope_ref}', '{reason}')""")

def leg(tid, which):
    # RW-10 (M-02, OPTION_C) fixture revision, authorized by the
    # R2-RW9 ruling (closing condition 4): the evidence fixture now
    # walks the qualified manual-confirmation path -- an authorized
    # confirmer (user 4, executive; the registrant is finance user 3)
    # confirms the leg's structured fact, bound to evidence file 1.
    # The business expectations of M18a/d are unchanged.
    # RW-13 fixture alignment: verify a separate source for each leg.
    account = acc_a if which == "OUT" else acc_b
    fact_ref = f"RW1-M18-{tid}-{which}"
    fact_source_id = make_fact_source(
        account, which, 1000, "2027-02-15", 1, fact_ref)
    return exec1.call("POST", f"{G103}/transfers/{tid}/legs", {
        "leg": which, "funds_date": "2027-02-15", "evidence_file_id": 1,
        "fact_confirmation": {
            "confirmer_user_id": 4,
            "account_id": account,
            "direction": which, "amount": 1000,
            "funds_date": "2027-02-15", "evidence_file_id": 1,
            "fact_source_id": fact_source_id,
            "fact_ref": fact_ref}})

# current record grants scope:transfer -> OUT leg passes the period gate
t1 = make_transfer("t1")
set_reopen(1, "scope:transfer", "再開理由")
status, body = leg(t1, "OUT")
check("RW1-M18a exact scope token on current REOPENED record authorizes",
      status == 201, str(status) + str(body)[:200])
# reason text mentions transfer, structured scope does not -> refused
sql("UPDATE month_closes SET origin_scope_ref='scope:expense', "
    "reopen_reason='transfer のため再開します scope:transfer' "
    "WHERE id='rw1-m18-v1'")
status, body = leg(t1, "IN")
check("RW1-M18b reopen_reason free text is NOT an authorization source",
      status == 423, str(status) + str(body)[:200])
# superstring token is not an exact match (old substring code passed this)
sql("UPDATE month_closes SET origin_scope_ref='scope:transfer2', "
    "reopen_reason='' WHERE id='rw1-m18-v1'")
status, body = leg(t1, "IN")
check("RW1-M18c superstring scope token does not authorize (exact match)",
      status == 423, str(status) + str(body)[:200])
# exact token restored -> IN leg passes
sql("UPDATE month_closes SET origin_scope_ref='scope:transfer' "
    "WHERE id='rw1-m18-v1'")
status, body = leg(t1, "IN")
check("RW1-M18d exact token authorizes the remaining leg",
      status == 201, str(status) + str(body)[:200])
# a newer current record without the token revokes it, even though the
# historical record still carries it (no inheritance from history)
t2 = make_transfer("t2")
set_reopen(2, "scope:other", "別件再開")
status, body = leg(t2, "OUT")
check("RW1-M18e historical record's scope is NOT inherited by current",
      status == 423, str(status) + str(body)[:200])
sql("DELETE FROM month_closes WHERE period='2027-02'")

# =====================================================================
# M-09: financial writes take period locks on their actual accounting
# months, before entity locks.
# =====================================================================
# --- import_results: PREPARED value month refuses before attempt lookup
sql("DELETE FROM month_closes WHERE period='2027-03'")
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at)
       VALUES ('rw1-m09-p', '2027-03', 1, 'PREPARED', '{}', 'x', 3,
               UTC_TIMESTAMP(6))""")
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [{"attempt_id": 999999999, "result": "SUCCEEDED",
               "actual_amount": 1, "bank_value_date": "2027-03-10",
               "debit_confirmed": True}]})
check("RW1-M09a result import into PREPARED month is refused 423 "
      "(period lock precedes attempt lookup)",
      status == 423, str(status) + str(body)[:200])
sql("DELETE FROM month_closes WHERE period='2027-03'")
status, body = finance.call("POST", f"{G103}/remittance-results/import", {
    "evidence_type": "MANUAL_CONFIRMATION",
    "lines": [{"attempt_id": 999999999, "result": "SUCCEEDED",
               "actual_amount": 1, "bank_value_date": "2027-03-10",
               "debit_confirmed": True}]})
check("RW1-M09b same import in an OPEN month passes the period gate "
      "(fails later on the missing attempt, 404)",
      status == 404, str(status) + str(body)[:200])

# --- expense create / liabilities / confirm under a PREPARED month
status, body = finance.call("POST", f"{G103}/expenses", {
    "management_contract_id": BASE_CONTRACT, "source_type": "MANUAL",
    "source_reference": "RW1-M09", "description": "RW1 期間ロック検証",
    "amount": 5000, "tax_amount": 500})
check("RW1-M09c expense creation works in the OPEN current month",
      status == 201, str(status) + str(body)[:200])
expense_id = body["id"]
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at)
       VALUES ('rw1-m09-cur', '2026-11', 91, 'PREPARED', '{}', 'x', 3,
               UTC_TIMESTAMP(6))""")
status, body = finance.call("POST", f"{G103}/expenses", {
    "management_contract_id": BASE_CONTRACT, "source_type": "MANUAL",
    "source_reference": "RW1-M09-X", "description": "拒否されるはず",
    "amount": 1000, "tax_amount": 100})
check("RW1-M09d expense creation in PREPARED month is refused 423",
      status == 423, str(status) + str(body)[:200])
status, body = finance.call("POST",
                            f"{G103}/expenses/{expense_id}/liabilities", {
    "liabilities": [{"cost_bearer_type": "OWNER", "amount": 5000,
                     "tax_amount": 500}]})
check("RW1-M09e liability assignment in PREPARED month is refused 423",
      status == 423, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/expenses/{expense_id}/confirm", {})
check("RW1-M09f expense confirmation in PREPARED month is refused 423",
      status == 423, str(status) + str(body)[:200])
sql("DELETE FROM month_closes WHERE id='rw1-m09-cur'")
status, body = finance.call("POST",
                            f"{G103}/expenses/{expense_id}/liabilities", {
    "liabilities": [{"cost_bearer_type": "OWNER", "amount": 5000,
                     "tax_amount": 500}]})
check("RW1-M09g liability assignment works again once the month is OPEN",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/expenses/{expense_id}/confirm", {})
check("RW1-M09h expense confirmation works again once the month is OPEN",
      status == 200, str(status) + str(body)[:200])

# --- reconciliation confirm under PREPARED / REOPENED-mismatch months
acc_r = make_account("RW1-M09-R")
profile_r = make_profile()
pay_r, _txn_r = make_payment(acc_r, profile_r, "TXN-RW1-M09R",
                             "2027/04/15", 7000, TENANT_NAME)
status, body = finance.call("POST", f"{G103}/reconciliations/generate", {
    "fund_account_id": acc_r, "period_month": "2027-04-01",
    "statement_balance": 7000, "statement_evidence_file_id": 1})
check("RW1-M09i reconciliation generation works in OPEN month",
      status == 201, str(status) + str(body)[:200])
recon_id = body["id"]
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at)
       VALUES ('rw1-m09-rec', '2027-04', 1, 'PREPARED', '{}', 'x', 3,
               UTC_TIMESTAMP(6))""")
status, body = finance.call("POST",
                            f"{G103}/reconciliations/{recon_id}/confirm",
                            {"bridge_items": []})
check("RW1-M09j reconciliation confirmation in PREPARED month is 423",
      status == 423, str(status) + str(body)[:200])
sql("DELETE FROM month_closes WHERE period='2027-04'")

# --- resolve_difference: settlement accounting month is the lock month
sql("DELETE FROM month_closes WHERE period IN ('2027-05')")
sql(f"""INSERT INTO owner_settlements
       (tenant_id, settlement_code, management_contract_id, settlement_month,
        settlement_kind, cutoff_date, opening_available_balance,
        collected_income, management_fee, approved_expenses,
        adjustment_amount, payable_amount, closing_available_balance,
        outstanding_expense_balance, calculation_snapshot, status)
       VALUES (1, 'RW1-M09-STL', {BASE_CONTRACT}, '2027-05-01', 'REGULAR',
               '2027-05-31', 0, 0, 0, 0, 0, 1000, 0, 0, '{{}}', 'FINALIZED')""")
stl_r9 = int(sql("SELECT id FROM owner_settlements "
                 "WHERE settlement_code='RW1-M09-STL'"))
dest_r9 = int(sql("SELECT id FROM remittance_destinations "
                  "WHERE status='ACTIVE' ORDER BY id LIMIT 1"))
sql(f"""INSERT INTO remittance_obligations
        (tenant_id, settlement_id, payee_destination_id,
         destination_snapshot, amount, status)
        VALUES (1, {stl_r9}, {dest_r9}, '{{}}', 1000, 'OPEN')""")
ob_r9 = int(sql(f"SELECT id FROM remittance_obligations "
                f"WHERE settlement_id={stl_r9}"))
sql(f"""INSERT INTO remittance_differences
        (tenant_id, obligation_id, attempt_id, amount, kind, status)
        VALUES (1, {ob_r9}, NULL, 1000, 'ARRIVAL_SHORTFALL', 'OPEN')""")
diff_r9 = int(sql(f"SELECT id FROM remittance_differences "
                  f"WHERE obligation_id={ob_r9}"))
sql("""INSERT INTO month_closes (id, period, snapshot_version, status,
       snapshot_json, snapshot_sha256, prepared_by, prepared_at)
       VALUES ('rw1-m09-d', '2027-05', 1, 'PREPARED', '{}', 'x', 3,
               UTC_TIMESTAMP(6))""")
_ev_r9 = int(sql("SELECT MIN(id) FROM stored_files"))
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_r9}/resolve",
    {"bearer": "COMPANY", "note": "RW1",
     "disposition_kind": "COMPANY_ABSORPTION",
     "evidence_file_id": _ev_r9})
check("RW1-M09k difference resolution in PREPARED settlement month is 423",
      status == 423, str(status) + str(body)[:200])
sql("DELETE FROM month_closes WHERE period='2027-05'")
status, body = exec1.call(
    "POST", f"{G103}/remittance-differences/{diff_r9}/resolve",
    {"bearer": "COMPANY", "note": "RW1",
     "disposition_kind": "COMPANY_ABSORPTION",
     "evidence_file_id": _ev_r9})
check("RW1-M09l difference resolution works in the OPEN settlement month",
      status == 200 and body["status"] == "RESOLVED",
      str(status) + str(body)[:200])

# =====================================================================
# M-31: legacy entrances follow the cutover; simulated remittance
# stays isolated; legacy fee-plan CRUD cannot bypass immutability /
# executive activation; legacy month-close shares the period record.
# (management_fee + expenses domains are ACTIVATED at this point.)
# =====================================================================
# --- old settlement generation is closed after cutover
status, body = finance.call("POST", f"{RENTAL}/settlements/generate", {
    "management_contract_id": BASE_CONTRACT,
    "settlement_month": "2027-06"})
check("RW1-M31a legacy settlement generation refused after cutover (409)",
      status == 409, str(status) + str(body)[:200])

# --- old allocation on a G1-03-managed payment is refused
managed_payment = int(sql(
    "SELECT payment_id FROM payment_attributions LIMIT 1"))
managed_charge = int(sql(
    "SELECT id FROM rent_charges WHERE management_contract_id="
    f"{BASE_CONTRACT} LIMIT 1"))
status, body = finance.call("POST",
                            f"{RENTAL}/payments/{managed_payment}/allocate", {
    "charge_id": managed_charge, "amount": 100,
    "idempotency_key": "rw1-m31-alloc", "payment_version": 1,
    "charge_version": 1})
check("RW1-M31b legacy allocation on a G1-03-managed payment is 409",
      status == 409, str(status) + str(body)[:200])

# --- legacy fee-plans: DRAFT create/edit still work; activation needs
# executive and is closed after cutover; live versions are immutable
status, body = finance.call("POST", f"{RENTAL}/fee-plans", {
    "plan_code": "RW1PLAN", "plan_name": "RW1PLAN", "rate": "0.050000",
    "calculation_basis": "CASH_COLLECTED",
    "included_charge_types": ["RENT"], "tax_inclusive": True,
    "tax_rate": "0.100000", "vacancy_exempt": False, "rounding_rule": "FLOOR",
    "minimum_fee": 0, "effective_from": "2027-01-01"})
check("RW1-M31c legacy fee-plan creation (DRAFT) still works",
      status == 201, str(status) + str(body)[:200])
plan_rw = body["id"]
plan_version = body["version"]
status, body = finance.call("POST", f"{RENTAL}/fee-plans/{plan_rw}/activate",
                            {"version": plan_version})
check("RW1-M31d legacy fee-plan activation by non-executive is 403",
      status == 403, str(status) + str(body)[:200])
status, body = exec1.call("POST", f"{RENTAL}/fee-plans/{plan_rw}/activate",
                          {"version": plan_version})
check("RW1-M31e legacy fee-plan activation after cutover is 409 "
      "(executive activation lives on the G1-03 path)",
      status == 409, str(status) + str(body)[:200])
sql(f"UPDATE fee_plans SET status='ACTIVE' WHERE id={plan_rw}")
status, body = finance.call("GET", f"{RENTAL}/fee-plans/{plan_rw}")
plan_version = body["version"]
status, body = finance.call("PUT", f"{RENTAL}/fee-plans/{plan_rw}", {
    "rate": "0.090000", "version": plan_version})
check("RW1-M31f legacy edit of an ACTIVE fee plan version is 409 "
      "(immutability cannot be bypassed)",
      status == 409, str(status) + str(body)[:200])
check("RW1-M31g the ACTIVE plan's rate is unchanged after the refused edit",
      sql(f"SELECT rate FROM fee_plans WHERE id={plan_rw}") == "0.050000")

# --- legacy month-close prepare shares the single period record
status, body = finance.call("POST", f"{RENTAL}/periods/2027-07/prepare", {})
check("RW1-M31h legacy month-close prepare works on a fresh period",
      status == 201, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{RENTAL}/periods/2027-07/prepare", {})
check("RW1-M31i a second parallel prepare (either entrance) is 409",
      status == 409, str(status) + str(body)[:200])
status, body = finance.call("POST", f"{G103}/month-closes/2027-07/prepare", {})
check("RW1-M31j the G1-03 entrance also sees the shared PREPARED record",
      status == 409, str(status) + str(body)[:200])

# =====================================================================
# M-10: cutover gate. Contract scope can only mark READY; omitting the
# contract widens the dual-check to the whole domain scope.
# =====================================================================
status, body = finance.call("GET", f"{G103}/cutover")
states = {i["domain"]: i["state"] for i in body["items"]}
check("RW1-M10a remittance domain is READY (not ACTIVATED) at suite start",
      states.get("remittance") == "READY", str(states))

# deterministic mismatch fixture: cloned contract, fee-bearing terms,
# collected allocation, FINALIZED settlement in 2027-08; the new model
# has no fee accrual roots for it, the legacy F03 calc charges the fee.
contract_mm = clone_contract("RW1MM")
plan_mm = make_plan("RW1MM", 1, "0.050000")
set_terms(contract_mm, plan_mm, plan_snapshot(plan_mm, "RW1MM"))
charge_mm = clone_charge(contract_mm, 80000, "2027-08-01", "RW1MM")
acc_mm = make_account("RW1-M10-MM")
profile_mm = make_profile()
pay_mm, _ = make_payment(acc_mm, profile_mm, "TXN-RW1-M10MM",
                         "2027/08/16", 80000, TENANT_NAME)
attribute(pay_mm, contract_mm)
allocate(pay_mm, charge_mm, 80000)
sql(f"""INSERT INTO owner_settlements
       (tenant_id, settlement_code, management_contract_id, settlement_month,
        settlement_kind, cutoff_date, opening_available_balance,
        collected_income, management_fee, approved_expenses,
        adjustment_amount, payable_amount, closing_available_balance,
        outstanding_expense_balance, calculation_snapshot, status)
       VALUES (1, 'RW1-M10-STL', {contract_mm}, '2027-08-01', 'REGULAR',
               '2027-08-31', 0, 80000, 0, 0, 0, 80000, 0, 0,
               '{{"totals": {{"payable_amount": 80000}}}}',
               'FINALIZED')""")
status, body = finance.call(
    "GET", f"{G103}/settlements-dual-check"
           f"?management_contract_id={contract_mm}&period_month=2027-08-01")
check("RW1-M10b deterministic mismatch fixture really mismatches",
      status == 200 and body.get("match") is False,
      str(status) + str(body)[:240])
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2027-08-01",
    "reason": "RW1 契约不一致", "management_contract_id": contract_mm,
    "period_month": "2027-08-01"})
check("RW1-M10c contract-scoped ACTIVATED blocked on mismatch (422)",
      status == 422 and any("二重計算照合" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2027-08-01",
    "reason": "RW1 全局不一致", "period_month": "2027-08-01"})
check("RW1-M10d global ACTIVATED without a contract id runs the gate "
      "over the whole scope and is blocked by the mismatch (422)",
      status == 422 and any("二重計算照合" in b
                            for b in blockers_of(body)),
      str(status) + str(body)[:240])
status, body = finance.call("GET", f"{G103}/cutover")
states = {i["domain"]: i["state"] for i in body["items"]}
check("RW1-M10e remittance is still READY after both blocked attempts",
      states.get("remittance") == "READY", str(states))

# deterministic match fixture: empty cloned contract (no facts at all)
contract_mt = clone_contract("RW1MT")
plan_mt = make_plan("RW1MT", 1, "0.050000")
set_terms(contract_mt, plan_mt, plan_snapshot(plan_mt, "RW1MT"))
status, body = finance.call(
    "GET", f"{G103}/settlements-dual-check"
           f"?management_contract_id={contract_mt}&period_month=2027-09-01")
check("RW1-M10f deterministic match fixture really matches",
      status == 200 and body.get("match") is True,
      str(status) + str(body)[:240])
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2027-09-01",
    "reason": "RW1 契约照合通過", "management_contract_id": contract_mt,
    "period_month": "2027-09-01"})
check("RW1-M10g contract-scoped pass returns READY marker only, "
      "global state unchanged",
      status == 200 and body.get("contract_state") == "READY"
      and body.get("state") == "READY", str(status) + str(body)[:240])
check("RW1-M10h the contract READY marker is persisted as a transition",
      sql("SELECT COUNT(*) FROM g103_cutover_transitions "
          "WHERE domain='remittance' AND to_state='READY' "
          f"AND scope_ref='contract:{contract_mt}'") == "1")
status, body = finance.call("GET", f"{G103}/cutover")
states = {i["domain"]: i["state"] for i in body["items"]}
check("RW1-M10i global remittance state is STILL READY (upper gate)",
      states.get("remittance") == "READY", str(states))

# global activation over a month with no FINALIZED settlements passes
# the (now mandatory) gate with an empty verified scope
status, body = exec1.call("POST", f"{G103}/cutover/remittance/state", {
    "state": "ACTIVATED", "first_month": "2027-10-01",
    "reason": "RW1 全局有効化", "period_month": "2027-10-01"})
check("RW1-M10j global ACTIVATED succeeds only through the gate, "
      "with the verified scope recorded",
      status == 200 and body.get("state") == "ACTIVATED"
      and body.get("verified_contract_ids") == [],
      str(status) + str(body)[:240])
status, body = finance.call("GET", f"{G103}/cutover")
states = {i["domain"]: i["state"] for i in body["items"]}
check("RW1-M10k remittance domain is ACTIVATED after the gated pass",
      states.get("remittance") == "ACTIVATED", str(states))

# --- M-31 (continued): simulated remittance must not pay a settlement
# that carries a formal obligation, now that remittance is ACTIVATED
ob_row = sql("SELECT o.settlement_id FROM remittance_obligations o "
             "JOIN owner_settlements s ON s.tenant_id=o.tenant_id "
             "AND s.id=o.settlement_id "
             "WHERE s.settlement_month='2026-11-01' LIMIT 1")
ob_settlement = int(ob_row)
status, body = finance.call("GET", f"{RENTAL}/settlements/{ob_settlement}")
ob_version = body["version"]
status, body = finance.call(
    "POST", f"{RENTAL}/settlements/{ob_settlement}/remit",
    {"scheduled_date": "2027-10-15", "version": ob_version})
check("RW1-M31k simulated remittance of an obligation-bearing "
      "settlement is refused after remittance cutover (409)",
      status == 409, str(status) + str(body)[:200])

finish()
