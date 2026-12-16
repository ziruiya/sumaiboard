# -*- coding: utf-8 -*-
"""Module D fragment (spec section 10): reconciliation run, three
control snapshots, the RECONCILED confirm protocol, the first-month
gate (9-condition conjunction + business-qualification matrix),
section 10.5 suspension / recovery, section 10.6 UNRESOLVED input.

Correspondence with the B5 prefreeze closing conditions (section 3):
- C-B5-1  (IM-E08 green):            d_ime08_form_a / d_ime08_form_b
- C-B5-6  (gate conjunction x9):     d_gate_open_full / d_gate_c3_substitution
                                     / d_gate_c5_posted_only / d_gate_c6_guard
- C-B5-7  (matrix, all entries):     d_matrix_* (gate-check port per entry;
                                     DENY entries also exercised at the real
                                     g103 settlements/generate entry)
- C-B5-10 (snapshots / protocol /
           fact version):           d_snapshots_* / d_reconcile_* /
                                     d_confirm_* / d_fact_version_*
- C-B5-8(b) (INV-K reconciler):      d_confirm_qualification_*
- section 10.5:                      d_suspend_* / d_recover_*
- section 10.6:                      d_unresolved_*
- C-10 query port (guard count +
  operation_cases NOT_LANDED meta):  d_blocking_port
- C-11 (condition 8 branch):         d_gate_c8_not_applicable

Assumes the shared header (b5_header.py) has already run: clients
manager / exec_c / finance, fixtures mk_plan / mk_job / run_job /
opening helpers, TAG / SYSTEM / SHEET_KINDS etc. All top-level names
carry the d_ prefix.
"""

# -- module D helpers -------------------------------------------------------
d_exec2, d_exec2_id = h.ex02_client()
d_block_max0 = _int(sql1("SELECT COALESCE(MAX(id),0) FROM execution_blocks"))
d_cutover_orig = {}
for d_row_cfg in (sql1(
        "SELECT GROUP_CONCAT(CONCAT(config_key, '=', value_json) "
        "SEPARATOR '||') FROM system_configs WHERE config_key IN "
        "('cutover_state:management_fee','cutover_state:expenses',"
        "'cutover_state:remittance')") or "").split("||"):
    if "=" in d_row_cfg:
        d_k, d_v = d_row_cfg.split("=", 1)
        d_cutover_orig[d_k] = d_v


def d_mk_plan(code, scopes, cutoff, first_open, approve=True):
    status, body = exec_c.call("POST", f"{G106}/plans", {
        "plan_code": code, "customer_name": "B5D KK",
        "cutoff_date": cutoff, "first_open_month": first_open,
        "required_scopes": scopes})
    plan_id = body.get("id", -1) if isinstance(body, dict) else -1
    if approve and plan_id > 0:
        exec_c.call("POST", f"{G106}/plans/{plan_id}/approve", {})
    return plan_id


def d_mk_job_as(client, track, plan_id, **extra):
    code = f"B5D-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id, "track": track,
        "source_system": SYSTEM, "source_namespace": NS,
        "source_description": "b5d fixture import",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []}}
    if track == "OPENING":
        payload["cutoff_date"] = CUTOFF
        payload["first_open_month"] = FIRST_OPEN
    payload.update(extra)
    status, body = client.call("POST", f"{G106}/jobs", payload)
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def d_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    return body.get("id", -1) if isinstance(body, dict) else -1


def d_gate(plan_id):
    return exec_c.call("GET", f"{G106}/plans/{plan_id}/first-month-gate")


def d_gate_check(operation, plan_id=None, client=None):
    payload = {"operation": operation}
    if plan_id is not None:
        payload["plan_id"] = plan_id
    return (client or manager).call(
        "POST", f"{G106}/first-month-gate/check", payload)


def d_reconcile(job_id, client=None):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/reconcile", {})


def d_confirm(job_id, report_id, client):
    return client.call(
        "POST", f"{G106}/jobs/{job_id}/reconcile/confirm",
        {"report_id": report_id})


