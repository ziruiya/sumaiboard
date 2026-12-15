# =====================================================================
# B5 fragment B (module B: spec sections 9.1 dry-run / 9.2 approval
# package / 9.3 formal import dual track).
# Correspondence with the prefreeze section 3 closure conditions:
#   C-B5-2  (approval package complete form) -> sections B2.0-B2.2
#   C-B5-3  (expiry mutation group)          -> section B2.3
#   C-B5-4  (M-059 start-of-posting recheck) -> sections B2.1 / B2.3
#   C-B5-5  (shared-lock discipline, C-1)    -> section B2.1 (audit
#             proof inside the posting transaction) + inventory doc
#   C-B5-8a (VALIDATED / PRECHECK split)     -> section B3.1
#   section 9.1 dry-run / IM-09 form         -> section B1
#   section 9.3 supplementary job path       -> section B3.2
#   section 9.3 idempotency / E-DUP-ROOT     -> section B3.3
# All top-level names carry the b_ prefix (fragment convention).
# =====================================================================
import json as b_json

register_template()


def b_row_id(job_id, key):
    return _int(sql1(
        "SELECT id FROM import_staging_rows "
        f"WHERE job_id={job_id} AND source_record_key='{esc(key)}'"))


def b_get_job(job_id):
    _st, body = manager.call("GET", f"{G106}/jobs/{job_id}")
    return body


def b_snapshot(job_id):
    body = b_get_job(job_id)
    summary = body.get("result_summary") or {}
    return summary.get("approval_snapshot") or {}


def b_dry_run(job_id, client=None):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/dry-run", {})


def b_approve(job_id):
    transition(job_id, "APPROVAL_PENDING")
    return transition(job_id, "APPROVED", client=exec_c)


def b_master_job(sheets, client=None, **extra):
    job_id = mk_job("MASTER", MASTER_PLAN, **extra)
    status, body = upload(client or manager, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id


def b_building(key, name=None):
    return row(M1_H, **{
        "物件キー": key, "物件コード": key,
        "物件名": name or f"Building {key}", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})


def b_party(key):
    return row(M3_H, **{
        "当事者キー": key, "当事者コード": key, "区分": "個人",
        "氏名／法人名": f"Party {key}"})


def b_entity_counts():
    return sql1(
        "SELECT CONCAT((SELECT COUNT(*) FROM buildings), ':', "
        "(SELECT COUNT(*) FROM parties), ':', "
        "(SELECT COUNT(*) FROM units), ':', "
        "(SELECT COUNT(*) FROM master_source_registry))")


# =====================================================================
# B0. Base fixture: one posted building / parties / unit set.
# =====================================================================
b_base_job = b_master_job({
    "M1": [M1_H, b_building("B-B0")],
    "M3": [M3_H] + [b_party(k) for k in
                    ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-B101", "物件キー": "B-B0", "部屋番号": "101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
})
b_st, b_body = b_dry_run(b_base_job)
check("9.1 setup: base job dry-run completes", b_st == 200,
      f"{b_st} {detail_of(b_body)}")
b_approve(b_base_job)
b_st, b_body = execute(b_base_job)
check("9.2 setup: base master job posts through the dry-run path",
      b_st == 200 and job_status(b_base_job) == "POSTED",
      f"{b_st} {detail_of(b_body)}")
sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'B5 plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
sql1("""INSERT INTO fund_accounts
  (tenant_id, account_code, account_name, account_type, currency,
   is_simulated, status)
  VALUES (1, 'ACC-B1', 'B1 Account', 'ORDINARY', 'JPY', 0, 'ACTIVE')""")

# =====================================================================
# B1. Section 9.1 dry-run: prediction, versioning, zero business
# writes (IM-09 form), conflict list.
# =====================================================================
b_job1 = b_master_job({
    "M1": [M1_H, b_building("B-B1")],
    "M3": [M3_H, b_party("PA-B1")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-B201", "物件キー": "B-B1", "部屋番号": "201",
        "所有者キー": "PA-B1", "募集賃料": 70000})],
})
b_before = b_entity_counts()
b_st, b_body = b_dry_run(b_job1)
check("9.1: dry-run drives VALIDATION_DONE -> DRY_RUN_DONE and "
      "returns version 1 with a report hash",
      b_st == 200 and b_body.get("version") == 1
      and b_body.get("job_status") == "DRY_RUN_DONE"
      and bool(b_body.get("report_hash")),
      f"{b_st} {detail_of(b_body)}")
