# ==========================================================================
# B5 road 3b (supplementary) fragment: frozen spec 9.5 "qualification
# loss effect" (資格喪失効果) -- connection of the g103-side
# eligibility points to registration_revoked_at.
#
# Road 3 landed the revocation procedure and three connections inside
# g106 only (native-code resolution E-REVOKED-ENTITY, posting-time
# destination revalidation, share-gate evaluation). This fragment
# verifies the additive g103 connections (domain_g103.py,
# assert_not_revoked103 / entity_revoked103, error E-REVOKED-ENTITY,
# HTTP 409 -- the same form as the g106 connections):
#   coverage calculation   : contract_for_unit_at (via meter reading)
#   occupancy derivation   : lease_for_unit_at (via meter reading)
#   fund calculation       : management-fees/generate (explicit + the
#                            all-contracts branch exclusion),
#                            settlements/generate, expenses create
#   unit eligibility       : utility-meters create on a revoked unit
# Positive controls: the same g103 routes on the non-revoked sibling
# contract / lease / unit pass as before.
# ==========================================================================

# The demo seed carries month_closes 2026-11 as PREPARED, which would
# period-lock every c2 g103 write (same seed handling as the g103
# suites: test_g103_fee.py deletes these two rows at start).
sql1("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")

# -- C2 fixtures: a fresh building / units / contracts / leases ---------
c2_job1, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-C2", "物件コード": "B-C2", "物件名": "C2 Building",
        "住所": "Nagoya 4-4", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-C2O", "PA-C2T")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-C2", "部屋番号": u,
                     "所有者キー": "PA-C2O", "募集賃料": 70000})
        for u in ("U-C2A", "U-C2B", "U-C2C")],
})
walk_to_approved(c2_job1)
c2_st, c2_body = execute(c2_job1)
check("c2 fixture: building/parties/units job posts",
      c2_st == 200 and job_status(c2_job1) == "POSTED",
      f"{c2_st} {detail_of(c2_body)}")

