# =====================================================================
# B5 fragment A (module A: spec section 8 validation engine).
# Correspondence with the prefreeze section 3 closure conditions:
#   C-B5-9  (T-9 disposition release path)  -> section A1 (FIRST)
#   C-B5-12 (red/green + review ordering)   -> suite method (all)
#   F-B2-2 / C-B5-2 catalogue completion    -> section A2
#   section 8.3 report surface              -> section A3
#   section 8.4 propagation re-evaluation   -> sections A1.6 / A1.7
#   section 8.5 subset vs completeness      -> section A4
# All top-level names carry the a_ prefix (fragment convention).
# =====================================================================

# =====================================================================
# A1. T-9 disposition release path (spec 8.1) -- FIRST substantive
# section of the B5 suite.
#
# Registration wording quoted verbatim from the B2 second-review
# verdict section 5 (the T-9 carry-over, a B5 closure condition):
#
#   B5 は裁定（disposition）endpoint の落位時に、「disposition
#   完了後に HELD 行（W-STATUS-REF を含む要承認警告行）が落位できる
#   こと」の恒常 check を追加し、B5 审查でその証拠を冒头提示すること。
#
# Checks: a HELD row (W-STATUS-REF) is released by a disposition,
# revalidated in the same transaction, and posted only through a
# fresh approval package + re-approval + the ordinary
# execute_posting path; without a completed disposition the row
# cannot post; a disposition that does not target the held code
# does not release the row; REJECT is terminal.
# =====================================================================
import re as a_re

register_template()


def a_row_id(job_id, key):
    return _int(sql1(
        "SELECT id FROM import_staging_rows "
        f"WHERE job_id={job_id} AND source_record_key='{esc(key)}'"))


def a_mk_job_as(client, track="MASTER", plan_id=None):
    code = f"B5-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_code": code, "plan_id": plan_id or MASTER_PLAN,
        "track": track, "source_system": SYSTEM,
        "source_namespace": NS,
        "source_description": "b5 module A fixture",
        "template_code": TEMPLATE_CODE, "template_version": 1,
        "file_set": {"files": []},
    }
    if track == "OPENING":
        payload["cutoff_date"] = CUTOFF
        payload["first_open_month"] = FIRST_OPEN
    status, body = client.call("POST", f"{G106}/jobs", payload)
    job_id = body.get("id", -1) if isinstance(body, dict) else -1
    JOB_CODES[job_id] = code
    return job_id


def a_run_job_as(client, sheets):
    job_id = a_mk_job_as(client)
    status, body = upload(client, job_id, "import.xlsx",
                          make_xlsx(sheets))
    return job_id, status, body


def a_disp(job_id, row_id, payload, client=None):
    return (client or manager).call(
        "POST", f"{G106}/jobs/{job_id}/rows/{row_id}/disposition",
        payload)


def a_disp_approve(job_id, row_id, client=None):
    return (client or exec_c).call(
        "POST",
        f"{G106}/jobs/{job_id}/rows/{row_id}/disposition/approve", {})


def a_m2_state(key, bkey, number, pkey):
    base = row(M2_H, **{"部屋キー": key, "物件キー": bkey,
                        "部屋番号": number, "所有者キー": pkey,
                        "募集賃料": 80000})
    return base + ["管理中", "入居中"]


A_M2_STATE_H = M2_H + ["管理状態", "占有状態"]

# -- A1.0 base fixture: one posted building / parties / unit --------
a_base_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A0", "物件コード": "B-A0",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H] + [
        row(M3_H, **{"当事者キー": k, "当事者コード": k, "区分": "個人",
                     "氏名／法人名": f"Party {k}"})
        for k in ("PA-OWN", "PA-PRI", "PA-PAY", "PA-TEN")],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-A101", "物件キー": "B-A0", "部屋番号": "101",
        "所有者キー": "PA-OWN", "募集賃料": 80000})],
})
walk_to_approved(a_base_job)
a_st, a_body = execute(a_base_job)
check("T-9 setup: base master job posts",
      a_st == 200 and job_status(a_base_job) == "POSTED",
      f"{a_st} {detail_of(a_body)}")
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