check("9.1/IM-09: dry-run writes zero business entities or roots",
      b_entity_counts() == b_before,
      f"{b_before} -> {b_entity_counts()}")
b_summary = b_body.get("summary") or {}
check("9.1: prediction counts the candidate set (3 rows)",
      (b_summary.get("counts") or {}).get("candidates") == 3
      and (b_summary.get("counts") or {}).get("total") == 3,
      b_json.dumps(b_summary.get("counts")))
check("9.1: report body is stored as a stored_files version and "
      "the metadata row matches its hash",
      sql1("SELECT sha256 FROM stored_files WHERE id="
           f"{b_body.get('report_file_id')}") == b_body.get("report_hash")
      and sql1("SELECT CONCAT(version, ':', report_hash) "
               "FROM import_dry_run_reports "
               f"WHERE job_id={b_job1} AND version=1")
      == f"1:{b_body.get('report_hash')}",
      f"{b_body.get('report_file_id')}")
b_st, b_body2 = b_dry_run(b_job1)
check("9.1: dry-run is repeatable and every run is a new version",
      b_st == 200 and b_body2.get("version") == 2
      and sql1("SELECT COUNT(*) FROM import_dry_run_reports "
               f"WHERE job_id={b_job1}") == "2",
      f"{b_st} {detail_of(b_body2)}")
b_fresh = mk_job("MASTER", MASTER_PLAN)
b_st, b_body3 = b_dry_run(b_fresh)
check("9.1: dry-run from a non-validated state is refused "
      "(E-DRYRUN-STATE)",
      b_st == 409 and "E-DRYRUN-STATE" in detail_of(b_body3),
      f"{b_st} {detail_of(b_body3)}")

# OPENING prediction: fund equation proven = attributed +
# unidentified + free.
b_job_op = mk_job("OPENING", OPENING_PLAN)
upload(manager, b_job_op, "import.xlsx", make_xlsx({
    "F1": [F1_H, f1("ACC-B1", 100000, 10000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-B1", "入金日": "2026-11-15",
        "支払人名義": "Payer B1", "金額": 30000,
        "保管口座キー": "ACC-B1", "銀行明細参照": "BANK-B1"})],
}))
b_st, b_body = b_dry_run(b_job_op)
b_eq = (b_body.get("summary") or {}).get("fund_equation") or []
check("9.1: OPENING dry-run recomputes the fund equation "
      "(proven 100000 = attributed 30000 + unidentified 10000 "
      "+ free 60000)",
      b_st == 200 and len(b_eq) == 1
      and b_eq[0].get("proven") == 100000
      and b_eq[0].get("attributed") == 30000
      and b_eq[0].get("unidentified") == 10000
      and b_eq[0].get("unattributed_free") == 60000
      and b_eq[0].get("overflow") is False,
      f"{b_st} {b_json.dumps(b_eq)}")

# Conflict prediction: re-importing a posted key with a different
# payload is predicted as a root conflict in the report.
b_job_conf = b_master_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-B0", "物件コード": "B-B0",
        "物件名": "B0 Renamed Elsewhere", "住所": "Osaka 5-5",
        "建物種別": "マンション"})],
})
b_st, b_body = b_dry_run(b_job_conf)
b_reports = sql1(
    "SELECT summary FROM import_dry_run_reports "
    f"WHERE job_id={b_job_conf} AND version=1")
b_conf_types = []
try:
    b_conf_types = [c.get("type") for c in
                    (b_json.loads(b_reports) or {}).get(
                        "conflicts") or []]
except Exception:  # noqa: BLE001 - detail carries the raw text
    pass
check("9.1: a same-key different-payload row is predicted in the "
      "conflict list of the dry-run report (E-DUP-ROOT)",
      b_st == 200 and "E-DUP-ROOT" in b_conf_types,
      f"{b_st} {b_reports[:200]}")

# =====================================================================
# B2. Section 9.2 approval package.
# =====================================================================
# B2.0 structural: the stored snapshot carries every component.
b_job_s = b_master_job({
    "M1": [M1_H, b_building("B-B2")],
    "M3": [M3_H, b_party("PA-B2")],
})
b_dry_run(b_job_s)
transition(b_job_s, "APPROVAL_PENDING")
b_snap = b_snapshot(b_job_s)
b_ext = b_snap.get("external") or {}
check("9.2/C-B5-2: approval binding stores the external snapshot "
      "(accounts/destinations/shares/roots + summary hash + capture "
      "time) and the candidate-set hash",
      bool(b_snap.get("captured_at"))
      and bool(b_ext.get("summary_hash"))
      and "accounts" in b_ext and "destinations" in b_ext
      and "shares" in b_ext and "roots" in b_ext
      and bool(b_snap.get("candidate_set_hash"))
      and bool(b_snap.get("dispositions_hash")),
      b_json.dumps(b_snap)[:240])
