"""G1-04 RW-6 Stage 3 R7 sub-batch: S3-R6-01 (gap actual-source
identity final closure, COV03-M07 residuals R6-02-A/B) and
S3-R6-02 (historical-name fact source final closure, COV03-M08
residuals R6-M21-01-A/B).

R7-N01..N06 per the R6 signoff adjudication (2026-12-09,
SUMAIBOARD-G1-04-RW6-STAGE3-R6-SIGNOFF-20261209).  Every check is
written to FAIL on the R6 candidate (5ce791b) for the residual it
targets and to PASS once the residual is closed; positive controls
(genuine initial-fact supplement, true-name correction) pass on
both.
"""
import hashlib
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

finance = h.demo(3)
exec1 = h.guest()
manager = h.demo(2)
G = h.G104
tag = uuid.uuid4().hex[:6]


def ensure_fys():
    _, fys = finance.call("GET", f"{G}/fiscal-years")
    have = {int(f["fiscal_year"]) for f in fys}
    for num, start, end in ((2024, "2024-04-01", "2025-03-31"),
                            (2025, "2025-04-01", "2026-03-31"),
                            (2026, "2026-04-01", "2027-03-31"),
                            (2027, "2027-04-01", "2028-03-31")):
        if num not in have:
            s, b = manager.call("POST", f"{G}/fiscal-years", {
                "fiscal_year": num, "start_date": start, "end_date": end})
            assert s == 201, (s, b)


ensure_fys()


def make_terms(contract, snapshot, effective_from="2026-04-01",
               effective_to=None, version=1):
    snap = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snap)}',"
          f"'{effective_from}',{to_sql},2)")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


def post_book(payload, client=finance):
    return client.call("POST", f"{G}/book-entries", payload)


def post_protected(payload):
    exec1.call("POST", f"{G}/book-entries/confirm", payload)
    return post_book(payload)


def prepare(branch, fy):
    return finance.call("POST", f"{G}/book-closures/prepare",
                        {"branch_id": branch, "fiscal_year": fy})


def close(closure_id):
    return exec1.call("POST", f"{G}/book-closures/{closure_id}/close", {})


def gap(branch, fy, ref):
    return finance.call("POST", f"{G}/gap-dispositions", {
        "branch_id": branch, "fiscal_year": fy, "fact_ref": ref,
        "gap_reason": "R7検証用", "supplement_plan": "補記予定"})


def gap_status(closure_id, disp_id):
    _, body = finance.call("GET", f"{G}/book-closures/{closure_id}")
    for g in body["gaps"]:
        if int(g["id"]) == int(disp_id):
            return g["disposition_status"]
    return None


def seed_row(branch, fy, contract, party, ref, items, kind="ORIGINAL",
             terms_id="NULL", fact_date="NULL", corrects="NULL"):
    items_sql = h.sql_escape(json.dumps(items, ensure_ascii=False))
    h.sql(
        "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
        "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, "
        "entry_kind, management_contract_id, owner_party_id, statutory_items, "
        "source_event_ref, terms_version_id, original_fact_date, recorded_by, "
        "corrects_entry_id) "
        f"VALUES (1, {branch}, {fy}, {branch}, {fy}, '{kind}', {contract}, "
        f"{party}, '{items_sql}', '{ref}', {terms_id}, {fact_date}, 3, "
        f"{corrects})")
    return int(h.sql(
        "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
        f"AND source_event_ref='{ref}' ORDER BY id DESC LIMIT 1"))