# -- A1.1 W-STATUS-REF row is HELD; disposition releases it ---------
a_sr_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A1", "物件コード": "B-A1",
        "物件名": "A1 Building", "住所": "Nagoya 2-2",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A1", "当事者コード": "PA-A1", "区分": "個人",
        "氏名／法人名": "A1 Taro"})],
    "M2": [A_M2_STATE_H, a_m2_state("U-A1", "B-A1", "301", "PA-A1")],
})
a_sr_row = a_row_id(a_sr_job, "U-A1")
check("T-9: W-STATUS-REF row is HELD and non-candidate before "
      "disposition",
      row_of(a_sr_job, "M2", "U-A1") == "HELD:0"
      and "W-STATUS-REF" in errors_of(a_sr_job, "U-A1"),
      row_of(a_sr_job, "M2", "U-A1"))
check("T-9: sibling rows of the HELD job stay candidates",
      row_of(a_sr_job, "M1", "B-A1").endswith(":1")
      and row_of(a_sr_job, "M3", "PA-A1").endswith(":1"),
      f"{row_of(a_sr_job, 'M1', 'B-A1')} "
      f"{row_of(a_sr_job, 'M3', 'PA-A1')}")
a_st, a_body = a_disp(a_sr_job, a_sr_row, {
    "disposition": "ACCEPT", "target_error_codes": ["W-DUP-HEURISTIC"]})
check("T-9: disposition not targeting the held code is refused "
      "(E-DISPOSITION-INPUT) and the row stays HELD",
      a_st == 422 and "E-DISPOSITION-INPUT" in detail_of(a_body)
      and row_of(a_sr_job, "M2", "U-A1") == "HELD:0",
      f"{a_st} {detail_of(a_body)}")
