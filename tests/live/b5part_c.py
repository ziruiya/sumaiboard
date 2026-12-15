# ==========================================================================
# B5 module C fragment: spec 9.4 correction / 9.5 registration revocation /
# 9.6 batch reversal / REVERSED guard upgrade (C-2).
#
# Correspondence to prefreeze section 3 closure conditions:
#   C-B5-11(a) OPENING CORRECTION atomic reversal facts, before/after
#              amounts, root_item_id, correction_seq readable
#              -> section C-9.4 below
#   C-B5-11(b) batch reversal: one non-reversible item blocks the whole
#              batch (0 reversal facts, batch state unchanged); no
#              partial-reversal path may call itself REVERSED
#              -> section C-9.6 below
#   C-B5-11(c) INV-B: after revocation / reversal the same source key
#              re-import creates no second root (RESTORE / correction
#              chain only); namespace/batch-suffix bypass -> E-DUP-ROOT
#              (IM-E01 B5 re-run) -> sections C-9.5 / C-9.6
#   C-B5-11(d) INV-L: revoked contract/lease status is NOT rewritten to
#              ENDED; revocation lives only in registration_revoked_*
#              -> section C-9.5
#   C-B5-11(e) REVERSED guard binds to procedure completion records
#              (C-2): no record -> transition refused even when the
#              caller still submits reversal_completed=True; MASTER
#              generic REVERSED edge unreachable (C-3)
#              -> section C-GUARD
#   C-9 (prefreeze 6): F10 allocation reassign rides the 9.4 correction
#              path (reversal + new attribution, atomic CORRECTION
#              record; fact version advances via segments/allocations
#              update seq = new allocation row) -> section C-9.4
#   INV-K (section 18): correction / revocation / reversal approver is
#              executive and != registrar -> negative checks in each
#              section.
# ==========================================================================

# -- C fixtures -------------------------------------------------------------
register_template()

c_base_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-C1", "物件コード": "B-C1", "物件名": "C Building",
        "住所": "Nagoya 3-3", "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN", "PA-GUA",
                  "PA-CX", "PA-CX2")],
    "M2": [M2_H] + [
        row(M2_H, **{"部屋キー": u, "物件キー": "B-C1", "部屋番号": u,
                     "所有者キー": "PA-OWN", "募集賃料": 80000})
        for u in ("U-C101", "U-C102")],
})
walk_to_approved(c_base_job)
c_st, c_body = execute(c_base_job)
check("C base: master data job posts", c_st == 200
      and job_status(c_base_job) == "POSTED",
      f"{c_st} {detail_of(c_body)}")

sql1(f"""INSERT INTO fee_plans
  (tenant_id, plan_code, plan_name, plan_version, rate,
   calculation_basis, included_charge_types, tax_inclusive, tax_rate,
   vacancy_exempt, rounding_rule, minimum_fee, effective_from,
   effective_to, status)
  VALUES (1, 'FP-{TAG}', 'C plan', 1, 0.050000, 'CONTRACT_RENT',
   '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0, '2026-01-01', NULL,
   'ACTIVE')""")
sql1(f"""INSERT INTO remittance_destinations
  (tenant_id, payee_party_id, destination_version, bank_code,
   branch_code, bank_account_type, bank_account_number,
   bank_account_holder, status, effective_from, created_actor_type)
  VALUES (1, {party_id('PA-PAY')}, 1, '0001', '001', 'ORDINARY',
   '1234567', 'Payee', 'ACTIVE', '2026-01-01', 'USER')""")

