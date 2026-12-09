"""G1-04 RW-6 Stage 3 R5 sub-batch A: S3-R4-01 (recorded-year legality
+ PREPARED gap identity), S3-R4-02 (expected-fact coverage + ENTRY
fallback same-fact proof), S3-R4-03 (M21 final source model:
conclusion-date proof by event kind, historical entrustor name,
immutable carryover source binding, carryover/closure boundary
equivalence, exact entrusted-business correspondence).

R5-N01..N10 per the R4 signoff adjudication (2026-12-09).  Every
check is written to FAIL on the R4 candidate (a099c56) for the
residual it targets and to PASS once the residual is closed.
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
        "gap_reason": "R5検証用", "supplement_plan": "補記予定"})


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
    code = f"R5-B{suffix}-{tag}"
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


def migration_record(row_id, ref, items):
    payload = {"statutory_items": items, "source_event_ref": ref}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    h.sql("INSERT INTO migration_batches (tenant_id, batch_code, "
          "migration_kind, source_description, cutoff_date, "
          "first_open_month, status, posted_by, control_totals, "
          "created_by) VALUES (1, "
          f"'MB-{ref}', 'INITIAL_ONBOARDING', 'R5検証用移行', '2024-03-31', "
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
# R5-N01 (S3-R4-01-A): a fact of the CURRENT open year may not be
# recorded directly into a FUTURE year as CORRECTION/SUPPLEMENT.
# ===========================================================================
b1 = h.clone_branch("R5N01")
p1 = h.clone_party("R5N01")
c1 = h.clone_contract("R5N01", owner_party_id=p1)
h.sql(f"UPDATE management_contracts SET branch_id={b1}, "
      f"start_date='2026-05-01', end_date=NULL WHERE id={c1}")
add_housing(b1, c1, p1, "2026-04-01", "1")
tv1 = make_terms(c1, dict(SNAP_FULL, owner_party_id=p1),
                 effective_from="2026-04-01", version=1)
row1 = seed_row(b1, 2026, c1, p1, f"R5-N01-TGT-{tag}",
                dict(FULL, 報酬の額=99999), terms_id=str(tv1),
                fact_date="'2026-06-01'")
corr1_future = {
    "recorded_branch_id": b1, "recorded_fiscal_year": 2027,
    "entry_kind": "CORRECTION", "corrects_entry_id": row1,
    "management_contract_id": c1, "owner_party_id": p1,
    "statutory_items": dict(FULL), "source_event_ref": f"R5-N01F-{tag}",
    "correction_reason": "未来年度への直接記録試行",
    "correction_event_ref": f"R5-N01EV-{tag}", "terms_version_id": tv1}
s, e = post_protected(corr1_future)
h.check("R5-N01 a CORRECTION of a current-open-year (2026) fact "
        "recorded directly into the FUTURE year 2027 is rejected",
        s >= 400, f"{s} {e}")
corr1_ok = dict(corr1_future, recorded_fiscal_year=2026,
                source_event_ref=f"R5-N01OK-{tag}",
                correction_event_ref=f"R5-N01EV2-{tag}")
s, e = post_protected(corr1_ok)
h.check("R5-N01 the same correction recorded in the current open "
        "year 2026 is accepted (no over-blocking)",
        s == 201, f"{s} {e}")
print(f"stage3r5_book N01: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N02 (S3-R4-01-B): the PREPARED gap window binds the REAL target
# gap of that branch x recorded year -- not another year's gap, not
# another category's gap.
# ===========================================================================
b2 = h.clone_branch("R5N02")
p2 = h.clone_party("R5N02")
c2 = h.clone_contract("R5N02", owner_party_id=p2)
h.sql(f"UPDATE management_contracts SET branch_id={b2}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c2}")
add_housing(b2, c2, p2, "2024-06-01", "2")
tv2 = make_terms(c2, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2024-06-01",
                      "owner_party_id": p2},
                 effective_from="2024-04-01", version=1)
ITEMS2 = dict(FULL, 締結年月日="2024-06-01")
s_p, prep25 = prepare(b2, 2025)
assert s_p == 201, (s_p, prep25)
s_p, prep24 = prepare(b2, 2024)
assert s_p == 201, (s_p, prep24)

# -- N02b: another CATEGORY's gap (CARRYOVER) must not authorize a
# supplement whose target fact is a conclusion event.
s_ev, ev2 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c2, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv2})
assert s_ev == 201, (s_ev, ev2)
s_d, d_carry = gap(b2, 2025, f"CARRYOVER:{c2}:2025")
assert s_d == 201, (s_d, d_carry)
supp2 = {
    "recorded_branch_id": b2, "recorded_fiscal_year": 2025,
    "origin_branch_id": b2, "origin_fiscal_year": 2025,
    "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
    "corrects_entry_id": None, "management_contract_id": c2,
    "owner_party_id": p2, "statutory_items": dict(ITEMS2),
    "source_event_ref": f"CONCL:{ev2['id']}",
    "correction_reason": "別カテゴリ欠落の借用試行",
    "original_fact_date": "2025-05-01", "terms_version_id": tv2}
s, e = post_protected(supp2)
h.check("R5-N02 a SUPPLEMENT for a conclusion-event fact is NOT "
        "authorized by a CARRYOVER gap disposition of the same "
        "contract (categories may not be borrowed)",
        s >= 400, f"{s} {e}")
if s >= 400:
    s_d, d_concl = gap(b2, 2025, f"CONCL:{ev2['id']}")
    assert s_d == 201, (s_d, d_concl)
    s, e = post_protected(supp2)
    h.check("R5-N02 the same supplement IS accepted once the actual "
            "CONCL gap disposition for its own fact exists",
            s == 201, f"{s} {e}")

# -- N02a: another YEAR's gap (disposition registered under the
# origin year 2025) must not authorize recording into 2024.
row2 = seed_row(b2, 2025, c2, p2, f"R5-N02-TGT-{tag}",
                dict(ITEMS2, 報酬の額=99999), terms_id=str(tv2),
                fact_date="'2025-06-01'")
s_d, d_entry = gap(b2, 2025, f"ENTRY:{row2}")
assert s_d == 201, (s_d, d_entry)
corr2_2024 = {
    "recorded_branch_id": b2, "recorded_fiscal_year": 2024,
    "entry_kind": "CORRECTION", "corrects_entry_id": row2,
    "management_contract_id": c2, "owner_party_id": p2,
    "statutory_items": dict(ITEMS2), "source_event_ref": f"R5-N02A-{tag}",
    "correction_reason": "別年度欠落の借用試行",
    "correction_event_ref": f"R5-N02EV-{tag}", "terms_version_id": tv2}
s, e = post_protected(corr2_2024)
h.check("R5-N02 a CORRECTION recorded into 2024 is NOT authorized "
        "by an ENTRY gap disposition registered under the origin "
        "year 2025 (the gap must belong to the recorded branch x year)",
        s >= 400, f"{s} {e}")
print(f"stage3r5_book N02: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N03 (S3-R4-01-B): a COMPLETED (SUPPLEMENTED) gap no longer
# authorizes further unrelated historical supplements.
# Plus R5-X1 (S3-R4-02-C): the ENTRY mark-supplemented string fallback
# must not deem two records the same fact when the ref is a plain
# manual string and both fact dates are unknown.
# ===========================================================================
b3 = h.clone_branch("R5N03")
p3 = h.clone_party("R5N03")
c3 = h.clone_contract("R5N03", owner_party_id=p3)
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c3}")
add_housing(b3, c3, p3, "2025-04-01", "3")
tv3 = make_terms(c3, dict(SNAP_FULL, owner_party_id=p3,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS3 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep3 = prepare(b3, 2025)
assert s_p == 201, (s_p, prep3)
row3 = seed_row(b3, 2025, c3, p3, f"R5-N03-TGT-{tag}",
                dict(ITEMS3, 報酬の額=99999), terms_id=str(tv3),
                fact_date="'2025-06-01'")
s_d, d3 = gap(b3, 2025, f"ENTRY:{row3}")
assert s_d == 201, (s_d, d3)
corr3 = {
    "recorded_branch_id": b3, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row3,
    "management_contract_id": c3, "owner_party_id": p3,
    "statutory_items": dict(ITEMS3), "source_event_ref": f"R5-N03C-{tag}",
    "correction_reason": "正規の訂正",
    "correction_event_ref": f"R5-N03EV-{tag}", "terms_version_id": tv3}
s, e = post_protected(corr3)
assert s == 201, (s, e)
corr3_id = e["id"]
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3['id']}/mark-supplemented",
    {"supplement_entry_id": corr3_id})
assert s_m == 200 and m["disposition_status"] == "SUPPLEMENTED", (s_m, m)
corr3b = dict(corr3, recorded_fiscal_year=2025,
              source_event_ref=f"R5-N03C2-{tag}",
              correction_event_ref=f"R5-N03EV2-{tag}",
              correction_reason="完了済み欠落の再利用試行")
s, e = post_protected(corr3b)
h.check("R5-N03 a second correction recorded into the PREPARED "
        "year is NOT authorized by the already-SUPPLEMENTED gap "
        "disposition of the first correction",
        s >= 400, f"{s} {e}")

# R5-X1: ENTRY fallback same-fact proof.
row3c = seed_row(b3, 2025, c3, p3, f"R5-MANUAL-{tag}",
                 dict(ITEMS3, 報酬の額=99999), terms_id=str(tv3),
                 fact_date="NULL")
s_d, d3c = gap(b3, 2025, f"ENTRY:{row3c}")
assert s_d == 201, (s_d, d3c)
# The discharging row is seeded directly: the API always stamps a
# fact date on a SUPPLEMENT, so the both-dates-unknown stored-row
# constellation the fallback governs can only be built as a stored
# row (the fallback itself operates purely on stored rows).
supp3c_id = seed_row(b3, 2025, c3, p3, f"R5-MANUAL-{tag}",
                     dict(ITEMS3), kind="SUPPLEMENT",
                     terms_id=str(tv3), fact_date="NULL")
h.sql(f"UPDATE statutory_book_entries SET recorded_fiscal_year=2026 "
      f"WHERE id={supp3c_id}")
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3c['id']}/mark-supplemented",
    {"supplement_entry_id": supp3c_id})
h.check("R5-X1 (S3-R4-02-C) mark-supplemented refuses the string "
        "fallback when the ref is a plain manual string and BOTH "
        "fact dates are unknown (no verifiable same-fact basis)",
        s_m >= 400, f"{s_m} {m}")
print(f"stage3r5_book N03: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N04 (S3-R4-02-A): an unknown-date ORIGINAL/CHANGE row must NOT
# cover the initial CONTRACT fact.
# ===========================================================================
b4 = h.clone_branch("R5N04")
p4 = h.clone_party("R5N04")
c4 = h.clone_contract("R5N04", owner_party_id=p4)
h.sql(f"UPDATE management_contracts SET branch_id={b4}, "
      f"start_date='2025-05-01', end_date=NULL WHERE id={c4}")
add_housing(b4, c4, p4, "2025-04-01", "4")
tv4 = make_terms(c4, dict(SNAP_FULL, owner_party_id=p4,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS4 = dict(FULL, 締結年月日="2025-05-01")
seed_row(b4, 2025, c4, p4, f"R5-N04-CHG-{tag}", dict(ITEMS4),
         kind="CHANGE", terms_id=str(tv4), fact_date="NULL")
s_p, prep4 = prepare(b4, 2025)
assert s_p == 201, (s_p, prep4)
s_c, closed4 = close(prep4["id"])
h.check("R5-N04 annual closure is BLOCKED: an unknown-date CHANGE "
        "row does not cover the initial CONTRACT fact",
        s_c >= 400 and f"CONTRACT:{c4}" in str(closed4),
        f"{s_c} {closed4}")
if s_c >= 400:
    s_d, d4 = gap(b4, 2025, f"CONTRACT:{c4}")
    assert s_d == 201, (s_d, d4)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d4['id']}/final",
        {"final_disposition_basis": "R5検証: 初期事実の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed4 = close(prep4["id"])
    h.check("R5-N04 closure succeeds after the CONTRACT fact is "
            "discharged through its gap disposition",
            s_c == 200 and closed4["status"] == "CLOSED",
            f"{s_c} {closed4}")
print(f"stage3r5_book N04: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N05 (S3-R4-02-B): a row of the WRONG branch x year must not
# discharge the fact coverage of the correct branch x year, even
# through a correction lineage.
# ===========================================================================
bA = h.clone_branch("R5N05A")
bB = h.clone_branch("R5N05B")
p5 = h.clone_party("R5N05")
c5 = h.clone_contract("R5N05", owner_party_id=p5)
h.sql(f"UPDATE management_contracts SET branch_id={bA}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c5}")
add_housing(bA, c5, p5, "2025-04-01", "5")
tv5 = make_terms(c5, dict(SNAP_FULL, owner_party_id=p5,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS5 = dict(FULL, 締結年月日="2025-05-01")
s_ev, ev5 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c5, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv5})
assert s_ev == 201, (s_ev, ev5)
row5B = seed_row(bB, 2025, c5, p5, f"CONCL:{ev5['id']}", dict(ITEMS5),
                 terms_id=str(tv5), fact_date="'2025-05-01'")
seed_row(bA, 2025, c5, p5, f"R5-N05-CORR-{tag}", dict(ITEMS5),
         kind="CORRECTION", terms_id=str(tv5), fact_date="'2025-05-01'",
         corrects=str(row5B))
s_p, prep5 = prepare(bA, 2025)
assert s_p == 201, (s_p, prep5)
s_c, closed5 = close(prep5["id"])
h.check("R5-N05 closure of branch A is BLOCKED: the CONCL fact is "
        "not covered by a row recorded under branch B, even via a "
        "correction lineage pointing at that row",
        s_c >= 400 and f"CONCL:{ev5['id']}" in str(closed5),
        f"{s_c} {closed5}")
seed_row(bA, 2025, c5, p5, f"CONCL:{ev5['id']}", dict(ITEMS5),
         kind="CHANGE", terms_id=str(tv5), fact_date="'2025-05-01'")
s_c, closed5 = close(prep5["id"])
h.check("R5-N05 closure succeeds once a row of the correct branch "
        "x year covers the event fact",
        s_c == 200 and closed5["status"] == "CLOSED", f"{s_c} {closed5}")
print(f"stage3r5_book N05: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N06 (S3-R4-03-01): a CHANGE event must not prove an arbitrary
# earlier conclusion date; an INITIAL event proves its own date.
# ===========================================================================
b6 = h.clone_branch("R5N06")
p6 = h.clone_party("R5N06")
c6 = h.clone_contract("R5N06", owner_party_id=p6)
h.sql(f"UPDATE management_contracts SET branch_id={b6}, "
      f"start_date='2026-04-01', end_date=NULL WHERE id={c6}")
add_housing(b6, c6, p6, "2026-04-01", "6")
tv6 = make_terms(c6, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "owner_party_id": p6},
                 effective_from="2026-04-01", version=1)
s_ev, ev6chg = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c6, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2026-08-01T00:00:00Z", "terms_version_id": tv6})
assert s_ev == 201, (s_ev, ev6chg)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6,
    "statutory_items": dict(FULL, 締結年月日="2026-01-01"),
    "source_event_ref": f"CONCL:{ev6chg['id']}",
    "terms_version_id": tv6})
h.check("R5-N06 an entry bound to a CHANGE event (2026-08-01) "
        "claiming an arbitrary earlier conclusion date (2026-01-01) "
        "with no document stating it is rejected",
        s >= 400, f"{s} {e}")
s_ev, ev6ini = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c6, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-05-01T00:00:00Z", "terms_version_id": tv6})
assert s_ev == 201, (s_ev, ev6ini)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6,
    "statutory_items": dict(FULL, 締結年月日="2026-05-01"),
    "source_event_ref": f"CONCL:{ev6ini['id']}",
    "terms_version_id": tv6})
h.check("R5-N06 an INITIAL event proves its OWN conclusion date "
        "(2026-05-01) and the entry is accepted",
        s == 201, f"{s} {e}")
print(f"stage3r5_book N06: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N07 (S3-R4-03-02): after an entrustor rename, a historical book
# row may not pass with the CURRENT party name as its historical
# name; the historical record states the old name.
# ===========================================================================
b7 = h.clone_branch("R5N07")
p7 = h.clone_party("R5N07")
c7 = h.clone_contract("R5N07", owner_party_id=p7)
h.sql(f"UPDATE management_contracts SET branch_id={b7}, "
      f"start_date='2026-05-01', end_date=NULL WHERE id={c7}")
add_housing(b7, c7, p7, "2025-04-01", "7")
ITEMS7_OLD = {"委託者名": "R5旧名称", "締結年月日": "2025-05-01",
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理", "報酬の額": 50000,
              "特約・参考事項": "特約A"}
ITEMS7_NEW = dict(ITEMS7_OLD, 委託者名="R5新名称")
row7 = seed_row(b7, 2025, c7, p7, f"HISTORICAL:R5-N07-{tag}",
                dict(ITEMS7_NEW))
migration_record(row7, f"HISTORICAL:R5-N07-{tag}", ITEMS7_OLD)
h.sql(f"UPDATE parties SET display_name='R5新名称' WHERE id={p7}")
s_p, prep7 = prepare(b7, 2025)
assert s_p == 201, (s_p, prep7)
s_c, closed7 = close(prep7["id"])
h.check("R5-N07 closure is BLOCKED: the historical row claiming "
        "the CURRENT (renamed) party name is not proven as the "
        "historical entrustor name (the historical record states "
        "the old name)",
        s_c >= 400 and f"ENTRY:{row7}" in str(closed7),
        f"{s_c} {closed7}")
if s_c >= 400:
    s_d, d7 = gap(b7, 2025, f"ENTRY:{row7}")
    assert s_d == 201, (s_d, d7)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d7['id']}/final",
        {"final_disposition_basis": "R5検証: 歴史名称未証明行の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed7 = close(prep7["id"])
    h.check("R5-N07 closure succeeds after the unproven historical "
            "row is discharged through its ENTRY gap",
            s_c == 200 and closed7["status"] == "CLOSED",
            f"{s_c} {closed7}")
# Registration side: a correction of the trusted historical row
# claiming the current name (terms document without a frozen name).
tv7 = make_terms(c7, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-05-01",
                      "owner_party_id": p7},
                 effective_from="2025-04-01", version=1)
corr7 = {
    "recorded_branch_id": b7, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row7,
    "management_contract_id": c7, "owner_party_id": p7,
    "statutory_items": dict(ITEMS7_NEW),
    "source_event_ref": f"R5-N07C-{tag}",
    "correction_reason": "現在名称による歴史事実の訂正試行",
    "correction_event_ref": f"R5-N07EV-{tag}", "terms_version_id": tv7}
s, e = post_protected(corr7)
h.check("R5-N07 a CORRECTION of the trusted historical row "
        "claiming the current party name as the historical name "
        "is rejected at registration",
        s >= 400, f"{s} {e}")
print(f"stage3r5_book N07: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N08 (S3-R4-03-03): after carryover, appending a correction to
# the previous year must NOT change the carryover row's source.
# ===========================================================================
b8 = h.clone_branch("R5N08")
p8 = h.clone_party("R5N08")
c8 = h.clone_contract("R5N08", owner_party_id=p8)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c8}")
ITEMS8 = {"委託者名": "帳簿検証委託者", "締結年月日": "2024-06-01",
          "対象住宅": "帳簿検証住宅 101号室",
          "受託業務内容": "維持管理", "報酬の額": 50000,
          "特約・参考事項": "特約A"}
row8 = seed_row(b8, 2024, c8, p8, f"HISTORICAL:R5-N08-{tag}",
                dict(ITEMS8), fact_date="'2024-06-01'")
migration_record(row8, f"HISTORICAL:R5-N08-{tag}", ITEMS8)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b8})
assert s_co == 200 and co.get("created_count") == 1, (s_co, co)
carry8_id = co["entries"][0]["id"]
# Append a later previous-year row with DIFFERENT housing: a dynamic
# latest-row lookup would now resolve the carryover source to it.
seed_row(b8, 2024, c8, p8, f"R5-N08-LATE-{tag}",
         dict(ITEMS8, 対象住宅="帳簿検証住宅 202号室"),
         fact_date="'2024-07-01'")
s_p, prep8 = prepare(b8, 2025)
assert s_p == 201, (s_p, prep8)
s_c, closed8 = close(prep8["id"])
h.check("R5-N08 target-year closure still passes after a later "
        "previous-year row is appended: the carryover row's source "
        "remains the row bound at generation time",
        s_c == 200 and closed8["status"] == "CLOSED",
        f"{s_c} {closed8}")
print(f"stage3r5_book N08: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N09 (S3-R4-03-04): carryover generation and closure judge the
# SAME target-year boundary housing set (true generation->closure
# chain).
# ===========================================================================
b9 = h.clone_branch("R5N09")
p9 = h.clone_party("R5N09")
c9 = h.clone_contract("R5N09", owner_party_id=p9)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c9}")
add_housing(b9, c9, p9, "2024-04-01", "9a", unit="201",
            valid_to="2025-03-31")
add_housing(b9, c9, p9, "2024-04-01", "9b", unit="202")
ITEMS9 = {"委託者名": "帳簿検証委託者", "締結年月日": "2024-06-01",
          "対象住宅": ["帳簿検証住宅 201号室", "帳簿検証住宅 202号室"],
          "受託業務内容": "維持管理", "報酬の額": 50000,
          "特約・参考事項": "特約A"}
row9 = seed_row(b9, 2024, c9, p9, f"HISTORICAL:R5-N09-{tag}",
                dict(ITEMS9), fact_date="'2024-06-01'")
migration_record(row9, f"HISTORICAL:R5-N09-{tag}", ITEMS9)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b9})
h.check("R5-N09 carryover generation succeeds at the target-year "
        "boundary (only unit 202 remains managed)",
        s_co == 200 and co.get("created_count") == 1, f"{s_co} {co}")
s_p, prep9 = prepare(b9, 2025)
assert s_p == 201, (s_p, prep9)
s_c, closed9 = close(prep9["id"])
h.check("R5-N09 closure of the target year judges the SAME "
        "boundary housing set as generation (the generated row "
        "passes its own closure)",
        s_c == 200 and closed9["status"] == "CLOSED",
        f"{s_c} {closed9}")
print(f"stage3r5_book N09: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R5-N10 (S3-R4-03-05): the entrusted business must correspond
# EXACTLY to the authoritative document; extra unproven business
# content is rejected.
# ===========================================================================
b10 = h.clone_branch("R5N10")
p10 = h.clone_party("R5N10")
c10 = h.clone_contract("R5N10", owner_party_id=p10)
h.sql(f"UPDATE management_contracts SET branch_id={b10}, "
      f"start_date='2026-04-01', end_date=NULL WHERE id={c10}")
add_housing(b10, c10, p10, "2026-04-01", "10")
tv10 = make_terms(c10, dict(SNAP_FULL, owner_party_id=p10),
                  effective_from="2026-04-01", version=1)
s, e = post_book({
    "recorded_branch_id": b10, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c10,
    "owner_party_id": p10,
    "statutory_items": dict(FULL, 受託業務内容=["維持管理", "未約定業務"]),
    "source_event_ref": f"R5-N10X-{tag}", "terms_version_id": tv10,
    "original_fact_date": "2026-06-01"})
h.check("R5-N10 an entry whose business list CONTAINS the "
        "authoritative business plus an unproven extra business "
        "is rejected (exact correspondence, not containment)",
        s >= 400, f"{s} {e}")
s, e = post_book({
    "recorded_branch_id": b10, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c10,
    "owner_party_id": p10,
    "statutory_items": dict(FULL, 受託業務内容=["維持管理"]),
    "source_event_ref": f"R5-N10OK-{tag}", "terms_version_id": tv10,
    "original_fact_date": "2026-06-01"})
h.check("R5-N10 the exact business set (single-element list) is "
        "accepted", s == 201, f"{s} {e}")
print(f"stage3r5_book N10: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

h.finish()