check("9.2/C-B5-2: the snapshot binds the latest dry-run report",
      (b_snap.get("dry_run") or {}).get("version") == 1
      and bool((b_snap.get("dry_run") or {}).get("report_hash")),
      b_json.dumps(b_snap.get("dry_run")))
b_job_nodry = b_master_job({
    "M1": [M1_H, b_building("B-B2")],
    "M3": [M3_H, b_party("PA-B2")],
})
transition(b_job_nodry, "APPROVAL_PENDING")
check("9.2/C-B5-2: the latest dry-run report is a package "
      "component (identical inputs with and without a dry-run hash "
      "to different packages)",
      b_get_job(b_job_nodry).get("approval_package_hash")
      != b_get_job(b_job_s).get("approval_package_hash")
      and (b_snapshot(b_job_nodry).get("dry_run") is None),
      f"{b_get_job(b_job_nodry).get('approval_package_hash')} vs "
      f"{b_get_job(b_job_s).get('approval_package_hash')}")

# B2.1 happy path + M-059 audit proof inside the posting txn.
transition(b_job_s, "APPROVED", client=exec_c)
b_st, b_body = execute(b_job_s)
check("9.2: approved job posts; the M-059 recheck audit is "
      "committed inside the posting transaction",
      b_st == 200 and job_status(b_job_s) == "POSTED"
      and _int(sql1(
          "SELECT COUNT(*) FROM audit_events "
          "WHERE action='g106.jobs.approval_recheck' "
          f"AND object_id={b_job_s}")) >= 1,
      f"{b_st} {detail_of(b_body)}")

# B2.3 expiry mutation group: one fresh approved job per component.
def b_mutation_job(sheets, **extra):
    job_id = b_master_job(sheets, **extra)
    b_dry_run(job_id)
    b_approve(job_id)
    return job_id


def b_expect_expired(name, job_id, extra_detail=""):
    st, body = execute(job_id)
    check(name,
          st == 409 and "E-APPROVAL-EXPIRED" in detail_of(body)
          and job_status(job_id) == "APPROVAL_EXPIRED",
          f"{st} {detail_of(body)} {extra_detail}")


# (1) staging payload change after approval.
b_m1 = b_mutation_job({"M1": [M1_H, b_building("B-M1")]})
manager.call("POST",
             f"{G106}/jobs/{b_m1}/staging-rows/"
             f"{b_row_id(b_m1, 'B-M1')}/revise",
             {"normalized_payload": {
                 "building_code": "B-M1", "building_name": "Changed",
                 "address": "Nagoya 9-9", "building_type": "APARTMENT"}})
b_expect_expired(
    "9.2/C-B5-3: staging payload change after approval expires "
    "the package", b_m1)

# (2) candidate subset change after approval (SQL: external writer).
b_m2 = b_mutation_job({
    "M1": [M1_H, b_building("B-M2")],
    "M3": [M3_H, b_party("PA-M2")],
})
sql1("UPDATE import_staging_rows SET candidate_flag=0 "
     f"WHERE job_id={b_m2} AND source_record_key='PA-M2'")
b_expect_expired(
    "9.2/C-B5-3: candidate subset change after approval expires "
    "the package", b_m2)