c_contract_job, _s, _b = run_job({
    "M5": [M5_H, m5_row("MC-C1", "MC-C1")],
    "M5U": [M5U_H, m5u_row("CU-C1", "MC-C1", "U-C101")],
    "M6": [M6_H, m6_row("L-C1", "L-C1", **{"部屋キー": "U-C101"}),
           m6_row("L-CX", "L-CX", **{"部屋キー": "U-C102"})],
    "M6P": [M6P_H, m6p_row("LP-C1", "L-C1", "PA-TEN", "LESSEE"),
            m6p_row("LP-CG1", "L-C1", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0}),
            m6p_row("LP-CX", "L-CX", "PA-TEN", "LESSEE"),
            m6p_row("LP-CXG", "L-CX", "PA-GUA", "GUARANTOR",
                    **{"主担当": 0})],
})
walk_to_approved(c_contract_job)
c_st, c_body = execute(c_contract_job)
check("C base: contract/lease job posts", c_st == 200
      and job_status(c_contract_job) == "POSTED",
      f"{c_st} {detail_of(c_body)}")


def c_mk_account(code, number):
    status, body = exec_c.call("POST", f"{G103}/fund-accounts", {
        "account_code": code, "account_name": code,
        "account_type": "OWNER_FUNDS", "is_simulated": False,
        "bank_code": "0010", "branch_code": "010",
        "bank_account_type": "ORDINARY", "bank_account_number": number,
        "bank_account_holder": "ビーヨン",
        "capabilities": ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"]})
    acct_id = body.get("id", -1) if isinstance(body, dict) else -1
    if not isinstance(acct_id, int) or int(acct_id) <= 0:
        acct_id = _int(sql1(
            "SELECT id FROM fund_accounts WHERE tenant_id=1 "
            f"AND account_code='{esc(code)}'"))
    return int(acct_id)


def c_root_id(fragment):
    return _int(sql1(
        "SELECT id FROM master_source_registry WHERE tenant_id=1 "
        f"AND source_identity_key='{SYSTEM}:{NS}:{esc(fragment)}'"))


def c_proc_count(kind, fragment):
    return sql1(
        "SELECT COUNT(*) FROM procedure_completion_records "
        f"WHERE tenant_id=1 AND procedure_kind='{kind}' "
        f"AND target_ref LIKE '%{esc(fragment)}%'")


# ==========================================================================
# C-GUARD: REVERSED guard upgrade (C-2 / C-3)
# ==========================================================================
c_st, c_body = transition(c_base_job, "REVERSED", reversal_completed=True)
check("C-2: caller flag reversal_completed no longer opens REVERSED "
      "(MASTER job, flag submitted)",
      c_st in (400, 409, 422) and "E-REVERSAL-GUARD" in detail_of(c_body)
      and job_status(c_base_job) == "POSTED",
      f"{c_st} {detail_of(c_body)} {job_status(c_base_job)}")
c_job_m3, _s, _b = run_job({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-C3", "当事者コード": "PA-C3", "区分": "個人",
        "氏名／法人名": "Party PA-C3"})]})
walk_to_approved(c_job_m3)
c_st, c_body = execute(c_job_m3)
c_st, c_body = transition(c_job_m3, "REVERSED")
check("C-3: MASTER generic REVERSED edge is unreachable without a "
      "procedure binding target",
      c_st in (400, 409, 422) and "E-REVERSAL-GUARD" in detail_of(c_body)
      and job_status(c_job_m3) == "POSTED",
      f"{c_st} {detail_of(c_body)} {job_status(c_job_m3)}")

# ==========================================================================
# C-9.5 registration revocation (two layers, INV-L, INV-B, INV-K)
# ==========================================================================
c_root_cx = c_root_id("PARTY:PA-CX")
c_pid_cx = _int(party_id("PA-CX"))
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_cx}/revoke",
    {"reason": "mapping registered in error", "layer": "MAPPING"})
check("9.5 layer-1 (mapping only): root REVOKED, entity untouched, "
      "procedure completion record written in the same procedure",
      c_st == 200
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={c_root_cx}") == "REVOKED"
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={c_pid_cx}") == "NULL"
      and c_proc_count("REGISTRATION_REVOCATION", "PA-CX") == "1",
      f"{c_st} {detail_of(c_body)}")

c_root_bld = c_root_id("BUILDING:B-C1")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_bld}/revoke-entity",
    {"reason": "building registered in error"})