walk_to_approved(a_sr_job)
a_st, a_body = a_disp(a_sr_job, a_sr_row, {
    "disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9: ACCEPT disposition is recorded (by/at/codes) and the "
      "row is a candidate again after same-transaction revalidation",
      a_st == 200
      and row_of(a_sr_job, "M2", "U-A1").endswith(":1")
      and sql1("SELECT CONCAT(disposition, ':', disposition_by) "
               f"FROM import_staging_rows WHERE id={a_sr_row}")
      == "ACCEPT:2"
      and "W-STATUS-REF" in sql1(
          "SELECT disposition_target_codes FROM import_staging_rows "
          f"WHERE id={a_sr_row}"),
      f"{a_st} {detail_of(a_body)} "
      f"{row_of(a_sr_job, 'M2', 'U-A1')}")
check("T-9: the disposition expires the approval earned before it "
      "(no shortcut from disposition to posting)",
      job_status(a_sr_job) == "APPROVAL_EXPIRED",
      job_status(a_sr_job))
a_st, a_body = execute(a_sr_job)
check("T-9: execute_posting on the expired job is refused",
      a_st == 409 and job_status(a_sr_job) == "APPROVAL_EXPIRED",
      f"{a_st} {detail_of(a_body)}")
for a_state in ("DRY_RUN_DONE", "APPROVAL_PENDING", "APPROVED"):
    transition(a_sr_job, a_state)
a_st, a_body = execute(a_sr_job)
check("T-9: after a fresh approval package + re-approval the "
      "released row posts through the ordinary execute_posting path "
      "(unit + registry root created)",
      a_st == 200 and job_status(a_sr_job) == "POSTED"
      and sql1("SELECT COUNT(*) FROM units u JOIN buildings b "
               "ON b.id=u.building_id WHERE b.building_code='B-A1' "
               "AND u.unit_number='301'") == "1"
      and sql1("SELECT COUNT(*) FROM master_source_registry "
               f"WHERE job_id={a_sr_job} AND source_identity_key="
               f"'{SYSTEM}:{NS}:UNIT:U-A1'") == "1",
      f"{a_st} {detail_of(a_body)}")

# -- A1.2 INV-K: the registrant cannot dispose their own job --------
a_own_job, _s, _b = run_job({
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A2X", "物件コード": "B-A2X",
        "物件名": "A2X Building", "住所": "Nagoya 3-3",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A2X", "当事者コード": "PA-A2X",
        "区分": "個人", "氏名／法人名": "A2X Taro"})],
    "M2": [A_M2_STATE_H,
           a_m2_state("U-A2X", "B-A2X", "301", "PA-A2X")],
})
a_st, a_body = a_disp(a_own_job, a_row_id(a_own_job, "U-A2X"), {
    "disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9/INV-K: disposition by the job registrant is refused "
      "(E-DISPOSITION-AUTHORITY)",
      a_st == 409 and "E-DISPOSITION-AUTHORITY" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")

# -- A1.3 REJECT is terminal -----------------------------------------
a_rj_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A3", "物件コード": "B-A3",
        "物件名": "A3 Building", "住所": "Nagoya 4-4",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A3", "当事者コード": "PA-A3", "区分": "個人",
        "氏名／法人名": "A3 Taro"})],
    "M2": [A_M2_STATE_H, a_m2_state("U-A3", "B-A3", "301", "PA-A3")],
})
a_rj_row = a_row_id(a_rj_job, "U-A3")
a_st, a_body = a_disp(a_rj_job, a_rj_row, {
    "disposition": "REJECT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9: REJECT without a note is refused (E-DISPOSITION-INPUT)",
      a_st == 422 and "E-DISPOSITION-INPUT" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")
a_st, a_body = a_disp(a_rj_job, a_rj_row, {
    "disposition": "REJECT", "target_error_codes": ["W-STATUS-REF"],
    "note": "source state column is wrong; re-import"})
check("T-9: REJECT fixes the row as REJECTED / non-candidate and "
      "revalidation does not release it",
      a_st == 200 and row_of(a_rj_job, "M2", "U-A3") == "REJECTED:0",
      f"{a_st} {row_of(a_rj_job, 'M2', 'U-A3')}")
a_st, a_body = a_disp(a_rj_job, a_rj_row, {
    "disposition": "ACCEPT", "target_error_codes": ["W-STATUS-REF"]})
check("T-9: a REJECTED row accepts no further disposition",
      a_st == 409 and "E-DISPOSITION-STATE" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")

# -- A1.4 W-DUP-HEURISTIC release ------------------------------------
a_h_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A4", "物件コード": "B-A4",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
})
a_h_row = a_row_id(a_h_job, "B-A4")
check("T-9: heuristic duplicate row is HELD with W-DUP-HEURISTIC",
      row_of(a_h_job, "M1", "B-A4") == "HELD:0"
      and "W-DUP-HEURISTIC" in errors_of(a_h_job, "B-A4"),
      row_of(a_h_job, "M1", "B-A4"))
a_st, a_body = a_disp(a_h_job, a_h_row, {
    "disposition": "ACCEPT",
    "target_error_codes": ["W-DUP-HEURISTIC"]})
check("T-9: ACCEPT releases the W-DUP-HEURISTIC row",
      a_st == 200 and row_of(a_h_job, "M1", "B-A4").endswith(":1"),
      f"{a_st} {row_of(a_h_job, 'M1', 'B-A4')}")
walk_to_approved(a_h_job)
a_st, a_body = execute(a_h_job)
check("T-9: the released heuristic row posts (second building "
      "with the same name/address now exists)",
      a_st == 200 and sql1(
          "SELECT COUNT(*) FROM buildings WHERE tenant_id=1 "
          "AND building_code='B-A4'") == "1",
      f"{a_st} {detail_of(a_body)}")

# -- A1.5 MAP_TO_EXISTING (MASTER E-DUP-BIZKEY only) -----------------
a_base_bld_id = _int(sql1(
    "SELECT id FROM buildings WHERE tenant_id=1 "
    "AND building_code='B-A0'"))
a_map_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A5", "物件コード": "B-A0",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
})
a_map_row = a_row_id(a_map_job, "B-A5")
check("T-9/MAP: business-key duplicate row is REJECTED with "
      "E-DUP-BIZKEY",
      row_of(a_map_job, "M1", "B-A5") == "REJECTED:0"
      and "E-DUP-BIZKEY" in errors_of(a_map_job, "B-A5"),
      row_of(a_map_job, "M1", "B-A5"))