def add_housing(branch, contract, party, valid_from, suffix,
                building="帳簿検証住宅", unit="101", valid_to=None):
    code = f"R7-B{suffix}-{tag}"
    h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
          "address, building_type, status, branch_id) VALUES "
          f"(1, '{code}', '{building}', '名古屋市5-5', 'RC', "
          f"'ACTIVE', {branch})")
    bld = int(h.sql(f"SELECT id FROM buildings WHERE building_code='{code}'"))
    h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
          "owner_party_id, advertised_rent, advertised_common_fee, "
          "management_status, occupancy_status) VALUES "
          f"(1, {bld}, '{unit}', {party}, 50000, 5000, 'MANAGED', 'VACANT')")
    u = int(h.sql(f"SELECT id FROM units WHERE building_id={bld} "
                  f"AND unit_number='{unit}'"))
    to_sql = "NULL" if valid_to is None else f"'{valid_to}'"
    h.sql("INSERT INTO management_contract_units (tenant_id, "
          "management_contract_id, unit_id, valid_from, valid_to) VALUES "
          f"(1, {contract}, {u}, '{valid_from}', {to_sql})")
    return bld, u


def rename_party(party_id, name):
    """Rename through the product party-master API so the rename is
    a real system fact with an audit trail."""
    ver = int(h.sql(f"SELECT version FROM parties WHERE id={party_id}"))
    s, b = finance.call("PUT", f"/api/rental/parties/{party_id}",
                        {"display_name": name, "version": ver})
    assert s == 200, (s, b)


def migration_record(row_id, ref, items):
    payload = {"statutory_items": items, "source_event_ref": ref}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    h.sql("INSERT INTO migration_batches (tenant_id, batch_code, "
          "migration_kind, source_description, cutoff_date, "
          "first_open_month, status, posted_by, control_totals, "
          "created_by) VALUES (1, "
          f"'MB-{ref}', 'INITIAL_ONBOARDING', 'R7検証用移行', '2024-03-31', "
          f"'2024-04-01', 'POSTED', 2, '{{}}', 2)")
    batch_id = int(h.sql(
        f"SELECT id FROM migration_batches WHERE batch_code='MB-{ref}'"))
    payload_sql = h.sql_escape(raw)
    h.sql("INSERT INTO migration_batch_items (tenant_id, batch_id, "
          "source_system, source_namespace, source_record_key, "
          "source_identity_key, object_category, source_payload_hash, "
          "source_payload, target_entity_type, target_entity_id, "
          "source_amount, result, created_by) VALUES (1, "
          f"{batch_id}, 'LEGACY', 'BOOK', '{ref}', "
          f"'LEGACY:BOOK:STATUTORY_BOOK:{ref}', 'STATUTORY_BOOK', "
          f"'{digest}', '{payload_sql}', 'statutory_book_entries', "
          f"{row_id}, 0, 'POSTED', 2)")
    return batch_id


FULL = {"委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
        "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
        "報酬の額": 50000, "特約・参考事項": "特約A"}
SNAP_FULL = {"fee_amount": 50000, "business": "維持管理",
             "special": "特約A", "conclusion_date": "2026-05-01"}

# ===========================================================================
# R7-N01 (S3-R6-01 / R6-02-A): a CHANGE event concluded on the SAME
# day as the contract start still cannot impersonate the initial
# CONTRACT fact -- event identity (kind + the event itself) is
# judged before any date equality.
# ===========================================================================
b1 = h.clone_branch("R7N01")
p1 = h.clone_party("R7N01")
c1 = h.clone_contract("R7N01", owner_party_id=p1)
h.sql(f"UPDATE management_contracts SET branch_id={b1}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c1}")
add_housing(b1, c1, p1, "2025-04-01", "1")
tv1 = make_terms(c1, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-04-01",
                      "owner_party_id": p1},
                 effective_from="2025-04-01", version=1)
ITEMS1 = dict(FULL, 締結年月日="2025-04-01")
s_p, prep1 = prepare(b1, 2025)
assert s_p == 201, (s_p, prep1)
s_d, d1 = gap(b1, 2025, f"CONTRACT:{c1}")
assert s_d == 201, (s_d, d1)
s_ev, ev1 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c1, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2025-04-01T00:00:00Z", "terms_version_id": tv1})
assert s_ev == 201, (s_ev, ev1)
supp1_event = {
    "recorded_branch_id": b1, "recorded_fiscal_year": 2026,
    "origin_branch_id": b1, "origin_fiscal_year": 2025,
    "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
    "corrects_entry_id": None, "management_contract_id": c1,
    "owner_party_id": p1, "statutory_items": dict(ITEMS1),
    "source_event_ref": f"CONCL:{ev1['id']}",
    "correction_reason": "同日変更イベント事実の補記",
    "original_fact_date": "2025-04-01", "terms_version_id": tv1}