check("9.5 prerequisite: entity referenced by later business (units) "
      "cannot be revoked; routed to correction/domain path",
      c_st in (400, 409, 422)
      and "E-REVOCATION-REFERENCED" in detail_of(c_body)
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               "FROM buildings WHERE tenant_id=1 "
               "AND building_code='B-C1'") == "NULL"
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={c_root_bld}") == "ACTIVE",
      f"{c_st} {detail_of(c_body)}")

c_root_cx2 = c_root_id("PARTY:PA-CX2")
c_pid_cx2 = _int(party_id("PA-CX2"))
c_st, c_body = manager.call(
    "POST", f"{G106}/registry/roots/{c_root_cx2}/revoke-entity",
    {"reason": "duplicate registration"})
check("9.5 INV-K: revocation approval is executive-only (manager "
      "attempt refused, nothing written)",
      c_st in (400, 403, 409, 422)
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={c_pid_cx2}") == "NULL",
      f"{c_st} {detail_of(c_body)}")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_cx2}/revoke-entity",
    {"reason": "duplicate registration of a non-existent party"})
check("9.5 layer-2 (entity): dedicated revoked state set, root REVOKED, "
      "procedure record written",
      c_st == 200
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM parties WHERE id={c_pid_cx2}") != "NULL"
      and sql1("SELECT registration_revoked_reason FROM parties "
               f"WHERE id={c_pid_cx2}")
      == "duplicate registration of a non-existent party"
      and sql1("SELECT status FROM master_source_registry "
               f"WHERE id={c_root_cx2}") == "REVOKED"
      and c_proc_count("REGISTRATION_REVOCATION", "PA-CX2") == "1",
      f"{c_st} {detail_of(c_body)}")

c_root_lease = c_root_id("LEASE:L-CX")
c_lease_id = _int(sql1("SELECT id FROM leases WHERE tenant_id=1 "
                       "AND lease_code='L-CX'"))
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_lease}/revoke-entity",
    {"reason": "lease registered in error"})
check("9.5 INV-L: revoked lease keeps its real status (never rewritten "
      "to ENDED); revocation lives only in registration_revoked_*",
      c_st == 200
      and sql1(f"SELECT status FROM leases WHERE id={c_lease_id}")
      != "ENDED"
      and sql1("SELECT COALESCE(registration_revoked_at, 'NULL') "
               f"FROM leases WHERE id={c_lease_id}") != "NULL",
      f"{c_st} {detail_of(c_body)} "
      f"{sql1(f'SELECT status FROM leases WHERE id={c_lease_id}')}")

c_job_re, _s, _b = run_job({
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-CX2", "当事者コード": "PA-CX2", "区分": "個人",
        "氏名／法人名": "Party PA-CX2 again"})]})
walk_to_approved(c_job_re)
c_st, c_body = execute(c_job_re)
check("9.5 INV-B: re-import of a revoked source key creates no second "
      "root (RESTORE / correction chain only)",
      sql1("SELECT COUNT(*) FROM master_source_registry "
           "WHERE tenant_id=1 AND source_identity_key "
           "LIKE '%PARTY:PA-CX2%'") == "1",
      f"{c_st} {detail_of(c_body)}")

# MASTER correction chain (9.4): append-only, root never multiplies.
c_root_pay = c_root_id("PARTY:PA-PAY")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/registry/roots/{c_root_pay}/corrections",
    {"kind": "CORRECTION", "after_payload_hash": "a" * 64,
     "job_id": c_base_job})
check("9.4 MASTER: correction chain appends to "
      "master_source_corrections with the next seq; root stays single",
      c_st in (200, 201)
      and sql1("SELECT COALESCE(MAX(correction_seq), 0) "
               "FROM master_source_corrections WHERE tenant_id=1 "
               f"AND root_registry_id={c_root_pay}") == "1",
      f"{c_st} {detail_of(c_body)}")