a_st, a_body = a_disp(a_map_job, a_map_row, {
    "disposition": "MAP_TO_EXISTING",
    "target_error_codes": ["E-DUP-BIZKEY"],
    "existing_entity_ref": {"entity_type": "BUILDING",
                            "entity_id": a_base_bld_id}})
check("T-9/MAP: MAP disposition is recorded but the row stays "
      "non-candidate until executive approval",
      a_st == 200 and row_of(a_map_job, "M1", "B-A5") == "REJECTED:0",
      f"{a_st} {row_of(a_map_job, 'M1', 'B-A5')}")
a_st, a_body = a_disp_approve(a_map_job, a_map_row, client=manager)
check("T-9/MAP: approval by a non-executive is refused",
      a_st == 403, f"{a_st} {detail_of(a_body)}")
a_st, a_body = a_disp_approve(a_map_job, a_map_row)
check("T-9/MAP: executive approval (approver != disposer) "
      "releases the row to candidate",
      a_st == 200 and row_of(a_map_job, "M1", "B-A5").endswith(":1"),
      f"{a_st} {detail_of(a_body)} "
      f"{row_of(a_map_job, 'M1', 'B-A5')}")
walk_to_approved(a_map_job)
a_st, a_body = execute(a_map_job)
check("T-9/MAP: the mapped row posts a registry root onto the "
      "existing entity and creates no second building",
      a_st == 200 and job_status(a_map_job) == "POSTED"
      and sql1("SELECT COUNT(*) FROM buildings WHERE tenant_id=1 "
               "AND building_code='B-A0'") == "1"
      and sql1("SELECT target_entity_id FROM master_source_registry "
               f"WHERE job_id={a_map_job}") == str(a_base_bld_id),
      f"{a_st} {detail_of(a_body)}")
a_mapng_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A6", "物件コード": "B-A0",
        "物件名": "A0 Building", "住所": "Nagoya 9-9",
        "建物種別": "マンション"})],
})
a_st, a_body = a_disp(a_mapng_job, a_row_id(a_mapng_job, "B-A6"), {
    "disposition": "MAP_TO_EXISTING",
    "target_error_codes": ["E-DUP-BIZKEY"],
    "existing_entity_ref": {"entity_type": "BUILDING",
                            "entity_id": a_base_bld_id}})
check("T-9/MAP: a payload-differing duplicate is refused at the "
      "endpoint and routed to the correction path "
      "(E-DISPOSITION-SCOPE)",
      a_st == 409 and "E-DISPOSITION-SCOPE" in detail_of(a_body),
      f"{a_st} {detail_of(a_body)}")

# -- A1.6 section 8.4 propagation: E-REF follows the root cause -----
a_ref_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A7", "物件コード": "B-A7",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A7", "当事者コード": "PA-A7", "区分": "個人",
        "氏名／法人名": "A7 Taro"})],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-A7", "物件キー": "B-A7", "部屋番号": "401",
        "所有者キー": "PA-A7", "募集賃料": 80000})],
})
check("8.4: a row referencing a HELD row is HELD with E-REF",
      row_of(a_ref_job, "M2", "U-A7") == "HELD:0"
      and "E-REF" in errors_of(a_ref_job, "U-A7"),
      f"{row_of(a_ref_job, 'M2', 'U-A7')} "
      f"{errors_of(a_ref_job, 'U-A7')}")
a_st, a_body = a_disp(a_ref_job, a_row_id(a_ref_job, "B-A7"), {
    "disposition": "ACCEPT",
    "target_error_codes": ["W-DUP-HEURISTIC"]})