# (3) destination truth change: the referenced destination version
# is confirmed after approval -- identity changed, qualification
# improved, still expired (M-059: qualification is no substitute
# for identity).
b_m3 = b_mutation_job({
    "M1": [M1_H, b_building("B-M3")],
    "M3": [M3_H] + [b_party(k) for k in ("PA-OWN", "PA-PRI", "PA-PAY")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-M301", "物件キー": "B-M3", "部屋番号": "301",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
    "M5": [M5_H, m5_row("MC-M3", "MC-M3")],
    "M5U": [M5U_H, m5u_row("CU-M3", "MC-M3", "U-M301")],
})
check("9.2 setup: the contract job's snapshot references the "
      "destination version it will remit to",
      len(((b_snapshot(b_m3).get("external") or {})
            .get("destinations") or [])) == 1,
      b_json.dumps((b_snapshot(b_m3).get("external") or {})
                   .get("destinations"))[:200])
sql1("DELETE FROM remittance_destinations "
     f"WHERE payee_party_id={party_id('PA-PAY')} "
     "AND destination_version=1")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")
b_expect_expired(
    "9.2/C-B5-3+C-B5-4: the referenced destination version is "
    "re-issued after approval (same version label, new row "
    "identity) -- the package expires even though the new row "
    "is fully qualified", b_m3)
check("9.2/C-B5-4: the expired posting submitted no contract",
      contract_id("MC-M3") in ("", "-1")
      or sql1("SELECT COUNT(*) FROM management_contracts "
              "WHERE contract_code='MC-M3'") == "0",
      contract_id("MC-M3"))
sql1("UPDATE remittance_destinations SET status='ACTIVE' "
     f"WHERE payee_party_id={party_id('PA-PAY')} "
     "AND destination_version=1")

# (4) existing shares composition change after approval.
b_m4 = b_mutation_job({
    "M3": [M3_H, b_party("PA-M4")],
    "M4": [["持分キー", "部屋キー", "所有者キー", "持分分子", "持分分母",
            "効力開始日", "効力終了日", "取得事由", "備考"],
           ["SH-M4-1", "U-B101", "PA-OWN", 1, 2, "2026-04-01", "",
            "期初", ""],
           ["SH-M4-2", "U-B101", "PA-M4", 1, 2, "2026-04-01", "",
            "期初", ""]],
})
b_unit_b101 = sql1(
    "SELECT target_entity_id FROM master_source_registry "
    "WHERE source_identity_key LIKE '%:UNIT:U-B101'")
sql1("INSERT INTO ownership_shares (tenant_id, unit_id, party_id, "
     "share_numerator, share_denominator, valid_from, valid_to, "
     "acquisition_reason, created_actor_type) VALUES "
     f"(1, {b_unit_b101}, {party_id('PA-TEN')}, 1, 4, '2027-01-01', "
     "NULL, 'PURCHASE', 'USER')")
b_expect_expired(
    "9.2/C-B5-3: existing shares composition change after "
    "approval expires the package", b_m4)
sql1("DELETE FROM ownership_shares WHERE unit_id="
     f"{b_unit_b101} AND valid_from='2027-01-01'")

# (5) root registry state change after approval. The re-import
# job is built through the staging-row API (identical payload, so
# the row is a candidate) because a file re-upload of identical
# content is deduplicated by the intake guard.
b_root_job = b_master_job({"M1": [M1_H, b_building("B-R1")]})
b_dry_run(b_root_job)
b_approve(b_root_job)
execute(b_root_job)
b_r1_norm = sql1(
    "SELECT normalized_payload FROM import_staging_rows "
    f"WHERE job_id={b_root_job} AND source_record_key='B-R1'")
b_m5 = mk_job("MASTER", MASTER_PLAN)
manager.call("POST", f"{G106}/jobs/{b_m5}/staging-rows", {
    "file_seq": 1, "sheet_kind": "M1", "row_no": 1,
    "source_record_key": "B-R1", "object_category": "BUILDING",
    "raw_payload": b_json.loads(b_r1_norm),
    "normalized_payload": b_json.loads(b_r1_norm),
    "candidate_flag": 1, "row_status": "VALID"})
for b_state in ("PARSING", "VALIDATING", "VALIDATION_DONE"):
    transition(b_m5, b_state)
b_dry_run(b_m5)
b_approve(b_m5)
sql1("UPDATE master_source_registry SET status='REVOKED' "
     "WHERE source_identity_key LIKE '%:BUILDING:B-R1'")
b_expect_expired(
    "9.2/C-B5-3: root registry state change after approval "
    "expires the package", b_m5)
sql1("UPDATE master_source_registry SET status='ACTIVE' "
     "WHERE source_identity_key LIKE '%:BUILDING:B-R1'")

# (6) declared totals change after approval.
b_m6 = b_mutation_job(
    {"M1": [M1_H, b_building("B-M6")]},
    declared_totals={"counts": {"BUILDING": 1}})
sql1("UPDATE onboarding_import_jobs SET "
     "declared_totals='{\"counts\": {\"BUILDING\": 2}}' "
     f"WHERE id={b_m6}")
b_expect_expired(
    "9.2/C-B5-3: declared control totals change after approval "
    "expires the package", b_m6)

# (7) disposition change after approval expires immediately. The
# job is created by the executive so the manager may dispose.
b_m7_code = f"B5-{uuid.uuid4().hex[:8]}"
b_st, b_body = exec_c.call("POST", f"{G106}/jobs", {
    "job_code": b_m7_code, "plan_id": MASTER_PLAN, "track": "MASTER",
    "source_system": SYSTEM, "source_namespace": NS,
    "source_description": "b5 module B fixture",
    "template_code": TEMPLATE_CODE, "template_version": 1,
    "file_set": {"files": []}})
b_m7_job = b_body.get("id", -1)
JOB_CODES[b_m7_job] = b_m7_code
upload(exec_c, b_m7_job, "import.xlsx", make_xlsx({
    "M1": [M1_H, b_building("B-M7")],
    "M3": [M3_H, b_party("PA-M7")],
    "M2": [M2_H + ["管理状態", "占有状態"],
           row(M2_H, **{"部屋キー": "U-M701", "物件キー": "B-M7",
                        "部屋番号": "701", "所有者キー": "PA-M7",
                        "募集賃料": 80000}) + ["管理中", "入居中"]],
}))
walk_to_approved(b_m7_job)
manager.call("POST",
             f"{G106}/jobs/{b_m7_job}/rows/"
             f"{b_row_id(b_m7_job, 'U-M701')}/disposition",
             {"disposition": "ACCEPT",
              "target_error_codes": ["W-STATUS-REF"]})
check("9.2/C-B5-3: a disposition recorded after approval expires "
      "the approval at once (aggregate change)",
      job_status(b_m7_job) == "APPROVAL_EXPIRED",
      job_status(b_m7_job))

# (8) plan version change after approval.
b_m8 = b_mutation_job({"M1": [M1_H, b_building("B-M8")]})
b_orig_scopes = sql1(
    f"SELECT required_scopes FROM onboarding_plans "
    f"WHERE id={MASTER_PLAN}")
sql1("UPDATE onboarding_plans SET required_scopes="
     "'{\"BUILDING\": {\"status\": \"REQUIRED\", "
     "\"identity_keys\": [\"BLD-1\", \"BLD-2\"]}, "
     "\"OPENING_ACCOUNTS\": {\"status\": \"NOT_APPLICABLE\", "
     "\"reason\": \"no opening balances\"}}' "
     f"WHERE id={MASTER_PLAN}")
b_expect_expired(
    "9.2/C-B5-3: plan version change after approval expires "
    "the package", b_m8)
sql1(f"UPDATE onboarding_plans SET required_scopes="
     f"'{esc(b_orig_scopes)}' WHERE id={MASTER_PLAN}")

# Recovery: an expired job re-runs dry-run + approval and posts.
transition(b_m1, "DRY_RUN_DONE")
b_st, b_body = b_dry_run(b_m1)
b_approve(b_m1)
b_st, b_body = execute(b_m1)
check("9.2: after expiry the job recovers only through a new "
      "dry-run and a new approval, then posts",
      b_st == 200 and job_status(b_m1) == "POSTED",
      f"{b_st} {detail_of(b_body)} {job_status(b_m1)}")

# =====================================================================
# B3. Section 9.3 formal import: VALIDATED / PRECHECK, supplementary
# jobs, idempotency and conflicts.
# =====================================================================
# B3.1 role split of validation runs.
b_v_job = b_master_job({"M1": [M1_H, b_building("B-V1")]})
b_v = b_get_job(b_v_job)
check("9.3/C-B5-8a: a manager validation run is recorded as "
      "VALIDATED (validated_by set, kind VALIDATED)",
      str(b_v.get("validated_by")) == "2"
      and ((b_v.get("result_summary") or {}).get("validation")
           or {}).get("kind") == "VALIDATED",
      b_json.dumps(b_v.get("result_summary"))[:200])
b_st, b_body = finance.call(
    "POST", f"{G106}/jobs/{b_v_job}/validate", {})
b_v = b_get_job(b_v_job)
check("9.3/C-B5-8a: an hq_finance validation run is a PRECHECK "
      "only -- it never creates VALIDATED (validated_by unchanged, "
      "prechecked_by recorded)",
      b_st == 200 and b_body.get("validation_kind") == "PRECHECK"
      and str(b_v.get("validated_by")) == "2"
      and str(b_v.get("prechecked_by")) == "3"
      and ((b_v.get("result_summary") or {}).get("validation")
           or {}).get("kind") == "PRECHECK",
      f"{b_st} {detail_of(b_body)} "
      f"{b_json.dumps(b_v.get('result_summary'))[:200]}")
b_st, b_body = manager.call(
    "POST", f"{G106}/jobs/{b_v_job}/validate", {})
check("9.3/C-B5-8a: a later manager run restores the VALIDATED "
      "distinction",
      b_st == 200 and b_body.get("validation_kind") == "VALIDATED",
      f"{b_st} {detail_of(b_body)}")

# B3.2 supplementary job: unposted rows go through a NEW job that
# references the original; the original has no re-POSTING path.
b_sup1 = mk_job("MASTER", MASTER_PLAN)
upload(manager, b_sup1, "import.xlsx", make_xlsx({
    "M1": [M1_H, b_building("B-S1")],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-S1", "当事者コード": "PA-S1", "区分": "個人",
        "氏名／法人名": ""})],
}))
check("9.3 setup: the invalid party row is REJECTED in job 1",
      row_of(b_sup1, "M3", "PA-S1") == "REJECTED:0",
      row_of(b_sup1, "M3", "PA-S1"))