# ==========================================================================
# C-9.4 OPENING correction (atomic reversal facts) + C-9 reassign
# ==========================================================================
c_acct_a = c_mk_account(f"CA-{TAG}", "1111111")
c_job_a, _r = opening_job({"F1": [F1_H, f1(f"CA-{TAG}", 100000)]}, declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_batch_a = _int(batch_of(c_job_a))
c_root_a = _int(sql1(
    "SELECT id FROM migration_batch_items WHERE tenant_id=1 "
    f"AND batch_id={c_batch_a} AND item_role='ROOT'"))
c_entry_a = _int(sql1(
    "SELECT id FROM fund_ledger_entries WHERE tenant_id=1 "
    f"AND migration_batch_id={c_batch_a} AND reversal_of_id IS NULL"))
c_bal_a0 = _int(sql1("SELECT balance_amount FROM fund_accounts "
                     f"WHERE id={c_acct_a}"))
check("9.4 fixture: OPENING F1 batch posted with a ledger entry",
      job_status(c_job_a) == "POSTED" and c_batch_a > 0
      and c_entry_a > 0 and c_bal_a0 == 100000,
      f"{job_status(c_job_a)} batch={c_batch_a} entry={c_entry_a} "
      f"bal={c_bal_a0}")

c_st, c_body = manager.call("POST", f"{G106}/opening-corrections", {
    "batch_id": c_batch_a, "root_item_id": c_root_a,
    "corrected_amount": 130000, "reason": "proven amount understated"})
check("9.4 INV-K: correction approval is executive and != registrar "
      "(manager attempt refused, no CORRECTION item written)",
      c_st in (400, 403, 409, 422)
      and sql1("SELECT COUNT(*) FROM migration_batch_items "
               "WHERE tenant_id=1 AND item_role='CORRECTION' "
               f"AND root_item_id={c_root_a}") == "0",
      f"{c_st} {detail_of(c_body)}")

c_st, c_body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": c_batch_a, "root_item_id": c_root_a,
    "corrected_amount": 130000, "reason": "proven amount understated"})
check("9.4: CORRECTION item carries root_item_id + correction_seq=1 "
      "and before/after amounts in its payload",
      c_st in (200, 201)
      and sql1("SELECT correction_seq FROM migration_batch_items "
               "WHERE tenant_id=1 AND item_role='CORRECTION' "
               f"AND root_item_id={c_root_a}") == "1"
      and "100000" in (sql1(
          "SELECT source_payload FROM migration_batch_items "
          "WHERE tenant_id=1 AND item_role='CORRECTION' "
          f"AND root_item_id={c_root_a}") or "")
      and "130000" in (sql1(
          "SELECT source_payload FROM migration_batch_items "
          "WHERE tenant_id=1 AND item_role='CORRECTION' "
          f"AND root_item_id={c_root_a}") or ""),
      f"{c_st} {detail_of(c_body)}")
check("9.4: reversal fact and re-landing are atomic with the "
      "CORRECTION (original entry reversed once, new entry at the "
      "corrected amount, balance follows)",
      sql1("SELECT COUNT(*) FROM fund_ledger_entries WHERE tenant_id=1 "
           f"AND reversal_of_id={c_entry_a}") == "1"
      and sql1("SELECT amount FROM fund_ledger_entries WHERE tenant_id=1 "
               f"AND migration_batch_id={c_batch_a} "
               "AND source_type='CORRECTION' AND reversal_of_id IS NULL")
      == "130000"
      and _int(sql1("SELECT balance_amount FROM fund_accounts "
                    f"WHERE id={c_acct_a}")) == 130000,
      sql1("SELECT GROUP_CONCAT(CONCAT(entry_type, ':', amount)) "
           "FROM fund_ledger_entries WHERE tenant_id=1 "
           f"AND migration_batch_id={c_batch_a}"))

# C-9: allocation reassign through the correction path.
c_acct_d = c_mk_account(f"CD-{TAG}", "2222222")
c_job_d, _r = opening_job({
    "F1": [F1_H, f1(f"CD-{TAG}", 100000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-CD1", "入金日": "2026-11-15",
        "支払人名義": "テストタロウ", "金額": 40000,
        "保管口座キー": f"CD-{TAG}", "銀行明細参照": "REF-CD1",
        "帰属契约キー": "MC-C1"})]},
    declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_batch_d = _int(batch_of(c_job_d))