check("8.4: clearing the root cause revalidates the referencing "
      "row back to candidate in the same run",
      a_st == 200
      and row_of(a_ref_job, "M1", "B-A7").endswith(":1")
      and row_of(a_ref_job, "M2", "U-A7").endswith(":1")
      and "E-REF" not in errors_of(a_ref_job, "U-A7"),
      f"{a_st} {row_of(a_ref_job, 'M2', 'U-A7')} "
      f"{errors_of(a_ref_job, 'U-A7')}")

# -- A1.7 aggregate re-evaluation on disposition ---------------------
a_agg_job, _s, _b = a_run_job_as(exec_c, {
    "M5": [M5_H, m5_row("MC-A8", "MC-A8", **{"状態": ""})],
    "M5U": [M5U_H, m5u_row("CU-A8", "MC-A8", "U-A101")],
})
check("8.4/aggregate: a HELD parent holds its coverage child "
      "(W-AGGREGATE-PARENT)",
      row_of(a_agg_job, "M5", "MC-A8") == "HELD:0"
      and row_of(a_agg_job, "M5U", "CU-A8") == "HELD:0"
      and "W-AGGREGATE-PARENT" in errors_of(a_agg_job, "CU-A8"),
      f"{row_of(a_agg_job, 'M5', 'MC-A8')} "
      f"{row_of(a_agg_job, 'M5U', 'CU-A8')}")
a_st, a_body = a_disp(a_agg_job, a_row_id(a_agg_job, "MC-A8"), {
    "disposition": "ACCEPT",
    "target_error_codes": ["W-MIGRATION-STATE-UNKNOWN"]})
check("8.4/aggregate: disposition on the parent re-evaluates the "
      "whole group (parent and child candidates again)",
      a_st == 200
      and row_of(a_agg_job, "M5", "MC-A8").endswith(":1")
      and row_of(a_agg_job, "M5U", "CU-A8").endswith(":1"),
      f"{a_st} {row_of(a_agg_job, 'M5', 'MC-A8')} "
      f"{row_of(a_agg_job, 'M5U', 'CU-A8')}")

# =====================================================================
# A2. Section 8.2 closed catalogue + F-B2-2 (spec 4.2 warnings)
# =====================================================================
a_src = ""
for a_candidate in ("backend/domain_g106.py",
                    "../../backend/domain_g106.py",
                    "../backend/domain_g106.py"):
    try:
        with open(a_candidate, encoding="utf-8") as a_fh:
            a_src = a_fh.read()
        break
    except OSError:
        continue
a_catalog_match = a_re.search(
    r"ERROR_CATALOG = frozenset\(\{(.*?)\}\)", a_src, a_re.S)
a_catalog = set(a_re.findall(r'"([EW]-[A-Z0-9-]+)"',
                           a_catalog_match.group(1))) \
    if a_catalog_match else set()
a_emitted = set(a_re.findall(
    r"(?<![A-Za-z-])[EW]-[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*", a_src))
check("8.2: the closed catalogue exists and every code literal in "
      "domain_g106.py is registered (zero outside the catalogue)",
      bool(a_catalog) and a_emitted <= a_catalog,
      f"catalog={len(a_catalog)} emitted={len(a_emitted)} "
      f"outside={sorted(a_emitted - a_catalog)[:8]}")
a_held_blocks = a_re.findall(
    r"(?:held_codes|HELD_CODES)\s*=\s*\{[^}]*\}", a_src)
check("8.2/F-B2-2: W-KANA-MISSING and W-REPRESENTATIVE-MISSING "
      "are registered and appear in no held set (ordinary WARNINGs)",
      "W-KANA-MISSING" in a_catalog
      and "W-REPRESENTATIVE-MISSING" in a_catalog
      and all("W-KANA-MISSING" not in blk
              and "W-REPRESENTATIVE-MISSING" not in blk
              for blk in a_held_blocks),
      f"held_blocks={len(a_held_blocks)}")