b_dry_run(b_sup1)
b_approve(b_sup1)
execute(b_sup1)
check("9.3 setup: job 1 posts its valid subset",
      job_status(b_sup1) == "POSTED", job_status(b_sup1))
b_st, b_body = execute(b_sup1)
check("9.3: a POSTED job has no in-job re-POSTING path "
      "(execute refused)",
      b_st == 409 and job_status(b_sup1) == "POSTED",
      f"{b_st} {detail_of(b_body)}")
b_st, b_body = transition(b_sup1, "POSTING")
check("9.3: the generic transition cannot re-enter POSTING",
      b_st == 409 and "E-POST-VIA-EXECUTE" in detail_of(b_body),
      f"{b_st} {detail_of(b_body)}")
b_sup2 = b_master_job(
    {"M3": [M3_H, b_party("PA-S1")]}, origin_job_id=b_sup1)
b_dry_run(b_sup2)
b_approve(b_sup2)
b_st, b_body = execute(b_sup2)
check("9.3: the supplementary job references the original job "
      "and posts the corrected row through the full path",
      b_st == 200 and job_status(b_sup2) == "POSTED"
      and str(b_get_job(b_sup2).get("origin_job_id")) == str(b_sup1)
      and party_id("PA-S1") not in ("", "-1"),
      f"{b_st} {detail_of(b_body)}")