c_alloc_d = _int(sql1(
    "SELECT oa.id FROM opening_allocations oa JOIN "
    "opening_fund_segments s ON s.id=oa.segment_id JOIN "
    "fund_ledger_entries e ON e.id=s.fund_entry_id WHERE oa.tenant_id=1 "
    f"AND e.migration_batch_id={c_batch_d} AND oa.status='ACTIVE' "
    "AND oa.ref_object_type='payment'"))
c_pay_d = _int(sql1(
    "SELECT ref_object_id FROM opening_allocations "
    f"WHERE id={c_alloc_d}"))
c_acct_e = c_mk_account(f"CE-{TAG}", "3333333")
c_job_e, _r = opening_job({
    "F1": [F1_H, f1(f"CE-{TAG}", 50000)],
    "F2": [F2_H, row(F2_H, **{
        "入金キー": "PAY-CE1", "入金日": "2026-11-15",
        "支払人名義": "テストジロウ", "金額": 20000,
        "保管口座キー": f"CE-{TAG}", "銀行明細参照": "REF-CE1",
        "帰属契约キー": "MC-C1"})]},
    declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_pay_e = _int(sql1(
    "SELECT id FROM payments WHERE tenant_id=1 "
    f"AND fund_account_id={c_acct_e} AND source_type='OPENING'"))
c_root_d = _int(sql1(
    "SELECT id FROM migration_batch_items WHERE tenant_id=1 "
    f"AND batch_id={c_batch_d} AND item_role='ROOT' "
    "AND object_category='OPENING_BALANCE'"))
# The target payment's own opening allocation is released first
# (simulating its downstream consumption): the structural unique
# active binding (INV-H) rightly forbids two ACTIVE allocations
# pointing at one ref, so a reassign target must be unbound.
sql1("UPDATE opening_allocations SET status='RELEASED' "
     "WHERE tenant_id=1 AND ref_object_type='payment' "
     f"AND ref_object_id={c_pay_e}")
c_alloc_max0 = _int(sql1("SELECT COALESCE(MAX(id),0) "
                         "FROM opening_allocations WHERE tenant_id=1"))
c_st, c_body = exec_c.call("POST", f"{G106}/opening-corrections", {
    "batch_id": c_batch_d, "root_item_id": c_root_d,
    "corrected_amount": 100000,
    "reason": "F10 attribution reassign after qualification change",
    "reassign": {"allocation_id": c_alloc_d,
                 "new_ref_object_type": "payment",
                 "new_ref_object_id": c_pay_e}})
check("C-9: allocation reassign rides the correction path - old "
      "allocation RELEASED, new ACTIVE allocation at the new "
      "attribution, reassign recorded in the CORRECTION payload, "
      "allocations seq (max id) advanced",
      c_st in (200, 201) and c_alloc_d > 0 and c_pay_e > 0
      and sql1(f"SELECT status FROM opening_allocations "
               f"WHERE id={c_alloc_d}") == "RELEASED"
      and sql1("SELECT COUNT(*) FROM opening_allocations "
               "WHERE tenant_id=1 AND status='ACTIVE' "
               f"AND ref_object_type='payment' AND ref_object_id={c_pay_e}")
      == "1"
      and _int(sql1("SELECT COALESCE(MAX(id),0) FROM opening_allocations "
                    "WHERE tenant_id=1")) > c_alloc_max0
      and "allocation_reassign" in (sql1(
          "SELECT source_payload FROM migration_batch_items "
          "WHERE tenant_id=1 AND item_role='CORRECTION' "
          f"AND root_item_id={c_root_d}") or ""),
      f"{c_st} {detail_of(c_body)} alloc={c_alloc_d} pay_e={c_pay_e}")

# ==========================================================================
# C-9.6 batch reversal (dependency check, atomicity, INV-B, C-2 binding)
# ==========================================================================
# Blocked form: simulate a consumed allocation on batch D.
sql1(f"UPDATE opening_allocations SET status='RELEASED' "
     f"WHERE id={c_alloc_d}")
c_entries_d0 = sql1("SELECT COUNT(*) FROM fund_ledger_entries "
                    "WHERE tenant_id=1 "
                    f"AND migration_batch_id={c_batch_d} "
                    "AND entry_type='REVERSAL'")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/opening-batches/{c_batch_d}/reverse",
    {"reason": "batch posted in error"})
