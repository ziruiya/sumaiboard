"""G1-04 RW-6 Stage 3 R3 sub-batch A: S3-R2-03 (M21 authoritative-source
completeness + carryover + UNKNOWN provenance + registration/closure
equivalence), S3-R2-01 (unknown fact-date upgrade basis + recorded
fiscal-year legality), S3-R2-02 (unknown-date events, historical
attribution independence, verified coverage identity).

Frozen principle (R3 signoff section IV): absence of an authoritative
source is NOT the absence of a contradiction -- unproven facts fail
into the gap mechanism; they never pass by shape.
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
    # R4 fixture alignment (disclosed): the formal document states
    # the managed housing -- an authoritative housing source (A-3).
    # Snapshots that deliberately state other facts keep them; the
    # legacy {owner_party_id, fee:N} snapshots of the coverage case
    # are NOT given statutory facts by this (see case 4 below).
    snapshot = dict(snapshot)
    if "fee" not in snapshot:
        snapshot.setdefault(
            "housing", [{"building": "帳簿検証住宅", "unit": "101"}])
    snap = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snap)}',"
          f"'{effective_from}',{to_sql})")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


def post_book(payload, client=finance):
    return client.call("POST", f"{G}/book-entries", payload)


def prepare(branch, fy):
    return finance.call("POST", f"{G}/book-closures/prepare",
                        {"branch_id": branch, "fiscal_year": fy})


def close(closure_id):
    return exec1.call("POST", f"{G}/book-closures/{closure_id}/close", {})


def gap(branch, fy, ref):
    return finance.call("POST", f"{G}/gap-dispositions", {
        "branch_id": branch, "fiscal_year": fy, "fact_ref": ref,
        "gap_reason": "R3検証用", "supplement_plan": "補記予定"})


FULL = {"委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
        "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
        "報酬の額": 50000, "特約・参考事項": "特約A"}
SNAP_FULL = {"fee_amount": 50000, "business": "維持管理",
             "special": "特約A", "conclusion_date": "2026-05-01"}

# ===========================================================================
# S3-R2-03 / 1: fee -- no fee source in the bound statutory document:
# 0, 50,000 and 999,999 are ALL unproven and rejected.
# ===========================================================================
b = h.clone_branch("R3A03")
p = h.clone_party("R3A03")
c = h.clone_contract("R3A03", owner_party_id=p)
h.sql(f"UPDATE parties SET display_name='帳簿検証委託者' WHERE id={p}")
snap_nofee = dict(SNAP_FULL)
del snap_nofee["fee_amount"]
tv_nofee = make_terms(c, dict(snap_nofee, owner_party_id=p))
for i, amount in enumerate((0, 50000, 999999)):
    s, e = post_book({
        "recorded_branch_id": b, "recorded_fiscal_year": 2026,
        "entry_kind": "ORIGINAL", "management_contract_id": c,
        "owner_party_id": p,
        "statutory_items": dict(FULL, 報酬の額=amount),
        "source_event_ref": f"R3A-FEE{i}-{tag}", "terms_version_id": tv_nofee,
        "original_fact_date": "2026-06-01"})
    h.check(f"S3-R2-03 fee claim {amount} with NO fee source in the bound "
            "document is rejected (absence of source != no contradiction)",
            s >= 400, f"{s} {e}")

# Lawful zero: the document explicitly states the agreed fee is zero.
c_z = h.clone_contract("R3A03Z", owner_party_id=p)
tv_z = make_terms(c_z, {"owner_party_id": p, "business": "維持管理",
                        "special": "特約A", "conclusion_date": "2026-05-01",
                        "fee_zero_confirmed": True}, version=1)
s, e = post_book({
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_z,
    "owner_party_id": p, "statutory_items": dict(FULL, 報酬の額=0),
    "source_event_ref": f"R3A-FEEZ-{tag}", "terms_version_id": tv_z,
    "original_fact_date": "2026-06-01"})
h.check("S3-R2-03 zero fee accepted only when the document explicitly "
        "states the lawful zero agreement", s == 201, f"{s} {e}")
s, e = post_book({
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_z,
    "owner_party_id": p, "statutory_items": dict(FULL, 報酬の額=100),
    "source_event_ref": f"R3A-FEEZ2-{tag}", "terms_version_id": tv_z,
    "original_fact_date": "2026-06-01"})
h.check("S3-R2-03 nonzero fee contradicting the explicit zero statement "
        "is rejected", s >= 400, f"{s} {e}")

# ===========================================================================
# S3-R2-03 / 2: special terms -- a snapshot MISSING the special field is
# not a no-special-terms source.
# ===========================================================================
c_n = h.clone_contract("R3A03N", owner_party_id=p)
snap_nospecial = dict(SNAP_FULL, owner_party_id=p)
del snap_nospecial["special"]
tv_n = make_terms(c_n, snap_nospecial)
for i, claim in enumerate(({"confirmed_none": True}, "NONE_CONFIRMED",
                           "勝手な特約")):
    s, e = post_book({
        "recorded_branch_id": b, "recorded_fiscal_year": 2026,
        "entry_kind": "ORIGINAL", "management_contract_id": c_n,
        "owner_party_id": p,
        "statutory_items": {**FULL, "特約・参考事項": claim},
        "source_event_ref": f"R3A-SP{i}-{tag}", "terms_version_id": tv_n,
        "original_fact_date": "2026-06-01"})
    h.check(f"S3-R2-03 special claim {claim!r} rejected when the bound "
            "document states no special fact at all (missing field is not "
            "an agreed-none source)", s >= 400, f"{s} {e}")

# ===========================================================================
# S3-R2-03 / 3: housing -- the full authoritative unit set, by identity.
# ===========================================================================
b_h = h.clone_branch("R3A03H")
p_h = h.clone_party("R3A03H")
c_h = h.clone_contract("R3A03H", owner_party_id=p_h)
h.sql(f"UPDATE parties SET display_name='帳簿検証委託者' WHERE id={p_h}")
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R3A-BA-{tag}', '青葉マンション', '名古屋市1-1', 'RC', "
      f"'ACTIVE', {b_h})")
bld_a = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R3A-BA-{tag}'"))
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R3A-BB-{tag}', '若葉マンション', '名古屋市2-2', 'RC', "
      f"'ACTIVE', {b_h})")
bld_b = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R3A-BB-{tag}'"))


def add_unit(building, number, valid_from="2026-04-01", valid_to="NULL"):
    h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
          "owner_party_id, advertised_rent, advertised_common_fee, "
          "management_status, occupancy_status) VALUES "
          f"(1, {building}, '{number}', {p_h}, 50000, 5000, 'MANAGED', 'VACANT')")
    uid = int(h.sql(
        f"SELECT id FROM units WHERE building_id={building} "
        f"AND unit_number='{number}' ORDER BY id DESC LIMIT 1"))
    h.sql("INSERT INTO management_contract_units (tenant_id, "
          "management_contract_id, unit_id, valid_from, valid_to) VALUES "
          f"(1, {c_h}, {uid}, '{valid_from}', {valid_to})")
    return uid


add_unit(bld_a, "101")
add_unit(bld_a, "102")
tv_h = make_terms(c_h, dict(SNAP_FULL, owner_party_id=p_h))


def housing_attempt(housing, ref):
    return post_book({
        "recorded_branch_id": b_h, "recorded_fiscal_year": 2026,
        "entry_kind": "ORIGINAL", "management_contract_id": c_h,
        "owner_party_id": p_h,
        "statutory_items": dict(FULL, 対象住宅=housing),
        "source_event_ref": ref, "terms_version_id": tv_h,
        "original_fact_date": "2026-06-01"})


s, e = housing_attempt("青葉マンション 101号室", f"R3A-H1-{tag}")
h.check("S3-R2-03 housing naming only 101 of the managed {101,102} set "
        "is rejected", s >= 400, f"{s} {e}")
s, e = housing_attempt("若葉マンション 101号室、青葉マンション 102号室",
                       f"R3A-H2-{tag}")
h.check("S3-R2-03 housing naming unit 101 of a DIFFERENT building is "
        "rejected (identity is building+unit, not a room token)",
        s >= 400, f"{s} {e}")
s, e = housing_attempt("青葉マンション 101号室、青葉マンション 102号室",
                       f"R3A-H3-{tag}")
h.check("S3-R2-03 housing naming the full managed set is accepted",
        s == 201, f"{s} {e}")
s, e = housing_attempt(
    [{"building": "青葉マンション", "unit": "101"},
     {"building": "青葉マンション", "unit": "102"}], f"R3A-H4-{tag}")
h.check("S3-R2-03 structured housing list covering the full set is "
        "accepted", s == 201, f"{s} {e}")

# ===========================================================================
# S3-R2-03 / 4: entrustor point-in-time name + conclusion-date sufficiency.
# ===========================================================================
c_t = h.clone_contract("R3A03T", owner_party_id=p)
tv_t = make_terms(c_t, dict(SNAP_FULL, owner_party_id=p,
                            owner_name="締結時委託者"))
s, e = post_book({
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_t,
    "owner_party_id": p,
    "statutory_items": dict(FULL, 委託者名="帳簿検証委託者"),
    "source_event_ref": f"R3A-T1-{tag}", "terms_version_id": tv_t,
    "original_fact_date": "2026-06-01"})
h.check("S3-R2-03 entrustor name must be the point-in-time (conclusion) "
        "name frozen in the document, not the party's current name",
        s >= 400, f"{s} {e}")
s, e = post_book({
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_t,
    "owner_party_id": p,
    "statutory_items": dict(FULL, 委託者名="締結時委託者"),
    "source_event_ref": f"R3A-T2-{tag}", "terms_version_id": tv_t,
    "original_fact_date": "2026-06-01"})
h.check("S3-R2-03 point-in-time entrustor name is accepted",
        s == 201, f"{s} {e}")

c_d = h.clone_contract("R3A03D", owner_party_id=p)
snap_nodate = dict(SNAP_FULL, owner_party_id=p)
del snap_nodate["conclusion_date"]
tv_d = make_terms(c_d, snap_nodate)
s, e = post_book({
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_d,
    "owner_party_id": p, "statutory_items": dict(FULL),
    "source_event_ref": f"R3A-D1-{tag}", "terms_version_id": tv_d,
    "original_fact_date": "2026-06-01"})
h.check("S3-R2-03 conclusion date with no date source, no bound event "
        "and no recorded confirmation is rejected (two-layer binding is "
        "necessary, not sufficient)", s >= 400, f"{s} {e}")
# R4 criterion correction (disclosed, R3-03-B): the confirmation is
# a REAL record created by an authenticated actor through the
# confirmation endpoint, binding this contract + the conclusion-date
# fact + its exact value; the snapshot cites that record.
s_cf, cf_d = manager.call("POST", f"{G}/book/source-confirmations", {
    "contract_id": c_d, "fact": "締結年月日", "value": "2026-05-01"})
assert s_cf == 201, (s_cf, cf_d)
tv_d2 = make_terms(c_d, dict(
    snap_nodate,
    source_confirmation={"kind": "MANUAL_CONFIRMATION",
                         "ref": cf_d["confirmation_ref"],
                         "confirmed_by": cf_d["confirmed_by"],
                         "fact": "締結年月日", "value": "2026-05-01"}),
    version=2)
s, e = post_book({
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_d,
    "owner_party_id": p, "statutory_items": dict(FULL),
    "source_event_ref": f"R3A-D2-{tag}", "terms_version_id": tv_d2,
    "original_fact_date": "2026-06-01"})
h.check("S3-R2-03 conclusion date accepted with a traceable source "
        "confirmation (identity + confirmer + content) in the document",
        s == 201, f"{s} {e}")

print(f"stage3r3_book part1: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# S3-R2-03 / 5+6: closure revalidation -- provenance, not prefixes;
# registration and closure judge the same row by the same predicate.
# ===========================================================================
def seed_row(branch, fy, contract, party, ref, items, kind="ORIGINAL",
             terms_id="NULL", fact_date="NULL"):
    items_sql = h.sql_escape(json.dumps(items, ensure_ascii=False))
    h.sql(
        "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
        "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, "
        "entry_kind, management_contract_id, owner_party_id, statutory_items, "
        "source_event_ref, terms_version_id, original_fact_date, recorded_by) "
        f"VALUES (1, {branch}, {fy}, {branch}, {fy}, '{kind}', {contract}, "
        f"{party}, '{items_sql}', '{ref}', {terms_id}, {fact_date}, 3)")
    return int(h.sql(
        "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
        f"AND source_event_ref='{ref}'"))


HIST_ITEMS = {"委託者名": "帳簿検証委託者",
              "締結年月日": {"value_status": "UNKNOWN"},
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理・清掃", "報酬の額": 50000,
              "特約・参考事項": "NONE_CONFIRMED"}

# (a) Forged CARRYOVER row (exact system ref, but produced by raw SQL,
#     no carryover operation / audit): NOT trusted at closure.
b_f = h.clone_branch("R3A03F")
p_f = h.clone_party("R3A03F")
c_f = h.clone_contract("R3A03F", owner_party_id=p_f)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c_f}")
seed_row(b_f, 2025, c_f, p_f, f"CARRYOVER:{c_f}:2025", HIST_ITEMS)
s_p, prep = prepare(b_f, 2025)
s_c, closed = close(prep["id"])
h.check("S3-R2-03 forged CARRYOVER row (exact ref, raw SQL, no carryover "
        "audit) does not obtain the UNKNOWN exception at closure",
        s_c >= 400 and "ENTRY:" in str(closed), f"{s_c} {closed}")

# (b) Genuine carryover: prev-year row carried by the carryover
#     operation itself; its UNKNOWN conclusion date stays lawful at
#     closure of the target year.
b_g = h.clone_branch("R3A03G")
p_g = h.clone_party("R3A03G")
c_g = h.clone_contract("R3A03G", owner_party_id=p_g)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c_g}")
prev_g_id = seed_row(b_g, 2024, c_g, p_g, f"HISTORICAL:R3A-PREV-{tag}",
                     HIST_ITEMS)
# R4 criterion correction (disclosed, R3-03-E): the previous-year
# row carries a REAL migration provenance record (POSTED batch with
# an identified poster, POSTED item targeting this row, integrity
# hash over a payload stating the row's items).  Carryover inherits
# only from a provenance-chained origin row.
_payload_g = json.dumps(
    {"statutory_items": HIST_ITEMS,
     "source_event_ref": f"HISTORICAL:R3A-PREV-{tag}"},
    sort_keys=True, ensure_ascii=False)
_hash_g = hashlib.sha256(_payload_g.encode()).hexdigest()
h.sql("INSERT INTO migration_batches (tenant_id, batch_code, "
      "migration_kind, source_description, cutoff_date, "
      "first_open_month, status, posted_by, control_totals, "
      "created_by) VALUES (1, "
      f"'MB-R4G-{tag}', 'INITIAL_ONBOARDING', 'R4検証用移行', "
      "'2024-03-31', '2024-04-01', 'POSTED', 2, '{}', 2)")
_batch_g = int(h.sql(
    f"SELECT id FROM migration_batches WHERE batch_code='MB-R4G-{tag}'"))
h.sql("INSERT INTO migration_batch_items (tenant_id, batch_id, "
      "source_system, source_namespace, source_record_key, "
      "source_identity_key, object_category, source_payload_hash, "
      "source_payload, target_entity_type, target_entity_id, "
      "source_amount, result, created_by) VALUES (1, "
      f"{_batch_g}, 'LEGACY', 'BOOK', 'HISTORICAL:R3A-PREV-{tag}', "
      f"'LEGACY:BOOK:STATUTORY_BOOK:HISTORICAL:R3A-PREV-{tag}', "
      f"'STATUTORY_BOOK', '{_hash_g}', '{h.sql_escape(_payload_g)}', "
      f"'statutory_book_entries', {prev_g_id}, 0, 'POSTED', 2)")
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b_g})
h.check("S3-R2-03 carryover operation carries the historical row into "
        "FY2025", s_co == 200 and co.get("created_count") == 1,
        f"{s_co} {co}")
s_p, prep = prepare(b_g, 2025)
s_c, closed = close(prep["id"])
h.check("S3-R2-03 genuine carryover row (system-generated, audit-backed) "
        "keeps UNKNOWN semantics at closure revalidation",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

# (c) Equivalence: a stored row whose fee contradicts its bound
#     statutory document (registration would reject it) must also fail
#     closure revalidation, and is discharged via its ENTRY gap.
b_q = h.clone_branch("R3A03Q")
p_q = h.clone_party("R3A03Q")
c_q = h.clone_contract("R3A03Q", owner_party_id=p_q)
tv_q = make_terms(c_q, dict(SNAP_FULL, owner_party_id=p_q),
                  effective_from="2025-04-01")
bad_id = seed_row(b_q, 2025, c_q, p_q, f"R3A-BADFEE-{tag}",
                  dict(FULL, 報酬の額=99999, 締結年月日="2025-05-01"),
                  terms_id=str(tv_q), fact_date="'2025-06-01'")
s_p, prep = prepare(b_q, 2025)
s_c, closed = close(prep["id"])
h.check("S3-R2-03 closure revalidation rejects the same row registration "
        "rejects (fee contradicts the bound document)",
        s_c >= 400 and f"ENTRY:{bad_id}" in str(closed), f"{s_c} {closed}")
s_d, d = gap(b_q, 2025, f"ENTRY:{bad_id}")
assert s_d == 201, (s_d, d)
s_f, fin = finance.call(
    "POST", f"{G}/gap-dispositions/{d['id']}/final",
    {"final_disposition_basis": "R3検証: 文書と矛盾する行として最終処置"})
assert s_f == 200, (s_f, fin)
s_c, closed = close(prep["id"])
h.check("S3-R2-03 closure succeeds once the non-equivalent row is "
        "discharged through its ENTRY gap disposition",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

# ===========================================================================
# S3-R2-03 / 7: carryover linkage -- explicit none fact, boundary
# housing filter, entrustor rename, predicate-failing contract skipped.
# ===========================================================================
b_c = h.clone_branch("R3A03C")
p_c = h.clone_party("R3A03C")
h.sql(f"UPDATE parties SET display_name='旧委託者名' WHERE id={p_c}")
c_c = h.clone_contract("R3A03C", owner_party_id=p_c)
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R3A-BC-{tag}', '桜マンション', '名古屋市3-3', 'RC', "
      f"'ACTIVE', {b_c})")
bld_c = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R3A-BC-{tag}'"))


def add_unit_c(number, valid_from, valid_to):
    h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
          "owner_party_id, advertised_rent, advertised_common_fee, "
          "management_status, occupancy_status) VALUES "
          f"(1, {bld_c}, '{number}', {p_c}, 50000, 5000, 'MANAGED', 'VACANT')")
    uid = int(h.sql(
        f"SELECT id FROM units WHERE building_id={bld_c} "
        f"AND unit_number='{number}' ORDER BY id DESC LIMIT 1"))
    to_sql = "NULL" if valid_to is None else f"'{valid_to}'"
    h.sql("INSERT INTO management_contract_units (tenant_id, "
          "management_contract_id, unit_id, valid_from, valid_to) VALUES "
          f"(1, {c_c}, {uid}, '{valid_from}', {to_sql})")


add_unit_c("201", "2026-04-01", "2026-12-31")   # ends before FY2027 boundary
add_unit_c("202", "2026-04-01", None)           # still managed in FY2027
tv_c1 = make_terms(c_c, {"owner_party_id": p_c, "owner_name": "旧委託者名",
                         "fee_amount": 50000, "business": "維持管理",
                         "special": "特約OLD",
                         "conclusion_date": "2026-05-01"},
                   "2026-04-01", "2026-12-31", 1)
prev_items = {"委託者名": "旧委託者名", "締結年月日": "2026-05-01",
              "対象住宅": "桜マンション 201号室、桜マンション 202号室",
              "受託業務内容": "維持管理", "報酬の額": 50000,
              "特約・参考事項": "特約OLD"}
s, e = post_book({
    "recorded_branch_id": b_c, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_c,
    "owner_party_id": p_c, "statutory_items": prev_items,
    "source_event_ref": f"R3A-CARRY-PREV-{tag}", "terms_version_id": tv_c1,
    "original_fact_date": "2026-06-01"})
assert s == 201, (s, e)
# The entrustor renames; the FY2027 boundary document freezes the NEW
# name and explicitly confirms NO special terms.
h.sql(f"UPDATE parties SET display_name='新委託者名' WHERE id={p_c}")
tv_c2 = make_terms(c_c, {"owner_party_id": p_c, "owner_name": "新委託者名",
                         "fee_amount": 55000, "business": "維持管理",
                         "special": "NONE_CONFIRMED",
                         "conclusion_date": "2026-05-01"},
                   "2027-01-01", None, 2)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2027, "branch_id": b_c})
_, rows27 = finance.call(
    "GET", f"{G}/book-entries?branch_id={b_c}&fiscal_year=2027"
    f"&management_contract_id={c_c}")
carried = [r for r in rows27
           if r["source_event_ref"] == f"CARRYOVER:{c_c}:2027"]
h.check("S3-R2-03 carryover creates the FY2027 row from boundary facts",
        s_co == 200 and len(carried) == 1, f"{s_co} {co} {rows27}")
if carried:
    items = carried[0]["statutory_items"]
    h.check("S3-R2-03 carryover generates an explicit no-special-terms "
            "fact from the boundary snapshot (old special NOT inherited)",
            items["特約・参考事項"] == {"confirmed_none": True},
            f"{items}")
    h.check("S3-R2-03 carryover housing is filtered to assignments "
            "effective at the target-year boundary (201 ended, 202 kept)",
            "202" in str(items["対象住宅"])
            and "201" not in str(items["対象住宅"]), f"{items}")
    h.check("S3-R2-03 carryover follows the entrustor rename (new "
            "point-in-time name, content updated)",
            items["委託者名"] == "新委託者名", f"{items}")

# Predicate-failing contract at the boundary is skipped and reported.
c_s = h.clone_contract("R3A03S", owner_party_id=p_c)
tv_s1 = make_terms(c_s, {"owner_party_id": p_c, "fee_amount": 50000,
                         "business": "維持管理", "special": "特約A",
                         "conclusion_date": "2026-05-01"},
                   "2026-04-01", "2026-12-31", 1)
s, e = post_book({
    "recorded_branch_id": b_c, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_s,
    "owner_party_id": p_c,
    "statutory_items": dict(FULL, 委託者名="新委託者名"),
    "source_event_ref": f"R3A-SKIP-PREV-{tag}", "terms_version_id": tv_s1,
    "original_fact_date": "2026-06-01"})
assert s == 201, (s, e)
tv_s2 = make_terms(c_s, {"owner_party_id": p_c, "business": "維持管理",
                         "special": "特約A",
                         "conclusion_date": "2026-05-01"},
                   "2027-01-01", None, 2)  # no fee fact at the boundary
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2027, "branch_id": b_c})
h.check("S3-R2-03 contract whose boundary sources fail the predicate is "
        "skipped and reported (not silently carried with stale values)",
        s_co == 200 and c_s in (co.get("skipped_contract_ids") or []),
        f"{s_co} {co}")

print(f"stage3r3_book part2: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# S3-R2-01 / 1: an UNKNOWN fact date may be concretized only on a real
# evidentiary basis (a conclusion event of the same contract).
# ===========================================================================
b_1 = h.clone_branch("R3A01")
p_1 = h.clone_party("R3A01")
c_1 = h.clone_contract("R3A01", owner_party_id=p_1)
# R4 criterion correction (disclosed, R3-01-A / N01): the basis must
# prove CORRESPONDENCE with the target fact itself.  The target fact
# is bound to its own conclusion event from the start; a claimed date
# that is not that event's date is rejected, and the event's own date
# is accepted.  (The R3 form -- an unbound target plus a later event
# of the same contract with a matching date -- is exactly the
# same-contract + same-date shape the R3 signoff held insufficient.)
tv_u = make_terms(c_1, {"owner_party_id": p_1, "fee_amount": 50000,
                        "business": "維持管理", "special": "特約A"},
                  version=51)
s_ev, ev = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c_1, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-05-20T00:00:00Z", "terms_version_id": tv_u})
assert s_ev == 201, (s_ev, ev)
s, e = post_book({
    "recorded_branch_id": b_1, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c_1,
    "owner_party_id": p_1,
    "statutory_items": dict(FULL, 締結年月日="2026-05-20"),
    "source_event_ref": f"CONCL:{ev['id']}", "terms_version_id": tv_u})
assert s == 201, (s, e)
target_id = e["id"]
corr = {"recorded_branch_id": b_1, "recorded_fiscal_year": 2026,
        "entry_kind": "CORRECTION", "corrects_entry_id": target_id,
        "management_contract_id": c_1, "owner_party_id": p_1,
        "statutory_items": dict(FULL, 締結年月日="2026-05-21"),
        "source_event_ref": f"R3A-UNKC-{tag}",
        "correction_reason": "未知だった事実日の具体化試行",
        "correction_event_ref": f"R3A-UNKEV-{tag}",
        "original_fact_date": "2026-05-21",
        "terms_version_id": tv_u}
exec1.call("POST", f"{G}/book-entries/confirm", corr)
s, e = post_book(corr)
h.check("S3-R2-01 correction concretizing an UNKNOWN fact date to a "
        "date that is NOT the target fact's own event date is rejected "
        "(a caller-typed date is not proof)",
        s >= 400, f"{s} {e}")
corr2 = dict(corr, correction_event_ref=f"CONCL:{ev['id']}",
             source_event_ref=f"R3A-UNKC2-{tag}",
             statutory_items=dict(FULL, 締結年月日="2026-05-20"),
             original_fact_date="2026-05-20")
exec1.call("POST", f"{G}/book-entries/confirm", corr2)
s, e = post_book(corr2)
h.check("S3-R2-01 correction concretizing an UNKNOWN fact date IS "
        "accepted when the target fact's OWN bound conclusion event "
        "proves that exact date",
        s == 201 and e.get("original_fact_date") == "2026-05-20",
        f"{s} {e}")

# ===========================================================================
# S3-R2-01 / 2: recorded fiscal-year legality -- CORRECTION/SUPPLEMENT
# may not be recorded directly into an ended year outside the lawful
# PREPARED gap-discharge window.
# ===========================================================================
supp = {"recorded_branch_id": b_1, "recorded_fiscal_year": 2025,
        "origin_branch_id": b_1, "origin_fiscal_year": 2025,
        "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
        "corrects_entry_id": None, "management_contract_id": c_1,
        "owner_party_id": p_1, "statutory_items": dict(FULL),
        "source_event_ref": f"R3A-FYNG-{tag}",
        "correction_reason": "終了年度への直接補記試行",
        "original_fact_date": "2025-08-01"}
exec1.call("POST", f"{G}/book-entries/confirm", supp)
s, e = post_book(supp)
h.check("S3-R2-01 SUPPLEMENT directly specifying the ended FY2025 as "
        "recorded year is rejected (no PREPARED window for this branch)",
        s >= 400, f"{s} {e}")
corr3 = {"recorded_branch_id": b_1, "recorded_fiscal_year": 2025,
         "entry_kind": "CORRECTION", "corrects_entry_id": target_id,
         "management_contract_id": c_1, "owner_party_id": p_1,
         "statutory_items": dict(FULL),
         "source_event_ref": f"R3A-FYNGC-{tag}",
         "correction_reason": "終了年度への直接訂正試行",
         "correction_event_ref": f"R3A-FYNGEV-{tag}"}
exec1.call("POST", f"{G}/book-entries/confirm", corr3)
s, e = post_book(corr3)
h.check("S3-R2-01 CORRECTION directly specifying the ended FY2025 as "
        "recorded year is rejected (origin year != recording-act year)",
        s >= 400, f"{s} {e}")

# ===========================================================================
# S3-R2-02 / 2: historical attribution independence -- a contract whose
# current branch changed is still expected in its historical branch,
# discovered from the unit-assignment record, with NO book rows there.
# ===========================================================================
b_a = h.clone_branch("R3A02A")
b_b = h.clone_branch("R3A02B")
p_2 = h.clone_party("R3A02")
c_2 = h.clone_contract("R3A02", owner_party_id=p_2)
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R3A-B2-{tag}', '葵マンション', '名古屋市4-4', 'RC', "
      f"'ACTIVE', {b_a})")
bld_2 = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R3A-B2-{tag}'"))
h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
      "owner_party_id, advertised_rent, advertised_common_fee, "
      "management_status, occupancy_status) VALUES "
      f"(1, {bld_2}, '301', {p_2}, 50000, 5000, 'MANAGED', 'VACANT')")
u_2 = int(h.sql(f"SELECT id FROM units WHERE building_id={bld_2} "
                "AND unit_number='301'"))
h.sql("INSERT INTO management_contract_units (tenant_id, "
      "management_contract_id, unit_id, valid_from, valid_to) VALUES "
      f"(1, {c_2}, {u_2}, '2025-04-01', NULL)")
h.sql(f"UPDATE management_contracts SET branch_id={b_b}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c_2}")
s_p, prep = prepare(b_a, 2025)
s_c, closed = close(prep["id"])
h.check("S3-R2-02 contract whose current branch changed is still "
        "expected in its historical branch (unit-assignment discovery, "
        "no book rows there)",
        s_c >= 400 and f"CONTRACT:{c_2}" in str(closed), f"{s_c} {closed}")
s_d, d = gap(b_a, 2025, f"CONTRACT:{c_2}")
assert s_d == 201, (s_d, d)
s_f, fin = finance.call(
    "POST", f"{G}/gap-dispositions/{d['id']}/final",
    {"final_disposition_basis": "R3検証: 歴史的帰属の欠落として最終処置"})
assert s_f == 200, (s_f, fin)
s_c, closed = close(prep["id"])
h.check("S3-R2-02 historical-branch closure succeeds after the "
        "independently discovered fact is disposed",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

# ===========================================================================
# S3-R2-02 / 3: coverage identity -- a row carrying the right ref
# string but the WRONG terms version does not cover the event fact.
# ===========================================================================
b_v = h.clone_branch("R3A02V")
p_v = h.clone_party("R3A02V")
c_v = h.clone_contract("R3A02V", owner_party_id=p_v)
h.sql(f"UPDATE management_contracts SET branch_id={b_v}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c_v}")
tv_v = make_terms(c_v, {"owner_party_id": p_v, "fee": 1},
                  effective_from="2025-04-01", version=1)
tv_v_other = make_terms(c_v, {"owner_party_id": p_v, "fee": 2},
                        effective_from="2025-04-01", version=2)
s_ev, ev = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c_v, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv_v})
assert s_ev == 201, (s_ev, ev)
ev_id = ev["id"]
items_v = dict(FULL, 締結年月日="2025-05-01")
row_v_id = seed_row(b_v, 2025, c_v, p_v, f"CONCL:{ev_id}", items_v,
                    terms_id=str(tv_v_other), fact_date="'2025-05-01'")
s_p, prep = prepare(b_v, 2025)
s_c, closed = close(prep["id"])
h.check("S3-R2-02 a row with the event's ref string but a different "
        "terms version does NOT cover the event fact",
        s_c >= 400 and f"CONCL:{ev_id}" in str(closed), f"{s_c} {closed}")
# Correct the row's terms binding to the event's actual terms
# version: now the same row's identity fully verifies.
h.sql(f"UPDATE statutory_book_entries SET terms_version_id={tv_v} "
      f"WHERE tenant_id=1 AND source_event_ref='CONCL:{ev_id}'")
# R4 criterion correction (disclosed, R3-03-A / N05): with the terms
# identity corrected, the event fact IS covered -- but the row itself
# is bound to the legacy {owner_party_id, fee:1} snapshot, which
# states NO statutory fact, so the row cannot pass closure on shape.
# Closure is blocked by the row's ENTRY gap and succeeds only after
# that gap is finally disposed.
s_c, closed = close(prep["id"])
h.check("S3-R2-02 the event fact is covered once contract, terms "
        "version and fact date all verify, but the legacy-snapshot "
        "row itself blocks closure as an incomplete ENTRY fact",
        s_c >= 400 and f"CONCL:{ev_id}" not in str(closed)
        and f"ENTRY:{row_v_id}" in str(closed), f"{s_c} {closed}")
s_d, d = gap(b_v, 2025, f"ENTRY:{row_v_id}")
assert s_d == 201, (s_d, d)
s_f, fin = finance.call(
    "POST", f"{G}/gap-dispositions/{d['id']}/final",
    {"final_disposition_basis": "R4検証: 旧形式スナップショット行の最終処置"})
assert s_f == 200, (s_f, fin)
s_c, closed = close(prep["id"])
h.check("S3-R2-02 closure succeeds once the covered event's row is "
        "discharged through its ENTRY gap disposition",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

# ===========================================================================
# S3-R2-02 / 3b: mark_gap_supplemented ENTRY fallback -- the same ref
# string is not enough; contract + terms + origin must all verify.
# ===========================================================================
def entry_gap_case(suffix, supp_snapshot, supp_items, lineage=False):
    bb = h.clone_branch(f"R3A02{suffix}")
    pp = h.clone_party(f"R3A02{suffix}")
    cc = h.clone_contract(f"R3A02{suffix}", owner_party_id=pp)
    tv_t = make_terms(cc, dict(SNAP_FULL, owner_party_id=pp),
                      effective_from="2025-04-01", version=1)
    tid = seed_row(bb, 2025, cc, pp, f"R3A-GAP{suffix}-{tag}",
                   dict(FULL, 報酬の額=99999, 締結年月日="2025-05-01"),
                   terms_id=str(tv_t), fact_date="'2025-06-01'")
    s_d, d = gap(bb, 2025, f"ENTRY:{tid}")
    assert s_d == 201, (s_d, d)
    if supp_snapshot is None:
        tv_s = tv_t
    else:
        supp_snapshot = dict(supp_snapshot, owner_party_id=pp)
        tv_s = make_terms(cc, supp_snapshot,
                          effective_from="2025-04-01", version=2)
    supp = {"recorded_branch_id": bb, "recorded_fiscal_year": 2026,
            "origin_branch_id": bb, "origin_fiscal_year": 2025,
            "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
            "corrects_entry_id": None, "management_contract_id": cc,
            "owner_party_id": pp, "statutory_items": supp_items,
            "source_event_ref": f"R3A-GAP{suffix}-{tag}",
            "terms_version_id": tv_s,
            "correction_reason": "R3検証用補記",
            "original_fact_date": "2025-06-01"}
    if lineage:
        # R8 fixture alignment (S3-R7-01): the unbound form of this
        # GOOD case rested on field equality plus registration,
        # which the R7 signoff adjudication ruled is a bypass, not
        # a common source.  The proposition is unchanged (a
        # supplement provably bound to the target's fact discharges
        # the gap); the binding is now the product's genuine
        # correction lineage -- an explicit target binding.
        supp["entry_kind"] = "CORRECTION"
        supp.pop("supplement_kind", None)
        supp["corrects_entry_id"] = tid
        supp["correction_event_ref"] = f"R3A-GAPEV{suffix}-{tag}"
    exec1.call("POST", f"{G}/book-entries/confirm", supp)
    s_s, entry = post_book(supp)
    assert s_s == 201, (s_s, entry)
    return finance.call(
        "POST", f"{G}/gap-dispositions/{d['id']}/mark-supplemented",
        {"supplement_entry_id": entry["id"]})


# BAD: same ref string, but the supplement is bound to a DIFFERENT
# terms version (different fee fact) than the incomplete target row.
s_m, m = entry_gap_case(
    "X", {"fee_amount": 60000, "business": "維持管理",
          "special": "特約A", "conclusion_date": "2026-05-01"},
    dict(FULL, 報酬の額=60000))
h.check("S3-R2-02 mark-supplemented rejects a supplement whose ref "
        "string matches but whose terms version differs from the "
        "target fact", s_m >= 400, f"{s_m} {m}")

# GOOD: same ref string AND same contract, terms version and origin.
s_m, m = entry_gap_case("Y", None, dict(FULL), lineage=True)
h.check("S3-R2-02 mark-supplemented accepts a supplement provably "
        "bound to the same authoritative fact (same contract, terms "
        "version and origin)", s_m == 200
        and m.get("disposition_status") == "SUPPLEMENTED", f"{s_m} {m}")


# ===========================================================================
# S3-R2-02 / 1: a conclusion event whose date is UNKNOWN must not
# silently vanish from the expected set -- it surfaces as an explicit
# CONCL-UNKNOWN pending fact with a disposition path.
# NOTE: PATCH-04-09 (G1-05 B1) made fact_at nullable and gave
# UNKNOWN precision a lawful physical form (both fact values NULL);
# an unknown-date event can only arrive from a legacy store, so the
# row is written directly here to prove the mechanism, and removed
# in the finally block.
# ===========================================================================
b_u = h.clone_branch("R3A02U")
p_u = h.clone_party("R3A02U")
c_u = h.clone_contract("R3A02U", owner_party_id=p_u)
h.sql(f"UPDATE management_contracts SET branch_id={b_u}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c_u}")
ev_u = None
try:
    h.sql("INSERT INTO conclusion_events (tenant_id, contract_id, "
          "event_kind, fact_at, fact_date, fact_precision, source, "
          "recorded_by) "
          f"VALUES (1, {c_u}, 'INITIAL', NULL, NULL, 'UNKNOWN', "
          "'MANUAL', 2)")
    ev_u = int(h.sql(
        f"SELECT id FROM conclusion_events WHERE contract_id={c_u} "
        "AND fact_at IS NULL"))
    s_p, prep = prepare(b_u, 2025)
    s_c, closed = close(prep["id"])
    h.check("S3-R2-02 unknown-date conclusion event surfaces as an "
            "explicit CONCL-UNKNOWN pending fact at closure (does not "
            "silently vanish, no CONTRACT fallback either)",
            s_c >= 400 and f"CONCL-UNKNOWN:{c_u}" in str(closed)
            and f"CONTRACT:{c_u}" not in str(closed),
            f"{s_c} {closed}")
    # R4 identity change (disclosed, N03): the unknown fact_ref is
    # event-level -- CONCL-UNKNOWN:<contract>:<event>.
    s_d, d = gap(b_u, 2025, f"CONCL-UNKNOWN:{c_u}:{ev_u}")
    h.check("S3-R2-02 the CONCL-UNKNOWN fact has a lawful gap "
            "disposition path", s_d == 201, f"{s_d} {d}")
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d['id']}/final",
        {"final_disposition_basis": "R3検証: 日付不明イベントの最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed = close(prep["id"])
    h.check("S3-R2-02 closure succeeds once the unknown-date fact is "
            "disposed through its explicit pending path",
            s_c == 200 and closed["status"] == "CLOSED",
            f"{s_c} {closed}")
finally:
    if ev_u is not None:
        h.sql(f"DELETE FROM conclusion_events WHERE id={ev_u}")
    # PATCH-04-09: fact_at stays nullable by design; nothing to
    # restore beyond removing the fixture row above.

print(f"stage3r3_book: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