c2_job2, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-C2R", "MC-C2R"), m5_row("MC-C2L", "MC-C2L")],
    "M5U": [M5U_H, m5u_row("CU-C2R", "MC-C2R", "U-C2A"),
            m5u_row("CU-C2L", "MC-C2L", "U-C2B")],
    "M6": [M6_H, m6_row("L-C2R", "L-C2R", **{
               "部屋キー": "U-C2A", "借主キー": "PA-C2T"}),
           m6_row("L-C2L", "L-C2L", **{
               "部屋キー": "U-C2B", "借主キー": "PA-C2T"})],
    "M6P": [M6P_H, m6p_row("LP-C2R", "L-C2R", "PA-C2T", "LESSEE"),
            m6p_row("LP-C2RG", "L-C2R", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0}),
            m6p_row("LP-C2L", "L-C2L", "PA-C2T", "LESSEE"),
            m6p_row("LP-C2LG", "L-C2L", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(c2_job2)
c2_st, c2_body = execute(c2_job2)
check("c2 fixture: contracts/leases job posts",
      c2_st == 200 and job_status(c2_job2) == "POSTED",
      f"{c2_st} {detail_of(c2_body)}")

c2_mc_rev = _int(contract_id("MC-C2R"))
c2_mc_live = _int(contract_id("MC-C2L"))
c2_unit_a = _int(sql1("SELECT id FROM units WHERE tenant_id=1 "
                      "AND unit_number='U-C2A'"))
c2_unit_b = _int(sql1("SELECT id FROM units WHERE tenant_id=1 "
                      "AND unit_number='U-C2B'"))
c2_unit_c = _int(sql1("SELECT id FROM units WHERE tenant_id=1 "
                      "AND unit_number='U-C2C'"))
c2_lease_rev = _int(sql1("SELECT id FROM leases WHERE tenant_id=1 "
                         "AND lease_code='L-C2R'"))
c2_lease_live = _int(sql1("SELECT id FROM leases WHERE tenant_id=1 "
                          "AND lease_code='L-C2L'"))
check("c2 fixture: entity ids resolved",
      c2_mc_rev > 0 and c2_mc_live > 0 and c2_unit_a > 0
      and c2_unit_b > 0 and c2_unit_c > 0
      and c2_lease_rev > 0 and c2_lease_live > 0,
      f"mc_rev={c2_mc_rev} mc_live={c2_mc_live} ua={c2_unit_a} "
      f"ub={c2_unit_b} uc={c2_unit_c} lr={c2_lease_rev} "
      f"ll={c2_lease_live}")

# Revoke (entity layer) the R-side contract, the R-side lease and the
# spare unit, through the road-3 procedure (spec 9.5).
for c2_frag, c2_label in (("MGMT_CONTRACT:MC-C2R", "contract MC-C2R"),
                          ("LEASE:L-C2R", "lease L-C2R"),
                          ("UNIT:U-C2C", "unit U-C2C")):
    c2_root = c_root_id(c2_frag)
    c2_st, c2_body = exec_c.call(
        "POST", f"{G106}/registry/roots/{c2_root}/revoke-entity",
        {"reason": "c2 fixture: registered in error"})
    check(f"c2 fixture: entity revocation lands for {c2_label}",
          c2_st == 200, f"{c2_st} {detail_of(c2_body)} root={c2_root}")

# -- fund calculation: management fee generation ------------------------
c2_st, c2_body = finance.call(
    "POST", f"{G103}/management-fees/generate",
    {"management_contract_id": c2_mc_rev, "period_month": "2026-11-01"})
check("9.5 g103 fee generation: revoked contract is blocked with "
      "E-REVOKED-ENTITY (fund calculation does not include it)",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call(
    "POST", f"{G103}/management-fees/generate",
    {"management_contract_id": c2_mc_live, "period_month": "2026-11-01"})
check("9.5 g103 fee generation (positive control): live contract "
      "generates as before",
      c2_st == 200 and "E-REVOKED-ENTITY" not in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call(
    "POST", f"{G103}/management-fees/generate",
    {"period_month": "2026-10-01"})
c2_all_ids = [r.get("management_contract_id")
              for r in (c2_body.get("results") or [])
              if isinstance(r, dict)] \
    if isinstance(c2_body, dict) else []
check("9.5 g103 fee generation (all-contracts branch): revoked "
      "contract is excluded from the batch, live contract remains",
      c2_st == 200 and c2_mc_rev not in c2_all_ids
      and c2_mc_live in c2_all_ids,
      f"{c2_st} rev_in={c2_mc_rev in c2_all_ids} "
      f"live_in={c2_mc_live in c2_all_ids} n={len(c2_all_ids)}")

# -- fund calculation: settlement generation ----------------------------
c2_st, c2_body = finance.call(
    "POST", f"{G103}/settlements/generate",
    {"management_contract_id": c2_mc_rev, "period_month": "2026-11-01"})
check("9.5 g103 settlement generation: revoked contract is blocked "
      "with E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call(
    "POST", f"{G103}/settlements/generate",
    {"management_contract_id": c2_mc_live, "period_month": "2026-11-01"})
check("9.5 g103 settlement generation (positive control): live "
      "contract is not blocked by the revocation check",
      "E-REVOKED-ENTITY" not in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")

# -- fund calculation: expense creation ---------------------------------
c2_st, c2_body = manager.call("POST", f"{G103}/expenses", {
    "management_contract_id": c2_mc_rev, "source_type": "MANUAL",
    "source_reference": f"C2-EXP-R-{TAG}", "description": "c2 revoked",
    "amount": 1000, "tax_amount": 0})
check("9.5 g103 expense create: revoked contract is blocked with "
      "E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = manager.call("POST", f"{G103}/expenses", {
    "management_contract_id": c2_mc_live, "source_type": "MANUAL",
    "source_reference": f"C2-EXP-L-{TAG}", "description": "c2 live",
    "amount": 1000, "tax_amount": 0})
check("9.5 g103 expense create (positive control): live contract "
      "accepts the expense as before",
      c2_st == 201, f"{c2_st} {detail_of(c2_body)}")

# -- occupancy derivation + coverage: meter readings --------------------
c2_st, c2_body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": f"C2MTR-A-{TAG}", "unit_id": c2_unit_a,
    "meter_type": "WATER"})
c2_meter_a = c2_body.get("id", -1) if isinstance(c2_body, dict) else -1
check("c2 fixture: meter on the revoked-lease unit is created "
      "(the unit itself is not revoked)",
      c2_st == 201, f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": c2_meter_a, "reading_date": "2026-11-15",
    "service_month": "2026-11-01", "current_value": 100})
check("9.5 g103 meter reading: occupancy derivation hits the revoked "
      "lease and blocks with E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")
c2_st, c2_body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": f"C2MTR-B-{TAG}", "unit_id": c2_unit_b,
    "meter_type": "WATER"})
c2_meter_b = c2_body.get("id", -1) if isinstance(c2_body, dict) else -1
c2_st, c2_body = manager.call("POST", f"{G103}/meter-readings", {
    "meter_id": c2_meter_b, "reading_date": "2026-11-15",
    "service_month": "2026-11-01", "current_value": 100})
check("9.5 g103 meter reading (positive control): live lease/unit "
      "derives and the reading is created as before",
      c2_st == 201, f"{c2_st} {detail_of(c2_body)}")

# -- unit eligibility: meter creation on a revoked unit -----------------
c2_st, c2_body = finance.call("POST", f"{G103}/utility-meters", {
    "meter_code": f"C2MTR-C-{TAG}", "unit_id": c2_unit_c,
    "meter_type": "WATER"})
check("9.5 g103 meter create: revoked unit is blocked with "
      "E-REVOKED-ENTITY",
      c2_st == 409 and "E-REVOKED-ENTITY" in detail_of(c2_body),
      f"{c2_st} {detail_of(c2_body)}")