# B3.3 idempotency / conflict via the staging-row API (rows that
# reach posting as candidates with an existing root).
b_base_norm = sql1(
    "SELECT normalized_payload FROM import_staging_rows "
    f"WHERE job_id={b_base_job} AND source_record_key='B-B0'")


def b_direct_job(payload):
    job_id = mk_job("MASTER", MASTER_PLAN)
    manager.call("POST", f"{G106}/jobs/{job_id}/staging-rows", {
        "file_seq": 1, "sheet_kind": "M1", "row_no": 1,
        "source_record_key": "B-B0", "object_category": "BUILDING",
        "raw_payload": payload, "normalized_payload": payload,
        "candidate_flag": 1, "row_status": "VALID"})
    for state in ("PARSING", "VALIDATING", "VALIDATION_DONE"):
        transition(job_id, state)
    b_dry_run(job_id)
    b_approve(job_id)
    return job_id


b_idem = b_direct_job(b_json.loads(b_base_norm))
b_st, b_body = execute(b_idem)
check("9.3: same key + same payload returns the existing entity "
      "(idempotent hit, job POSTED)",
      b_st == 200 and job_status(b_idem) == "POSTED"
      and _int(str(b_body.get("idempotent"))) >= 1,
      f"{b_st} {detail_of(b_body)} {b_json.dumps(b_body)[:200]}")
b_diff_payload = b_json.loads(b_base_norm)
b_diff_payload["building_name"] = "B0 Renamed"
b_dup = b_direct_job(b_diff_payload)
b_st, b_body = execute(b_dup)
check("9.3: same key + different payload is E-DUP-ROOT recorded "
      "on the job report (not an unhandled exception)",
      b_st == 409 and "E-DUP-ROOT" in detail_of(b_body)
      and job_status(b_dup) == "POST_FAILED"
      and "E-DUP-ROOT" in errors_of(b_dup, "B-B0"),
      f"{b_st} {detail_of(b_body)} {errors_of(b_dup, 'B-B0')}")