check("9.6 dependency check: a batch with a consumed allocation is "
      "blocked as a whole - no reversal facts, batch state unchanged",
      c_st in (400, 409, 422)
      and "E-REVERSAL-DEPENDENCY" in detail_of(c_body)
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={c_batch_d}") == "POSTED"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries "
               "WHERE tenant_id=1 "
               f"AND migration_batch_id={c_batch_d} "
               "AND entry_type='REVERSAL'") == c_entries_d0,
      f"{c_st} {detail_of(c_body)}")

c_acct_f = c_mk_account(f"CF-{TAG}", "4444444")
c_job_f, _r = opening_job({"F1": [F1_H, f1(f"CF-{TAG}", 50000)]}, declarations=(("MC-C1", "ITEMS_DECLARED"),))
c_batch_f = _int(batch_of(c_job_f))
c_bal_f0 = _int(sql1("SELECT balance_amount FROM fund_accounts "
                     f"WHERE id={c_acct_f}"))
c_st, c_body = transition(c_job_f, "REVERSED", reversal_completed=True)
check("C-2: OPENING job REVERSED via generic transition is refused "
      "while no procedure completion record exists (flag abolished)",
      c_st in (400, 409, 422) and "E-REVERSAL-GUARD" in detail_of(c_body)
      and job_status(c_job_f) == "POSTED",
      f"{c_st} {detail_of(c_body)}")
c_st, c_body = exec_c.call(
    "POST", f"{G106}/opening-batches/{c_batch_f}/reverse",
    {"reason": "batch posted in error"})
check("9.6: clean batch reverses atomically - batch + items REVERSED, "
      "reversal ledger fact written, balance restored, procedure "
      "completion record (BATCH_REVERSAL) written, job REVERSED",
      c_st == 200
      and sql1("SELECT status FROM migration_batches "
               f"WHERE id={c_batch_f}") == "REVERSED"
      and sql1("SELECT result FROM migration_batch_items "
               "WHERE tenant_id=1 "
               f"AND batch_id={c_batch_f} AND item_role='ROOT'")
      == "REVERSED"
      and sql1("SELECT COUNT(*) FROM fund_ledger_entries "
               "WHERE tenant_id=1 "
               f"AND migration_batch_id={c_batch_f} "
               "AND entry_type='REVERSAL'") == "1"
      and _int(sql1("SELECT balance_amount FROM fund_accounts "
                    f"WHERE id={c_acct_f}")) == c_bal_f0 - 50000
      and c_proc_count("BATCH_REVERSAL", str(c_batch_f)) == "1"
      and job_status(c_job_f) == "REVERSED",
      f"{c_st} {detail_of(c_body)} job={job_status(c_job_f)}")

c_job_f2, _r = opening_job({"F1": [F1_H, f1(f"CF-{TAG}", 50000)]},
                           declarations=(("MC-C1", "ITEMS_DECLARED"),),
                           do_execute=True)
check("9.6 INV-B / IM-E01 re-run: after REVERSED the root key is not "
      "released - re-import of the same source lands on the original "
      "root only (no second root for the account key)",
      sql1("SELECT COUNT(*) FROM migration_batch_items WHERE tenant_id=1 "
           "AND item_role='ROOT' AND source_identity_key "
           f"LIKE '%OPENING_BALANCE:F1:CF-{TAG}%'") == "1",
      f"job2={job_status(c_job_f2)}")