# ==========================================================================
# Coordinator supplementary section (integration): section 7.3 landing
# revalidation connection for section 9.5 revocation. The integrated
# candidate already carries the connection in domain_g106
# (_revalidate_destination catches E-REVOKED-ENTITY from
# resolve_ref_entity and fails the posting with E-REVALIDATION);
# road 3b's fragment verified the g103 side only, so the landing-side
# permanent checks are added here at integration (disclosed in the
# review package).
# ==========================================================================
c2_job3, _s, _b = run_job({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-C2P", "当事者コード": "PA-C2P", "区分": "個人",
        "氏名／法人名": "Party PA-C2P"})]})
walk_to_approved(c2_job3)
c2_st, c2_body = execute(c2_job3)
check("c2/7.3 fixture: payee party job posts",
      c2_st == 200 and job_status(c2_job3) == "POSTED",
      f"{c2_st} {detail_of(c2_body)}")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-C2P')}, 1, '0001', '001', 'ORDINARY',
   '7654321', 'C2 Payee', 'ACTIVE', '2026-01-01', 'USER')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-C2T')}, 1, '0001', '001', 'ORDINARY',
   '7654322', 'C2 Tenant', 'ACTIVE', '2026-01-01', 'USER')""")
c2_acct_st, c2_acct_body = exec_c.call("POST", f"{G103}/fund-accounts", {
    "account_code": f"C2-{TAG}", "account_name": f"C2-{TAG}",
    "account_type": "OWNER_FUNDS", "is_simulated": False,
    "bank_code": "0010", "branch_code": "010",
    "bank_account_type": "ORDINARY", "bank_account_number": "7654321",
    "bank_account_holder": "ビーヨン",
    "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
check("c2/7.3 fixture: fund account created",
      c2_acct_st in (200, 201), f"{c2_acct_st} {detail_of(c2_acct_body)}")
c2_root_c2p = _int(sql1(
    "SELECT id FROM master_source_registry WHERE tenant_id=1 "
    f"AND source_identity_key='{SYSTEM}:{NS}:PARTY:PA-C2P'"))
c2_st, c2_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c2_root_c2p}/revoke-entity",
    {"reason": "c2 landing revalidation fixture"})
check("c2/7.3 fixture: payee party entity revocation lands",
      c2_st == 200
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={party_id('PA-C2P')}") != "NULL",
      f"{c2_st} {detail_of(c2_body)}")


def c2_f10_job(payee, basis, settlement):
    # The F1 row rides in the same job (the pattern of fragment D's
    # section 10.4 setup): without it the F10 basis reference stays
    # unresolved (W-OPENING-REF) and the row is held before the
    # payee revalidation is ever reached.
    return opening_job(
        {"F1": [F1_H, row(F1_H, **{
            "精算キー": settlement, "口座キー": f"C2-{TAG}",
            "残高区分": "CUSTODY_SEGREGATED", "確定残高": 30000,
            "証明済金額": 30000, "未識別金額": 0, "根拠参照": "EV-C2"})],
         "F10": [F10_H, row(F10_H, **{
            "精算キー": settlement, "義務連番": 1, "帰属根拠キー": basis,
            "未清償残額": 30000, "保管口座キー": f"C2-{TAG}",
            "実行主体": "旧管理会社", "試行日": "2026-11-20",
            "銀行証拠参照": "EV-C2", "出金証拠状態": "UNVERIFIABLE",
            "送金先当事者キー": payee, "目的地バージョン": 1,
            "契约キー": "MC-C2L", "試行金額": 30000})]},
        declarations=(("MC-C2L", "ITEMS_DECLARED"),))


c2_job_rev, (c2_st, c2_body) = c2_f10_job("PA-C2P", "BK-C2R", "STL-C2R")
check("9.5/7.3 landing: F10 naming a revoked payee does not land "
      "(posting-time revalidation E-REVALIDATION via E-REVOKED-ENTITY; "
      "no settlement shell, no obligation)",
      sql1("SELECT COUNT(*) FROM owner_settlements "
           "WHERE settlement_code='STL-C2R'") == "0"
      and sql1("SELECT COALESCE(target_entity_id, 'NULL') "
               "FROM import_staging_rows "
               f"WHERE job_id={c2_job_rev} AND sheet_kind='F10'") == "NULL",
      f"{c2_st} {detail_of(c2_body)} {job_status(c2_job_rev)} "
      f"{row_of(c2_job_rev, 'F10', 'STL-C2R')}")
c2_job_live, (c2_st, c2_body) = c2_f10_job("PA-C2T", "BK-C2L", "STL-C2L")
check("9.5/7.3 landing (positive control): F10 naming the live payee "
      "lands (settlement shell created) and the job posts",
      c2_st == 200 and job_status(c2_job_live) == "POSTED"
      and sql1("SELECT COUNT(*) FROM owner_settlements "
               "WHERE settlement_code='STL-C2L'") == "1",
      f"{c2_st} {detail_of(c2_body)} {job_status(c2_job_live)} "
      f"{row_of(c2_job_live, 'F10', 'STL-C2L')}")