def a_party_job(key, ptype, kana, rep, with_contract):
    sheets = {"M3": [M3_H, row(M3_H, **{
        "当事者キー": key, "当事者コード": key, "区分": ptype,
        "氏名／法人名": f"Party {key}", "フリガナ": kana or "",
        "代表者名": rep or ""})]}
    if with_contract:
        sheets["M5"] = [M5_H, m5_row(
            f"MC-{key}", f"MC-{key}", **{"所有者キー": key})]
    job_id, _s, _b = run_job(sheets)
    return job_id


a_f1 = a_party_job("PA-C1", "法人", "カブシキガイシャ", None, True)
check("F-B2-2 form 1: corporation + contract party + no "
      "representative -> W-REPRESENTATIVE-MISSING as an ordinary "
      "WARNING (candidate stays 1)",
      "W-REPRESENTATIVE-MISSING" in errors_of(a_f1, "PA-C1")
      and row_of(a_f1, "M3", "PA-C1") == "WARNING:1",
      f"{row_of(a_f1, 'M3', 'PA-C1')} {errors_of(a_f1, 'PA-C1')}")
a_f2 = a_party_job("PA-C2", "法人", "カブシキガイシャ", "代表太郎",
                   True)
check("F-B2-2 form 4: corporation + contract party + "
      "representative present -> no warning",
      "W-REPRESENTATIVE-MISSING" not in errors_of(a_f2, "PA-C2"),
      errors_of(a_f2, "PA-C2"))
a_f3 = a_party_job("PA-C3", "個人", "コジン", None, True)
check("F-B2-2 form 2: individual contract party -> no "
      "representative warning",
      "W-REPRESENTATIVE-MISSING" not in errors_of(a_f3, "PA-C3"),
      errors_of(a_f3, "PA-C3"))
a_f4 = a_party_job("PA-C4", "法人", "カブシキガイシャ", None, False)
check("F-B2-2 form 3: corporation that is not a contract party "
      "-> no representative warning",
      "W-REPRESENTATIVE-MISSING" not in errors_of(a_f4, "PA-C4"),
      errors_of(a_f4, "PA-C4"))
a_f5 = a_party_job("PA-C5", "個人", None, None, False)
check("F-B2-2: missing kana -> W-KANA-MISSING as an ordinary "
      "WARNING (candidate stays 1)",
      "W-KANA-MISSING" in errors_of(a_f5, "PA-C5")
      and row_of(a_f5, "M3", "PA-C5") == "WARNING:1",
      f"{row_of(a_f5, 'M3', 'PA-C5')} {errors_of(a_f5, 'PA-C5')}")
walk_to_approved(a_f5)
a_st, a_body = execute(a_f5)
check("F-B2-2: a kana-missing party still posts (missing-field "
      "warnings never block landing)",
      a_st == 200 and party_id("PA-C5") not in ("", "-1"),
      f"{a_st} {detail_of(a_body)}")

# =====================================================================
# A3. Section 8.3 error report surface
# =====================================================================
a_st, a_body = manager.call(
    "GET", f"{G106}/jobs/{a_h_job}/error-report?"
           "error_code=W-DUP-HEURISTIC")
a_items = a_body.get("items") if isinstance(a_body, dict) else None
check("8.3: error report filters by error code and reports the "
      "full total with 500-row paging",
      a_st == 200 and a_body.get("total") == 1
      and a_body.get("page_size") == 500
      and a_items and a_items[0]["source_record_key"] == "B-A4",
      f"{a_st} {a_body}")
a_ref2_job, _s, _b = a_run_job_as(exec_c, {
    "M1": [M1_H, row(M1_H, **{
        "物件キー": "B-A9", "物件コード": "B-A9",
        "物件名": "A0 Building", "住所": "Nagoya 1-1",
        "建物種別": "マンション"})],
    "M3": [M3_H, row(M3_H, **{
        "当事者キー": "PA-A9", "当事者コード": "PA-A9", "区分": "個人",
        "氏名／法人名": "A9 Taro"})],
    "M2": [M2_H, row(M2_H, **{
        "部屋キー": "U-A9", "物件キー": "B-A9", "部屋番号": "501",
        "所有者キー": "PA-A9", "募集賃料": 80000})],
})
a_st, a_body = manager.call(
    "GET", f"{G106}/jobs/{a_ref2_job}/error-report?source_key=U-A9")