s, e = post_protected(supp1_event)
assert s == 201, (s, e)
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d1['id']}/mark-supplemented",
    {"supplement_entry_id": e["id"]})
h.check("R7-N01 mark-supplemented refuses a supplement for a "
        "CHANGE event concluded on the contract start day itself "
        "(same date, different event identity)",
        s_m >= 400, f"{s_m} {m}")
h.check("R7-N01 the CONTRACT gap remains PENDING_SUPPLEMENT after "
        "the refused mark",
        gap_status(prep1["id"], d1["id"]) == "PENDING_SUPPLEMENT",
        f"{gap_status(prep1['id'], d1['id'])}")
supp1_init = dict(supp1_event, source_event_ref=f"CONTRACT:{c1}",
                  correction_reason="初期契約事実そのものの補記")
s, e = post_protected(supp1_init)
assert s == 201, (s, e)
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d1['id']}/mark-supplemented",
    {"supplement_entry_id": e["id"]})
h.check("R7-N01 control: a supplement denoting the initial "
        "contract fact itself still discharges the CONTRACT gap",
        s_m == 200 and m.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {m}")
print(f"stage3r7_book N01: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R7-N02 (S3-R6-01 / R6-02-B part 1): the ENTRY non-lineage fallback
# is refused when both fact dates are KNOWN and EQUAL but neither
# row verifies against a common actual source.
# ===========================================================================
b2 = h.clone_branch("R7N02")
p2 = h.clone_party("R7N02")
c2 = h.clone_contract("R7N02", owner_party_id=p2)
h.sql(f"UPDATE management_contracts SET branch_id={b2}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c2}")
add_housing(b2, c2, p2, "2025-04-01", "2")
tv2 = make_terms(c2, dict(SNAP_FULL, owner_party_id=p2,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS2 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep2 = prepare(b2, 2025)
assert s_p == 201, (s_p, prep2)
row2t = seed_row(b2, 2025, c2, p2, f"R7-MANUAL-{tag}",
                 dict(ITEMS2, 報酬の額=99999), terms_id=str(tv2),
                 fact_date="'2025-06-01'")
s_d, d2 = gap(b2, 2025, f"ENTRY:{row2t}")
assert s_d == 201, (s_d, d2)
supp2_id = seed_row(b2, 2025, c2, p2, f"R7-MANUAL-{tag}",
                    dict(ITEMS2), kind="SUPPLEMENT",
                    terms_id=str(tv2), fact_date="'2025-06-01'")
h.sql(f"UPDATE statutory_book_entries SET recorded_fiscal_year=2026 "
      f"WHERE id={supp2_id}")
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d2['id']}/mark-supplemented",
    {"supplement_entry_id": supp2_id})
h.check("R7-N02 mark-supplemented refuses the ENTRY non-lineage "
        "fallback when both fact dates are known and equal but no "
        "verifiable common source exists",
        s_m >= 400, f"{s_m} {m}")
h.check("R7-N02 the ENTRY gap remains PENDING_SUPPLEMENT after "
        "the refused mark",
        gap_status(prep2["id"], d2["id"]) == "PENDING_SUPPLEMENT",
        f"{gap_status(prep2['id'], d2['id'])}")
print(f"stage3r7_book N02: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R7-N03 (S3-R6-01 / R6-02-B part 2): only the SUPPLEMENT row has a
# real source (a migration record targeting it); the TARGET row
# cannot prove the same source, so the gap is not discharged.
# ===========================================================================
b3 = h.clone_branch("R7N03")
p3 = h.clone_party("R7N03")
c3 = h.clone_contract("R7N03", owner_party_id=p3)
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c3}")
add_housing(b3, c3, p3, "2025-04-01", "3")
tv3 = make_terms(c3, dict(SNAP_FULL, owner_party_id=p3,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS3 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep3 = prepare(b3, 2025)
assert s_p == 201, (s_p, prep3)
ref3 = f"HISTORICAL:R7-N03-{tag}"
row3t = seed_row(b3, 2025, c3, p3, ref3,
                 dict(ITEMS3, 報酬の額=99999), terms_id=str(tv3),
                 fact_date="NULL")
s_d, d3 = gap(b3, 2025, f"ENTRY:{row3t}")
assert s_d == 201, (s_d, d3)
supp3_id = seed_row(b3, 2025, c3, p3, ref3,
                    dict(ITEMS3), kind="SUPPLEMENT",
                    terms_id=str(tv3), fact_date="NULL")
h.sql(f"UPDATE statutory_book_entries SET recorded_fiscal_year=2026 "
      f"WHERE id={supp3_id}")
migration_record(supp3_id, ref3, dict(ITEMS3))
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3['id']}/mark-supplemented",
    {"supplement_entry_id": supp3_id})
h.check("R7-N03 mark-supplemented refuses the ENTRY fallback when "
        "only the supplement verifies against a real source and "
        "the target cannot prove the SAME source",
        s_m >= 400, f"{s_m} {m}")
h.check("R7-N03 the ENTRY gap remains PENDING_SUPPLEMENT after "
        "the refused mark",
        gap_status(prep3["id"], d3["id"]) == "PENDING_SUPPLEMENT",
        f"{gap_status(prep3['id'], d3['id'])}")
print(f"stage3r7_book N03: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R7-N04 (S3-R6-02 / R6-M21-01-A): conclusion and entrustor rename
# on the SAME day.  The fact has a credible precise moment
# (2026-11-30T00:00:00Z); the rename is recorded later that day
# (the test clock stands at 2026-11-30 12:00).  The post-rename
# current name must not prove the earlier historical name --
# neither at gap revalidation nor at correction registration.
# ===========================================================================
b4 = h.clone_branch("R7N04")
p4 = h.clone_party("R7N04")
h.sql(f"UPDATE parties SET display_name='R7N04旧名称' WHERE id={p4}")
c4 = h.clone_contract("R7N04", owner_party_id=p4)
h.sql(f"UPDATE management_contracts SET branch_id={b4}, "
      f"start_date='2026-11-30', end_date=NULL WHERE id={c4}")
add_housing(b4, c4, p4, "2026-11-30", "4")
tv4 = make_terms(c4, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2026-11-30",
                      "owner_party_id": p4},
                 effective_from="2026-11-30", version=1)
s_ev, ev4 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-11-30T00:00:00Z", "terms_version_id": tv4})
assert s_ev == 201, (s_ev, ev4)
ITEMS4_NEW = {"委託者名": "R7N04新名称", "締結年月日": "2026-11-30",
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理", "報酬の額": 50000,
              "特約・参考事項": "特約A"}
row4 = seed_row(b4, 2026, c4, p4, f"CONCL:{ev4['id']}",
                dict(ITEMS4_NEW), terms_id=str(tv4),
                fact_date="'2026-11-30'")
rename_party(p4, "R7N04新名称")
corr4 = {
    "recorded_branch_id": b4, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row4,
    "management_contract_id": c4, "owner_party_id": p4,
    "statutory_items": dict(ITEMS4_NEW),
    "source_event_ref": f"R7-N04C-{tag}",
    "correction_reason": "同日改名後の現在名称での訂正試行",
    "correction_event_ref": f"R7-N04EV-{tag}", "terms_version_id": tv4}
s, e = post_protected(corr4)
h.check("R7-N04 a CORRECTION keeping the post-rename current name "
        "for a fact concluded earlier the same day is rejected at "
        "registration (same-day update voids the current name for "
        "that fact, by instant comparison)",
        s >= 400, f"{s} {e}")
s_p, prep4 = prepare(b4, 2026)
assert s_p == 201, (s_p, prep4)
s_d, d4 = gap(b4, 2026, f"ENTRY:{row4}")
h.check("R7-N04 gap revalidation agrees: the same-day-renamed "
        "row's name is unproven, so an ENTRY gap may be opened "
        "for it",
        s_d == 201, f"{s_d} {d4}")
print(f"stage3r7_book N04: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# R7-N04b: DATE-precision fact on the same day as the rename --
# same-day order cannot be determined, so the same-day update is
# conservatively counted as voiding.
b4b = h.clone_branch("R7N04B")
p4b = h.clone_party("R7N04B")
h.sql(f"UPDATE parties SET display_name='R7N04B旧名称' WHERE id={p4b}")
c4b = h.clone_contract("R7N04B", owner_party_id=p4b)
h.sql(f"UPDATE management_contracts SET branch_id={b4b}, "
      f"start_date='2026-11-30', end_date=NULL WHERE id={c4b}")
add_housing(b4b, c4b, p4b, "2026-11-30", "4b")
tv4b = make_terms(c4b, {"fee_amount": 50000, "business": "維持管理",
                        "special": "特約A",
                        "conclusion_date": "2026-11-30",
                        "owner_party_id": p4b},
                  effective_from="2026-11-30", version=1)
s_ev, ev4b = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4b, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-11-30", "fact_precision": "DATE",
    "terms_version_id": tv4b})
assert s_ev == 201, (s_ev, ev4b)
ITEMS4B_NEW = dict(ITEMS4_NEW, 委託者名="R7N04B新名称")
row4b = seed_row(b4b, 2026, c4b, p4b, f"CONCL:{ev4b['id']}",
                 dict(ITEMS4B_NEW), terms_id=str(tv4b),
                 fact_date="'2026-11-30'")
rename_party(p4b, "R7N04B新名称")
s_p, prep4b = prepare(b4b, 2026)
assert s_p == 201, (s_p, prep4b)
s_d, d4b = gap(b4b, 2026, f"ENTRY:{row4b}")
h.check("R7-N04b gap revalidation: for a DATE-precision fact, a "
        "same-day party update conservatively voids the current "
        "name, so an ENTRY gap may be opened",
        s_d == 201, f"{s_d} {d4b}")
print(f"stage3r7_book N04b: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R7-N05 (S3-R6-02 / R6-M21-01-B part 1): the lineage root states a
# WRONG name with no independent source behind it (plain ref, no
# document, no confirmation, no event record).  A genuine
# correction lineage must not promote that self-statement into an
# authoritative historical-name source.
# ===========================================================================
b5 = h.clone_branch("R7N05")
p5 = h.clone_party("R7N05")
h.sql(f"UPDATE parties SET display_name='R7N05正名称' WHERE id={p5}")
c5 = h.clone_contract("R7N05", owner_party_id=p5)
h.sql(f"UPDATE management_contracts SET branch_id={b5}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c5}")
add_housing(b5, c5, p5, "2025-04-01", "5")
tv5 = make_terms(c5, dict(SNAP_FULL, owner_party_id=p5,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS5_WRONG = {"委託者名": "R7N05誤名称", "締結年月日": "2025-05-01",
                "対象住宅": "帳簿検証住宅 101号室",
                "受託業務内容": "維持管理", "報酬の額": 50000,
                "特約・参考事項": "特約A"}
row5 = seed_row(b5, 2025, c5, p5, f"R7-N05-ROOT-{tag}",
                dict(ITEMS5_WRONG), terms_id=str(tv5),
                fact_date="'2025-05-01'")
corr5_wrong = {
    "recorded_branch_id": b5, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row5,
    "management_contract_id": c5, "owner_party_id": p5,
    "statutory_items": dict(ITEMS5_WRONG),
    "source_event_ref": f"R7-N05C1-{tag}",
    "correction_reason": "誤名称を維持する訂正試行",
    "correction_event_ref": f"R7-N05EV1-{tag}", "terms_version_id": tv5}
s, e = post_protected(corr5_wrong)
h.check("R7-N05 a CORRECTION keeping the root row's unverified "
        "self-stated wrong name is rejected (lineage membership "
        "proves relationship, not content)",
        s >= 400, f"{s} {e}")
corr5_right = dict(
    corr5_wrong,
    statutory_items=dict(ITEMS5_WRONG, 委託者名="R7N05正名称"),
    source_event_ref=f"R7-N05C2-{tag}",
    correction_event_ref=f"R7-N05EV2-{tag}",
    correction_reason="実在の委託者名への訂正")
s, e = post_protected(corr5_right)
h.check("R7-N05 control: a CORRECTION stating the entrustor's "
        "actual point-in-time party name is accepted",
        s == 201, f"{s} {e}")
print(f"stage3r7_book N05: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R7-N06 (S3-R6-02 / R6-M21-01-B part 2): a historical name with a
# credible basis -- the bound terms document explicitly states
# the pre-rename name (R8 alignment; the event record alone is
# not a name basis since the R7 adjudication) --
# is judged CONSISTENTLY at registration, closure and gap
# revalidation (the R6 candidate accepted it at registration only).
# ===========================================================================
b6 = h.clone_branch("R7N06")
p6 = h.clone_party("R7N06")
h.sql(f"UPDATE parties SET display_name='R7N06旧名称' WHERE id={p6}")
c6 = h.clone_contract("R7N06", owner_party_id=p6)
h.sql(f"UPDATE management_contracts SET branch_id={b6}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c6}")
add_housing(b6, c6, p6, "2025-04-01", "6")
# R8 fixture alignment (S3-R7-02): the R7 candidate proved this
# name through the event-record leg, which the R7 signoff
# adjudication REJECTED as name proof.  The proposition is
# unchanged (a PROVEN historical name passes all three faces);
# the proof basis is now a real one from the frozen source list:
# the bound terms document explicitly states owner_name.
tv6 = make_terms(c6, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-05-01",
                      "owner_party_id": p6,
                      "owner_name": "R7N06旧名称"},
                 effective_from="2025-04-01", version=1)
s_ev, ev6 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c6, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv6})
assert s_ev == 201, (s_ev, ev6)
ITEMS6_OLD = {"委託者名": "R7N06旧名称", "締結年月日": "2025-05-01",
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理", "報酬の額": 50000,
              "特約・参考事項": "特約A"}
row6 = seed_row(b6, 2025, c6, p6, f"CONCL:{ev6['id']}",
                dict(ITEMS6_OLD), terms_id=str(tv6),
                fact_date="'2025-05-01'")
rename_party(p6, "R7N06新名称")
s_d, d6 = gap(b6, 2025, f"ENTRY:{row6}")
h.check("R7-N06 gap revalidation agrees with registration: the "
        "root row's historical name is proven by the shared rule, "
        "so no ENTRY gap may be opened for the complete row",
        s_d >= 400, f"{s_d} {d6}")
corr6 = {
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row6,
    "management_contract_id": c6, "owner_party_id": p6,
    "statutory_items": dict(ITEMS6_OLD),
    "source_event_ref": f"R7-N06C-{tag}",
    "correction_reason": "歴史名称を維持する訂正",
    "correction_event_ref": f"R7-N06EV-{tag}", "terms_version_id": tv6}
s, e = post_protected(corr6)
h.check("R7-N06 registration accepts a CORRECTION keeping the "
        "proven historical name (shared-rule basis)",
        s == 201, f"{s} {e}")
s_p, prep6 = prepare(b6, 2025)
assert s_p == 201, (s_p, prep6)
s_c, closed6 = close(prep6["id"])
h.check("R7-N06 closure revalidation agrees: the year closes "
        "with the proven historical name on the root row",
        s_c == 200 and closed6["status"] == "CLOSED",
        f"{s_c} {closed6}")
print(f"stage3r7_book N06: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

h.finish()