def d_opening_on(plan_id, sheets, cutoff, first_open):
    job_id = mk_job("OPENING", plan_id, cutoff_date=cutoff,
                    first_open_month=first_open)
    upload(manager, job_id, "import.xlsx", make_xlsx(sheets))
    declare(job_id, (("MC-1", "ITEMS_DECLARED"),))
    walk_to_approved(job_id)
    st, body = execute(job_id)
    return job_id, st, body


# -- integration (coordinator): fragment D runs in the shared header
# namespace and does NOT re-register the shared parties PA-OWN /
# PA-PRI / PA-PAY / PA-TEN / PA-GUA: fragments A and C registered
# them earlier in this suite, and fragment C's section 9.4 appends a
# correction to the PA-PAY root, after which re-registering any of
# them with the original payload raises E-DUP-ROOT at posting.
# References from D's rows resolve by source key against those
# shared roots; only the D-unique party PA-VEN is registered here.

# -- base master/contract fixtures (condensed B4 setup) ---------------------
sql1("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
register_template()
d_base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-1", "物件コード": "B-1", "物件名": "B5D Building",
        "住所": "Nagoya 1-1", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-VEN",)],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-101", "物件キー": "B-1", "部屋番号": "U-101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
})
walk_to_approved(d_base_job)
d_st, d_body = execute(d_base_job)
check("d_base: master data job posts", d_st == 200
      and job_status(d_base_job) == "POSTED", f"{d_st} {detail_of(d_body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B5D plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
d_contract_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-1", "MC-1")],
    "M5U": [M5U_H, m5u_row("CU-1", "MC-1", "U-101")],
    "M6": [M6_H, m6_row("L-1", "L-1")],
    "M6P": [M6P_H, m6p_row("LP-1", "L-1", "PA-TEN", "LESSEE"),
            m6p_row("LP-G1", "L-1", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(d_contract_job)
d_st, d_body = execute(d_contract_job)
check("d_base: contract/lease job posts", d_st == 200
      and job_status(d_contract_job) == "POSTED",
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-1 / IM-E08 form A: no approved plan at all -> fail-closed, and the
# ALLOW entries are NOT blocked (the gate must not kill recovery paths).
# ==========================================================================
d_draft_plan = d_mk_plan(
    f"PD-DRAFT-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["D-NONE"]}},
    "2026-10-31", "2026-11-01", approve=False)
d_st, d_body = d_gate_check("payment_allocation", d_draft_plan)
check("d_ime08_form_a: DENY entry fail-closed when the plan is unapproved "
      "(IM-E08 form 1)", d_st == 403
      and "E-GATE-CLOSED" in detail_of(d_body), f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_gate_check("bank_statement_evidence_import", d_draft_plan)
check("d_ime08_form_a: ALLOW entry passes in the same closed state",
      d_st == 200 and d_body.get("allowed") is True,
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_gate_check("some_unlisted_operation", d_draft_plan)
check("d_matrix_ambiguous: an unlisted operation is treated as a new "
      "instruction and refused", d_st == 403
      and "E-GATE-AMBIGUOUS" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = exec_c.call("POST", f"{G103}/settlements/generate", {
    "management_contract_id": 0, "period_month": "2026-12-01"})
check("d_matrix_real_entry: the real settlements/generate entry is "
      "fail-closed while onboarding is in flight and the gate is closed",
      d_st == 403 and "E-GATE-CLOSED" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = exec_c.call("POST", f"{G106}/plans", {
    "plan_code": f"PD-ALLOW-{TAG}", "customer_name": "B5D allow probe",
    "cutoff_date": "2026-10-31", "first_open_month": "2026-11-01",
    "required_scopes": {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["D-NONE"]}}})
check("d_matrix_real_entry: master-data entry (plan create, ALLOW class) "
      "is not blocked by the closed gate", d_st == 201,
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-1 / IM-E08 form B: plan approved but the required identity list is
# incomplete -> gate stays closed.
# ==========================================================================
d_plan_b = d_mk_plan(
    f"PD-B-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["D-NONE"]}},
    "2026-07-31", "2026-08-01")
d_st, d_body = d_gate(d_plan_b)
d_conds = d_body.get("conditions") or {}
check("d_ime08_form_b: approved plan with an incomplete identity list "
      "keeps the gate closed (IM-E08 form 2)", d_st == 200
      and d_body.get("open") is False
      and (d_conds.get("c3_identity_complete") or {}).get("ok") is False,
      f"{d_st} {d_body}")
d_st, d_body = d_gate_check("first_settlement_generate", d_plan_b)
check("d_ime08_form_b: DENY entry refused for the incomplete plan",
      d_st == 403 and "E-GATE-CLOSED" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# Section 10.1/10.2/10.3: main OPENING job, snapshots, reconcile, confirm.
# ==========================================================================
d_acct_a = f"B5D{TAG[:4]}-A"
d_acct_b = f"B5D{TAG[:4]}-B"
d_acct_a_id = d_mk_account(d_acct_a, "7100001")
d_acct_b_id = d_mk_account(d_acct_b, "7100002")
d_plan = d_mk_plan(
    f"PD-MAIN-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": [d_acct_a, d_acct_b]}},
    "2026-10-31", "2026-11-01")
d_job1, d_st, d_body = d_opening_on(d_plan, {
    "F1": [F1_H, f1(d_acct_a, 200000, 30000), f1(d_acct_b, 50000)]},
    "2026-10-31", "2026-11-01")
check("d_reconcile_setup: OPENING job with two F1 roots posts",
      d_st == 200 and job_status(d_job1) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_batch1 = batch_of(d_job1)

for d_kind in ("DECLARED", "VALIDATED", "POSTED"):
    d_st, d_body = manager.call(
        "POST", f"{G106}/jobs/{d_job1}/control-snapshots",
        {"snapshot_kind": d_kind})
    check(f"d_snapshots_create: {d_kind} snapshot v1 stored (C-7)",
          d_st == 200 and d_body.get("version") == 1
          and d_body.get("snapshot_kind") == d_kind,
          f"{d_st} {detail_of(d_body)}")
d_st, d_body = manager.call(
    "GET", f"{G106}/jobs/{d_job1}/control-snapshots")
check("d_snapshots_versions: three snapshots listed, POSTED amounts carry "
      "the identity new+existing+unposted+out_of_scope == total",
      d_st == 200 and len(d_body) == 3 and all(
          (r["amounts"]["new_posted"] + r["amounts"]["existing_returned"]
           + r["amounts"]["unposted"] + r["amounts"]["out_of_scope"])
          == r["amounts"]["total"] for r in d_body),
      f"{d_st} {d_body}")
check("d_snapshots_posted_reflect: posted snapshot latest version is "
      "reflected into batch.control_totals (C-7)",
      sql1("SELECT control_totals FROM migration_batches "
           f"WHERE id={d_batch1}").find('"new_posted": 250000') >= 0,
      sql1("SELECT control_totals FROM migration_batches "
           f"WHERE id={d_batch1}"))

d_st, d_body = d_reconcile(d_job1)
d_rep1 = d_body.get("report") or {}
d_rec1 = d_body.get("reconciliation") or {}
check("d_reconcile_run: zero differences on the clean posted job; fund "
      "equation verified per entry (segment split, not grand total)",
      d_st == 200 and d_rec1.get("zero_diff") is True
      and len(d_rec1.get("fund_equation") or []) == 2
      and all(e.get("ok") for e in d_rec1.get("fund_equation") or []),
      f"{d_st} {d_body}")
check("d_reconcile_report_stored: report hash is bound to a stored_files "
      "row (report body in stored_files, IMPORT_JOB link)",
      bool(d_rep1.get("report_file_id"))
      and sql1("SELECT sha256 FROM stored_files WHERE id="
               f"{d_rep1.get('report_file_id', -1)}")
      == d_rep1.get("report_hash")
      and sql1("SELECT COUNT(*) FROM file_links WHERE entity_type="
               "'IMPORT_JOB' AND link_role='REPORT' AND entity_id="
               f"{d_job1}") != "0",
      f"{d_rep1}")
check("d_reconcile_state: job moved POSTED -> RECONCILING",
      job_status(d_job1) == "RECONCILING", job_status(d_job1))
d_fact_hash1 = d_body.get("fact_version_hash")

# stale confirm: tamper a segment (fact version advances), the confirm
# bound to the old fact version must be refused; restore afterwards.
d_seg_id = _int(sql1(
    "SELECT s.id FROM opening_fund_segments s JOIN fund_ledger_entries e "
    f"ON e.id=s.fund_entry_id WHERE e.migration_batch_id={d_batch1} "
    "ORDER BY s.id LIMIT 1"))
sql1(f"UPDATE opening_fund_segments SET amount=amount+5, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_id}")
d_st, d_body = d_confirm(d_job1, d_rep1.get("id", -1), exec_c)
check("d_confirm_stale: confirm after a fact change is refused "
      "(E-RECONCILE-STALE; hash-only confirmation does not exist)",
      d_st == 409 and "E-RECONCILE-STALE" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
sql1(f"UPDATE opening_fund_segments SET amount=amount-5, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_id}")
d_st, d_body = d_reconcile(d_job1)
d_fact_hash2 = d_body.get("fact_version_hash")
check("d_fact_version_progression: a segment change (no cash row) "
      "advanced the composite fact version (spec 10.3 invariant)",
      d_st == 200 and d_fact_hash2 not in (None, d_fact_hash1),
      f"{d_fact_hash1} -> {d_fact_hash2}")
d_rep2 = d_body.get("report") or {}
d_st, d_body = d_confirm(d_job1, d_rep2.get("id", -1), exec_c)
check("d_confirm_ok: third-party executive confirms under the joint lock; "
      "job and batch become RECONCILED", d_st == 200
      and job_status(d_job1) == "RECONCILED"
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={d_batch1}") == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-8(b) INV-K: reconciler qualification, both inequality directions.
# ==========================================================================
d_plan_q = d_mk_plan(
    f"PD-Q-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": ["Q1", "Q2"]}},
    "2026-08-31", "2026-09-01")
d_acct_q1 = f"B5D{TAG[:4]}-Q1"
d_acct_q2 = f"B5D{TAG[:4]}-Q2"
d_mk_account(d_acct_q1, "7100011")
d_mk_account(d_acct_q2, "7100012")
# q1: requested_by = executive (4); posted_by = manager (2)
d_job_q1 = d_mk_job_as(exec_c, "OPENING", d_plan_q,
                       cutoff_date="2026-08-31",
                       first_open_month="2026-09-01")
upload(manager, d_job_q1, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(d_acct_q1, 10000)]}))
declare(d_job_q1, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_q1)
execute(d_job_q1)
d_st, d_body = d_reconcile(d_job_q1)
d_rep_q1 = (d_body.get("report") or {}).get("id", -1)
d_st, d_body = d_confirm(d_job_q1, d_rep_q1, exec_c)
check("d_confirm_qualification_requester: the job requester cannot "
      "confirm reconciliation (INV-K)", d_st == 403
      and "E-RECONCILER-QUALIFICATION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_confirm(d_job_q1, d_rep_q1, d_exec2)
check("d_confirm_qualification_third: an unrelated executive confirms",
      d_st == 200 and job_status(d_job_q1) == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")
# q2: requested_by = manager (2); posted_by = executive (4)
d_job_q2 = mk_job("OPENING", d_plan_q, cutoff_date="2026-08-31",
                  first_open_month="2026-09-01")
upload(manager, d_job_q2, "import.xlsx",
       make_xlsx({"F1": [F1_H, f1(d_acct_q2, 10000)]}))
declare(d_job_q2, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_q2)
d_st, d_body = exec_c.call(
    "POST", f"{G106}/jobs/{d_job_q2}/execute-posting", {})
check("d_confirm_qualification_setup: executive executes posting for q2",
      d_st == 200 and job_status(d_job_q2) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_reconcile(d_job_q2)
d_rep_q2 = (d_body.get("report") or {}).get("id", -1)
d_st, d_body = d_confirm(d_job_q2, d_rep_q2, exec_c)
check("d_confirm_qualification_poster: posted_by cannot confirm "
      "reconciliation (INV-K)", d_st == 403
      and "E-RECONCILER-QUALIFICATION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_confirm(d_job_q2, d_rep_q2, d_exec2)
check("d_confirm_qualification_third2: an unrelated executive confirms q2",
      d_st == 200 and job_status(d_job_q2) == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-6: the gate opens only when all nine conditions hold (C-8 read-time
# computation; C-11 condition 8 not applicable and never declared).
# ==========================================================================
# Release any guard blocks left by earlier fragments (standalone: no-op)
# so condition 6 measures this plan's own state only.
sql1("UPDATE execution_blocks SET status='RELEASED', "
     "released_at=UTC_TIMESTAMP(6) WHERE status='ACTIVE' AND "
     "reason='REMITTANCE_UNKNOWN_UNVERIFIED' AND "
     f"id<={d_block_max0}")
# FIX-E (F-X2-7): the READY transition is now gated by the gate
# conjunction itself, so the cutover domains are activated BEFORE the
# transition (the legitimate order: satisfy every condition, then
# transition). Assertions below are unchanged.
for d_key in ("cutover_state:management_fee", "cutover_state:expenses",
              "cutover_state:remittance"):
    sql1("INSERT INTO system_configs (config_key, value_json, updated_at) "
         f"VALUES ('{d_key}', '\"ACTIVATED\"', UTC_TIMESTAMP()) "
         "ON DUPLICATE KEY UPDATE value_json='\"ACTIVATED\"'")
exec_c.call("POST", f"{G106}/plans/{d_plan}/transition", {"to_status": "READY_FOR_FIRST_MONTH"})
d_st, d_body = d_gate(d_plan)
d_conds = d_body.get("conditions") or {}
check("d_gate_open_full: all nine conditions hold and the gate opens "
      "(read-time computation, nothing persisted)", d_st == 200
      and d_body.get("open") is True and len(d_conds) == 9
      and all((c or {}).get("ok") for c in d_conds.values()),
      f"{d_st} {d_body}")
check("d_gate_c8_not_applicable: condition 8 is a conditional branch -- "
      "no parallel run applies to this plan and no declaration path was "
      "used (C-11, B6 hand-off measurement)",
      "NOT_APPLICABLE" in str(
          (d_conds.get("c8_parallel_cutover") or {}).get("detail", "")),
      f"{d_conds.get('c8_parallel_cutover')}")
d_st, d_body = d_gate_check("payment_allocation", d_plan)
check("d_gate_open_check: DENY entry allowed once the gate is open",
      d_st == 200 and d_body.get("allowed") is True,
      f"{d_st} {detail_of(d_body)}")

# c3 substitution: same count, same amount, different identity -> closed.
d_row_a = _int(sql1(
    "SELECT id FROM import_staging_rows WHERE job_id="
    f"{d_job1} AND source_record_key='{esc(d_acct_a)}'"))
sql1(f"UPDATE import_staging_rows SET source_record_key='D-SUBSTITUTED' "
     f"WHERE id={d_row_a}")
d_st, d_body = d_gate(d_plan)
d_conds = d_body.get("conditions") or {}
check("d_gate_c3_substitution: replacing one required identity with "
      "another (same count, same amount) closes the gate (spec 10.4 "
      "identity-set invariant)", d_st == 200
      and d_body.get("open") is False
      and (d_conds.get("c3_identity_complete") or {}).get("ok") is False,
      f"{d_st} {d_body}")
sql1(f"UPDATE import_staging_rows SET source_record_key='{esc(d_acct_a)}' "
     f"WHERE id={d_row_a}")
d_st, d_body = d_gate(d_plan)
check("d_gate_c3_restored: gate reopens on read after the identity is "
      "restored (no persisted gate flag)", d_st == 200
      and d_body.get("open") is True, f"{d_st} {d_body}")

# ==========================================================================
# Section 10.5: post-RECONCILED difference -> SUSPENDED -> recovery.
# ==========================================================================
d_seg_a = _int(sql1(
    "SELECT s.id FROM opening_fund_segments s JOIN fund_ledger_entries e "
    f"ON e.id=s.fund_entry_id WHERE e.migration_batch_id={d_batch1} "
    f"AND e.fund_account_id={d_acct_a_id} ORDER BY s.id LIMIT 1"))
d_seg_b = _int(sql1(
    "SELECT s.id FROM opening_fund_segments s JOIN fund_ledger_entries e "
    f"ON e.id=s.fund_entry_id WHERE e.migration_batch_id={d_batch1} "
    f"AND e.fund_account_id={d_acct_b_id} ORDER BY s.id LIMIT 1"))
sql1(f"UPDATE opening_fund_segments SET amount=amount+1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_a}")
sql1(f"UPDATE opening_fund_segments SET amount=amount-1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_b}")
d_st, d_body = d_reconcile(d_job1)
d_rec_s = d_body.get("reconciliation") or {}
check("d_suspend_trigger: re-reconciliation after RECONCILED finds "
      "per-entry fund differences (grand total unchanged) and suspends "
      "the plan, keeping the RECONCILED history", d_st == 200
      and d_rec_s.get("zero_diff") is False
      and sum(1 for x in d_rec_s.get("differences") or []
              if x.startswith("E-FUND-EQ")) == 2
      and d_body.get("suspended") is True
      and sql1("SELECT status FROM onboarding_plans "
               f"WHERE id={d_plan}") == "SUSPENDED",
      f"{d_st} {d_body}")
d_st, d_body = d_gate(d_plan)
check("d_suspend_gate: SUSPENDED plan is fail-closed without waiting "
      "for evaluation (C-8)", d_st == 200
      and d_body.get("suspended") is True
      and d_body.get("open") is False, f"{d_st} {d_body}")
d_st, d_body = exec_c.call("POST", f"{G106}/plans/{d_plan}/recover",
                           {"correction_actor_id": 2})
check("d_recover_precondition: recovery before a confirmed zero-diff "
      "re-reconciliation is refused", d_st == 422
      and "E-RECOVERY-PRECONDITION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
sql1(f"UPDATE opening_fund_segments SET amount=amount-1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_a}")
sql1(f"UPDATE opening_fund_segments SET amount=amount+1, updated_at=UTC_TIMESTAMP(6) WHERE id={d_seg_b}")
d_st, d_body = d_reconcile(d_job1)
d_rep_fix = (d_body.get("report") or {}).get("id", -1)
d_st, d_body = d_confirm(d_job1, d_rep_fix, exec_c)
check("d_recover_rereconcile: corrected facts re-reconcile to zero "
      "differences and confirm", d_st == 200
      and job_status(d_job1) == "RECONCILED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = exec_c.call("POST", f"{G106}/plans/{d_plan}/recover",
                           {"correction_actor_id": 4})
check("d_recover_qualification: recovery confirmer must differ from the "
      "correction performer (section 18)", d_st == 403
      and "E-RECOVERY-QUALIFICATION" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_exec2.call("POST", f"{G106}/plans/{d_plan}/recover",
                            {"correction_actor_id": 2})
check("d_recover_ok: recovery restores IN_PROGRESS and leaves a "
      "recovery record (audit id + report ids)", d_st == 200
      and d_body.get("status") == "IN_PROGRESS"
      and bool((d_body.get("recovery") or {}).get("audit_id"))
      and (d_body.get("recovery") or {}).get("report_ids"),
      f"{d_st} {detail_of(d_body)}")

# ==========================================================================
# C-B5-6 condition 5: POSTED alone does not open the gate.
# ==========================================================================
d_acct_p = f"B5D{TAG[:4]}-P"
d_mk_account(d_acct_p, "7100021")
d_plan2 = d_mk_plan(
    f"PD-P-{TAG}", {"OPENING_BALANCE": {
        "status": "REQUIRED", "identity_keys": [d_acct_p]}},
    "2026-09-30", "2026-10-01")
d_job_p, d_st, d_body = d_opening_on(d_plan2, {
    "F1": [F1_H, f1(d_acct_p, 70000)]}, "2026-09-30", "2026-10-01")
exec_c.call("POST", f"{G106}/plans/{d_plan2}/transition", {"to_status": "READY_FOR_FIRST_MONTH"})
d_st, d_body = d_gate(d_plan2)
d_conds = d_body.get("conditions") or {}
check("d_gate_c5_posted_only: a POSTED (not RECONCILED) opening scope "
      "keeps the gate closed while identity completeness holds",
      d_st == 200 and d_body.get("open") is False
      and (d_conds.get("c5_opening_reconciled") or {}).get("ok") is False
      and (d_conds.get("c3_identity_complete") or {}).get("ok") is True,
      f"{d_st} {d_body}")

# ==========================================================================
# Section 10.6: UNRESOLVED items gate the RECONCILED decision.
# ==========================================================================
d_job_f11 = mk_job("OPENING", OPENING_PLAN)
upload(manager, d_job_f11, "import.xlsx", make_xlsx({
    "F11": [F11_H, row(F11_H, **{
        "事項キー": "MT-D2", "事項種別": "OTHER",
        "内容": "旧管理会社の精算書未着", "処置期限": "2027-01-31",
        "処置状態": "OPEN", "責任者キー": "2", "金額": 15000})]}))
declare(d_job_f11, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_f11)
d_st, d_body = execute(d_job_f11)
check("d_unresolved_setup: F11 matter without evidence posts as a root",
      d_st == 200 and job_status(d_job_f11) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = d_reconcile(d_job_f11)
d_rec_u = d_body.get("reconciliation") or {}
d_rep_u = (d_body.get("report") or {}).get("id", -1)
check("d_unresolved_blocks: an UNRESOLVED item with no attribution "
      "evidence blocks RECONCILED (E-UNRESOLVED in the differences)",
      d_st == 200 and d_rec_u.get("zero_diff") is False
      and any(x.startswith("E-UNRESOLVED")
              for x in d_rec_u.get("differences") or [])
      and (d_rec_u.get("unresolved") or {}).get("blocking") is True,
      f"{d_st} {d_body}")
d_st, d_body = d_confirm(d_job_f11, d_rep_u, exec_c)
check("d_unresolved_confirm_refused: confirm is refused while the "
      "UNRESOLVED item blocks (E-CTRL-TOTAL)", d_st == 422
      and "E-CTRL-TOTAL" in detail_of(d_body),
      f"{d_st} {detail_of(d_body)}")
sql1("UPDATE migration_batch_items SET source_payload=JSON_SET("
     "source_payload, '$.evidence_ref', 'B5D-EVIDENCE') WHERE "
     f"batch_id={batch_of(d_job_f11)} AND object_category='UNRESOLVED'")
d_st, d_body = d_reconcile(d_job_f11)
d_rec_u2 = d_body.get("reconciliation") or {}
check("d_unresolved_cleared: with evidence, isolation, due date and a "
      "responsible party set, the item no longer blocks zero-diff",
      d_st == 200 and d_rec_u2.get("zero_diff") is True
      and (d_rec_u2.get("unresolved") or {}).get("blocking") is False,
      f"{d_st} {d_body}")

# ==========================================================================
# C-B5-6 condition 6 + C-10 port: an F10 UNVERIFIABLE posting raises the
# section 7.5 guard; the blocking port reports the real guard count and
# the operation_cases NOT_LANDED meta (B6 hand-off for (ii)).
# ==========================================================================
d_acct_g = f"B5D{TAG[:4]}-G"
d_mk_account(d_acct_g, "7100031")
d_job_g = mk_job("OPENING", OPENING_PLAN)
upload(manager, d_job_g, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1(d_acct_g, 100000)],
    "F10": [F10_H, row(F10_H, **{
        "精算キー": "STL-D10", "義務連番": 1, "帰属根拠キー": "BK-D10",
        "未清償残額": 50000, "保管口座キー": d_acct_g,
        "実行主体": "旧管理会社", "試行日": "2026-11-20",
        "銀行証拠参照": "EV-D10", "出金証拠状態": "UNVERIFIABLE",
        "送金先当事者キー": "PA-PAY", "目的地バージョン": 1,
        "契约キー": "MC-1", "試行金額": 50000})]}))
declare(d_job_g, (("MC-1", "ITEMS_DECLARED"),))
walk_to_approved(d_job_g)
d_st, d_body = execute(d_job_g)
check("d_gate_c6_setup: F10 UNVERIFIABLE job posts and raises the guard",
      d_st == 200 and job_status(d_job_g) == "POSTED",
      f"{d_st} {detail_of(d_body)}")
d_st, d_body = manager.call(
    "GET", f"{G106}/first-month-gate/blocking-items")
check("d_blocking_port: C-10 query port returns the real guard count "
      "and the operation_cases LANDED connection (B6 C-10(ii))",
      d_st == 200 and _int(d_body.get("guard_unresolved")) >= 1
      and d_body.get("operation_cases_status") == "LANDED"
      and isinstance(d_body.get("operation_cases_blocking"), int)
      and _int(d_body.get("total"))
      == _int(d_body.get("guard_unresolved"))
      + _int(d_body.get("operation_cases_blocking")),
      f"{d_st} {d_body}")
d_st, d_body = d_gate(d_plan2)
d_conds = d_body.get("conditions") or {}
check("d_gate_c6_guard: one unresolved guard item closes the gate "
      "(condition 6)", d_st == 200 and d_body.get("open") is False
      and (d_conds.get("c6_no_blocking") or {}).get("ok") is False,
      f"{d_st} {d_body}")

# -- matrix sweep: every D_GATE_MATRIX entry through the gate-check port --
d_matrix_expect = {
    "invoice_generate": 403, "payment_allocation": 403,
    "fund_occupation": 403, "expense_payment": 403,
    "remittance_instruction": 403, "remittance_file_generate": 403,
    "refund_execute": 403, "month_close_prepare": 403,
    "month_close_execute": 403, "first_settlement_generate": 403,
    "external_delivery": 403,
    "master_data_reference_edit": 200, "trial_calculation": 200,
    "bank_statement_evidence_import": 200, "bank_statement_classify": 200,
    "bank_result_registration": 200, "existing_fact_confirmation": 200,
}
for d_op, d_expect in sorted(d_matrix_expect.items()):
    d_st, d_body = d_gate_check(d_op, d_plan2)
    check(f"d_matrix_entry[{d_op}]: gate-check port returns {d_expect} "
          "while the gate is closed", d_st == d_expect,
          f"{d_st} {detail_of(d_body)}")

# -- restore cutover domain states touched by this fragment -----------------
sql1("DELETE FROM system_configs WHERE config_key IN "
     "('cutover_state:management_fee','cutover_state:expenses',"
     "'cutover_state:remittance')")
for d_key, d_val in d_cutover_orig.items():
    sql1("INSERT INTO system_configs (config_key, value_json, updated_at) "
         f"VALUES ('{esc(d_key)}', '{esc(d_val)}', UTC_TIMESTAMP())")