a_items = a_body.get("items") if isinstance(a_body, dict) else None
check("8.3: report items carry the root-cause link (referencing "
      "row -> root-cause row)",
      a_st == 200 and a_items
      and a_items[0]["root_cause_row_id"]
      == a_row_id(a_ref2_job, "B-A9"),
      f"{a_st} {a_body}")
a_st, a_body = manager.call(
    "POST", f"{G106}/jobs/{a_h_job}/error-report", {})
a_v1 = a_body.get("report_version") if isinstance(a_body, dict) \
    else None
a_st2, a_body2 = manager.call(
    "POST", f"{G106}/jobs/{a_h_job}/error-report", {})
check("8.3: report generation appends immutable stored_files "
      "versions (v1 then v2, hash present)",
      a_st == 200 and a_v1 == 1 and a_body.get("report_hash")
      and a_st2 == 200 and a_body2.get("report_version") == 2
      and sql1("SELECT COUNT(*) FROM file_links WHERE "
               "entity_type='IMPORT_JOB' "
               f"AND entity_id={a_h_job} AND link_role='REPORT'")
      == "2",
      f"{a_st}/{a_st2} {a_body} {a_body2}")
a_csv_req = urllib.request.Request(
    h.BASE + f"{G106}/jobs/{a_h_job}/error-report.csv", method="GET")
try:
    with manager.opener.open(a_csv_req, timeout=30) as a_csv_resp:
        a_csv_status = a_csv_resp.status
        a_csv_text = a_csv_resp.read().decode()
except Exception as a_csv_exc:  # noqa: BLE001
    a_csv_status, a_csv_text = 0, str(a_csv_exc)
check("8.3: CSV export is produced for the job report",
      a_csv_status == 200 and "W-DUP-HEURISTIC" in a_csv_text,
      f"{a_csv_status} {a_csv_text[:120]}")
a_st, a_body = manager.call(
    "POST", f"{G106}/jobs/{a_f4}/error-report/revalidate", {})
check("8.3: one-shot revalidation returns the previous-run diff "
      "(added / removed code sets)",
      a_st == 200 and isinstance(a_body.get("added"), list)
      and isinstance(a_body.get("removed"), list)
      and isinstance(a_body.get("validation"), dict),
      f"{a_st} {a_body}")

# =====================================================================
# A4. Section 8.5 subset posting vs plan completeness (separate
# judgements, separately displayed)
# =====================================================================
a_st, a_body = manager.call(
    "GET", f"{G106}/jobs/{a_base_job}/completeness")
a_subset = (a_body.get("subset") or {}) \
    if isinstance(a_body, dict) else {}
a_plan_c = (a_body.get("plan_completeness") or {}) \
    if isinstance(a_body, dict) else {}
check("8.5: subset judgement is reported on the job (posted, no "
      "split aggregate groups)",
      a_st == 200 and a_subset.get("subset_posted") is True
      and a_subset.get("split_groups") == 0
      and a_subset.get("subset_satisfied") is True,
      f"{a_st} {a_subset}")
check("8.5: plan completeness is a separate judgement from the "
      "job subset (plan still incomplete: identity key BLD-1 "
      "missing, while the job subset posted)",
      a_plan_c.get("complete") is False
      and "BLD-1" in a_plan_c.get("categories", {}).get(
          "BUILDING", {}).get("missing_keys", []),
      f"{a_plan_c}")
a_st, a_body = manager.call(
    "GET", f"{G106}/plans/{MASTER_PLAN}/completeness")
check("8.5: the plan endpoint reports completeness and per-job "
      "subsets side by side without conflating them",
      a_st == 200
      and "plan_completeness" in a_body
      and "job_subsets" in a_body,
      f"{a_st} {list(a_body) if isinstance(a_body, dict) else a_body}")
