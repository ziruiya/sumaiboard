"""G1-04 RW-6 Stage 3 R8 sub-batch: S3-R7-01 (common-source proof
closure, COV03-M07 / R7-01-A) and S3-R7-02 (historical-name proof
closure, COV03-M08 / R7-M21-01).

R8-N01..N06 per the R7 signoff adjudication (2026-12-09,
SUMAIBOARD-G1-04-RW6-STAGE3-R7-SIGNOFF-20261209).  Every
discriminating check is written to FAIL on the R7 candidate
(2f16cc3 == 8603214d content) and to PASS once the two remaining
proof predicates are closed; positive controls pass on both where
their basis is lawful.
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
        "gap_reason": "R8検証用", "supplement_plan": "補記予定"})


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
        f"AND source_event_ref='{ref}' AND entry_kind='{kind}' "
        "ORDER BY id DESC LIMIT 1"))


def add_housing(branch, contract, party, valid_from, suffix,
                building="帳簿検証住宅", unit="101", valid_to=None):
    code = f"R8-B{suffix}-{tag}"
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
    ver = int(h.sql(f"SELECT version FROM parties WHERE id={party_id}"))
    s, b = finance.call("PUT", f"/api/rental/parties/{party_id}",
                        {"display_name": name, "version": ver})
    assert s == 200, (s, b)


def migration_record(row_id, ref, items, marker, identity_key):
    """A real migration registry record targeting ``row_id``; the
    legacy source record it denotes is identified by
    ``identity_key`` (distinct markers => distinct source records)."""
    payload = {"statutory_items": items, "source_event_ref": ref,
               "marker": marker}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    batch_code = f"MB-{marker}-{tag}"
    h.sql("INSERT INTO migration_batches (tenant_id, batch_code, "
          "migration_kind, source_description, cutoff_date, "
          "first_open_month, status, posted_by, control_totals, "
          "created_by) VALUES (1, "
          f"'{batch_code}', 'INITIAL_ONBOARDING', 'R8検証用移行', "
          f"'2024-03-31', '2024-04-01', 'POSTED', 2, '{{}}', 2)")
    batch_id = int(h.sql(
        f"SELECT id FROM migration_batches WHERE batch_code='{batch_code}'"))
    payload_sql = h.sql_escape(raw)
    h.sql("INSERT INTO migration_batch_items (tenant_id, batch_id, "
          "source_system, source_namespace, source_record_key, "
          "source_identity_key, object_category, source_payload_hash, "
          "source_payload, target_entity_type, target_entity_id, "
          "source_amount, result, created_by) VALUES (1, "
          f"{batch_id}, 'LEGACY', 'BOOK', '{marker}', "
          f"'{identity_key}', 'STATUTORY_BOOK', "
          f"'{digest}', '{payload_sql}', 'statutory_book_entries', "
          f"{row_id}, 0, 'POSTED', 2)")
    return batch_id


FULL = {"委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
        "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
        "報酬の額": 50000, "特約・参考事項": "特約A"}
SNAP_FULL = {"fee_amount": 50000, "business": "維持管理",
             "special": "特約A", "conclusion_date": "2026-05-01"}

# ===========================================================================
# R8-N01 (S3-R7-01): a supplement created through the REAL
# registration API -- therefore carrying a genuine SUCCEEDED
# g104.book_entries.create audit -- still cannot discharge an
# ENTRY gap when it shares no actual common source with the
# target (plain caller-chosen ref, copied fields only).
# ===========================================================================
b1 = h.clone_branch("R8N01")
p1 = h.clone_party("R8N01")
c1 = h.clone_contract("R8N01", owner_party_id=p1)
h.sql(f"UPDATE management_contracts SET branch_id={b1}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c1}")
add_housing(b1, c1, p1, "2025-04-01", "1")
tv1 = make_terms(c1, dict(SNAP_FULL, owner_party_id=p1,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS1 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep1 = prepare(b1, 2025)
assert s_p == 201, (s_p, prep1)
row1t = seed_row(b1, 2025, c1, p1, f"R8-MANUAL-{tag}",
                 dict(ITEMS1, 報酬の額=99999), terms_id=str(tv1),
                 fact_date="'2025-06-01'")
s_d, d1 = gap(b1, 2025, f"ENTRY:{row1t}")
assert s_d == 201, (s_d, d1)
supp1 = {"recorded_branch_id": b1, "recorded_fiscal_year": 2026,
         "origin_branch_id": b1, "origin_fiscal_year": 2025,
         "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
         "corrects_entry_id": None, "management_contract_id": c1,
         "owner_party_id": p1, "statutory_items": dict(ITEMS1),
         "source_event_ref": f"R8-MANUAL-{tag}",
         "correction_reason": "登録経由の補記（共通来源なし）",
         "original_fact_date": "2025-06-01", "terms_version_id": tv1}
s, e1 = post_protected(supp1)
assert s == 201, (s, e1)
audit_n = int(h.sql(
    "SELECT COUNT(*) FROM audit_events WHERE "
    "action='g104.book_entries.create' AND "
    "object_type='statutory_book_entries' AND "
    f"object_id={e1['id']} AND result='SUCCEEDED'"))
h.check("R8-N01 construction: the supplement really entered "
        "through the registration API and carries a SUCCEEDED "
        "create audit", audit_n >= 1, f"audit={audit_n}")
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d1['id']}/mark-supplemented",
    {"supplement_entry_id": e1["id"]})
h.check("R8-N01 mark-supplemented refuses a registered supplement "
        "with a genuine create audit but no common actual source "
        "(a successful audit proves the operation, not the fact)",
        s_m >= 400, f"{s_m} {m}")
h.check("R8-N01 the ENTRY gap remains PENDING_SUPPLEMENT",
        gap_status(prep1["id"], d1["id"]) == "PENDING_SUPPLEMENT",
        f"{gap_status(prep1['id'], d1['id'])}")
print(f"stage3r8_book N01: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R8-N02 (S3-R7-01): two rows whose ref STRINGS are identical
# (HISTORICAL:<same label>) but whose ACTUAL source records are
# different migration records (different legacy source identity)
# are not the same fact.
# ===========================================================================
b2 = h.clone_branch("R8N02")
p2 = h.clone_party("R8N02")
c2 = h.clone_contract("R8N02", owner_party_id=p2)
h.sql(f"UPDATE management_contracts SET branch_id={b2}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c2}")
add_housing(b2, c2, p2, "2025-04-01", "2")
tv2 = make_terms(c2, dict(SNAP_FULL, owner_party_id=p2,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS2 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep2 = prepare(b2, 2025)
assert s_p == 201, (s_p, prep2)
ref2 = f"HISTORICAL:R8-SAME-{tag}"
row2t = seed_row(b2, 2025, c2, p2, ref2,
                 dict(ITEMS2, 報酬の額=99999), terms_id=str(tv2),
                 fact_date="'2025-06-01'")
migration_record(row2t, ref2, dict(ITEMS2, 報酬の額=99999),
                 f"TGT{tag}", f"LEGACY:BOOK:SRC-A-{tag}")
s_d, d2 = gap(b2, 2025, f"ENTRY:{row2t}")
assert s_d == 201, (s_d, d2)
supp2_id = seed_row(b2, 2025, c2, p2, ref2, dict(ITEMS2),
                    kind="SUPPLEMENT", terms_id=str(tv2),
                    fact_date="'2025-06-01'")
h.sql(f"UPDATE statutory_book_entries SET recorded_fiscal_year=2026 "
      f"WHERE id={supp2_id}")
migration_record(supp2_id, ref2, dict(ITEMS2),
                 f"SUP{tag}", f"LEGACY:BOOK:SRC-B-{tag}")
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d2['id']}/mark-supplemented",
    {"supplement_entry_id": supp2_id})
h.check("R8-N02 mark-supplemented refuses two rows with identical "
        "ref strings whose actual migration source records differ",
        s_m >= 400, f"{s_m} {m}")
h.check("R8-N02 the ENTRY gap remains PENDING_SUPPLEMENT",
        gap_status(prep2["id"], d2["id"]) == "PENDING_SUPPLEMENT",
        f"{gap_status(prep2['id'], d2['id'])}")
print(f"stage3r8_book N02: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R8-N03 (S3-R7-01, positive controls): a supplement sharing a
# REAL common source with its target (the same conclusion event),
# and a supplement bound by a genuine correction lineage, both
# still discharge their ENTRY gaps.
# ===========================================================================
b3 = h.clone_branch("R8N03")
p3 = h.clone_party("R8N03")
c3 = h.clone_contract("R8N03", owner_party_id=p3)
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c3}")
add_housing(b3, c3, p3, "2025-04-01", "3")
tv3 = make_terms(c3, dict(SNAP_FULL, owner_party_id=p3,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
s_ev, ev3 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c3, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv3})
assert s_ev == 201, (s_ev, ev3)
ITEMS3 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep3 = prepare(b3, 2025)
assert s_p == 201, (s_p, prep3)
row3t = seed_row(b3, 2025, c3, p3, f"CONCL:{ev3['id']}",
                 dict(ITEMS3, 報酬の額=99999), terms_id=str(tv3),
                 fact_date="'2025-05-01'")
s_d, d3 = gap(b3, 2025, f"ENTRY:{row3t}")
assert s_d == 201, (s_d, d3)
supp3 = {"recorded_branch_id": b3, "recorded_fiscal_year": 2026,
         "origin_branch_id": b3, "origin_fiscal_year": 2025,
         "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
         "corrects_entry_id": None, "management_contract_id": c3,
         "owner_party_id": p3, "statutory_items": dict(ITEMS3),
         "source_event_ref": f"CONCL:{ev3['id']}",
         "correction_reason": "同一締結イベントを共通来源とする補記",
         "original_fact_date": "2025-05-01", "terms_version_id": tv3}
s, e3 = post_protected(supp3)
assert s == 201, (s, e3)
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3['id']}/mark-supplemented",
    {"supplement_entry_id": e3["id"]})
h.check("R8-N03 control (common source): a supplement verifying "
        "against the SAME real conclusion event as its target "
        "discharges the ENTRY gap",
        s_m == 200 and m.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {m}")

b3b = h.clone_branch("R8N03B")
p3b = h.clone_party("R8N03B")
c3b = h.clone_contract("R8N03B", owner_party_id=p3b)
h.sql(f"UPDATE management_contracts SET branch_id={b3b}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c3b}")
add_housing(b3b, c3b, p3b, "2025-04-01", "3b")
tv3b = make_terms(c3b, dict(SNAP_FULL, owner_party_id=p3b,
                            conclusion_date="2025-05-01"),
                  effective_from="2025-04-01", version=1)
ITEMS3B = dict(FULL, 締結年月日="2025-05-01")
s_p, prep3b = prepare(b3b, 2025)
assert s_p == 201, (s_p, prep3b)
row3bt = seed_row(b3b, 2025, c3b, p3b, f"R8-LIN-{tag}",
                  dict(ITEMS3B, 報酬の額=99999), terms_id=str(tv3b),
                  fact_date="'2025-06-01'")
s_d, d3b = gap(b3b, 2025, f"ENTRY:{row3bt}")
assert s_d == 201, (s_d, d3b)
supp3b = {"recorded_branch_id": b3b, "recorded_fiscal_year": 2026,
          "origin_branch_id": b3b, "origin_fiscal_year": 2025,
          "entry_kind": "CORRECTION",
          "corrects_entry_id": row3bt, "management_contract_id": c3b,
          "owner_party_id": p3b, "statutory_items": dict(ITEMS3B),
          "source_event_ref": f"R8-LIN-SUPP-{tag}",
          "correction_reason": "対象行への明示譜系バインドによる補記",
          "correction_event_ref": f"R8-LIN-EV-{tag}",
          "original_fact_date": "2025-06-01", "terms_version_id": tv3b}
s, e3b = post_protected(supp3b)
assert s == 201, (s, e3b)
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3b['id']}/mark-supplemented",
    {"supplement_entry_id": e3b["id"]})
h.check("R8-N03 control (lineage): a supplement bound to its "
        "target by a genuine correction lineage discharges the "
        "ENTRY gap",
        s_m == 200 and m.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {m}")
print(f"stage3r8_book N03: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R8-N04 / N05 (S3-R7-02): historical true name A, current name B,
# root row's erroneous self-statement C (C != B, no source proof
# of C anywhere).  The root verifiably records a real INITIAL
# conclusion event -- that proves the event, never the name C.
# ===========================================================================
NAME_A = "R8N04歴史名称A"
NAME_B = "R8N04現在名称B"
NAME_C = "R8N04誤自述名称C"
b4 = h.clone_branch("R8N04")
p4 = h.clone_party("R8N04")
h.sql(f"UPDATE parties SET display_name='{NAME_A}' WHERE id={p4}")
c4 = h.clone_contract("R8N04", owner_party_id=p4)
h.sql(f"UPDATE management_contracts SET branch_id={b4}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c4}")
add_housing(b4, c4, p4, "2025-04-01", "4")
tv4 = make_terms(c4, dict(SNAP_FULL, owner_party_id=p4,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
s_ev, ev4 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv4})
assert s_ev == 201, (s_ev, ev4)
ITEMS4_C = {"委託者名": NAME_C, "締結年月日": "2025-05-01",
            "対象住宅": "帳簿検証住宅 101号室",
            "受託業務内容": "維持管理", "報酬の額": 50000,
            "特約・参考事項": "特約A"}
row4 = seed_row(b4, 2025, c4, p4, f"CONCL:{ev4['id']}",
                dict(ITEMS4_C), terms_id=str(tv4),
                fact_date="'2025-05-01'")
rename_party(p4, NAME_B)
corr4 = {
    "recorded_branch_id": b4, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row4,
    "management_contract_id": c4, "owner_party_id": p4,
    "statutory_items": dict(ITEMS4_C),
    "source_event_ref": f"R8-N04C-{tag}",
    "correction_reason": "根行の未証明自述名称Cを維持する訂正試行",
    "correction_event_ref": f"R8-N04EV-{tag}", "terms_version_id": tv4}
s, e = post_protected(corr4)
h.check("R8-N04 a CORRECTION keeping the root's unproven "
        "self-stated name C is rejected even though the root "
        "verifiably records a real CONCL event (event existence "
        "is not name proof; C is neither A nor B)",
        s >= 400, f"{s} {e}")
print(f"stage3r8_book N04: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# R8-N05: the same unproven name C must also fail the closure
# face (the year must not close on it) and the gap face (an ENTRY
# gap must be openable for the row -- it is NOT complete).
s_p, prep4 = prepare(b4, 2025)
assert s_p == 201, (s_p, prep4)
s_c, closed4 = close(prep4["id"])
h.check("R8-N05 closure revalidation refuses to close the year "
        "over the unproven name C",
        not (s_c == 200 and closed4.get("status") == "CLOSED"),
        f"{s_c} {closed4}")
s_d, d4 = gap(b4, 2025, f"ENTRY:{row4}")
h.check("R8-N05 gap revalidation agrees: the row carrying the "
        "unproven name C is incomplete, so an ENTRY gap may be "
        "opened for it (it is not judged gap-free)",
        s_d == 201, f"{s_d} {d4}")
print(f"stage3r8_book N05: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R8-N06 (S3-R7-02, positive control): the historical name A is
# proven by a REAL name basis -- the bound terms document (a
# formal contract document) explicitly states owner_name=A.
# Registration, closure and gap revalidation all pass DIRECTLY
# on that source proof; no gap disposition is created or used.
# ===========================================================================
NAME6_A = "R8N06歴史名称A"
NAME6_B = "R8N06現在名称B"
b6 = h.clone_branch("R8N06")
p6 = h.clone_party("R8N06")
h.sql(f"UPDATE parties SET display_name='{NAME6_A}' WHERE id={p6}")
c6 = h.clone_contract("R8N06", owner_party_id=p6)
h.sql(f"UPDATE management_contracts SET branch_id={b6}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c6}")
add_housing(b6, c6, p6, "2025-04-01", "6")
tv6 = make_terms(c6, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-05-01",
                      "owner_party_id": p6, "owner_name": NAME6_A},
                 effective_from="2025-04-01", version=1)
s_ev, ev6 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c6, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv6})
assert s_ev == 201, (s_ev, ev6)
ITEMS6_A = {"委託者名": NAME6_A, "締結年月日": "2025-05-01",
            "対象住宅": "帳簿検証住宅 101号室",
            "受託業務内容": "維持管理", "報酬の額": 50000,
            "特約・参考事項": "特約A"}
row6 = seed_row(b6, 2025, c6, p6, f"CONCL:{ev6['id']}",
                dict(ITEMS6_A), terms_id=str(tv6),
                fact_date="'2025-05-01'")
rename_party(p6, NAME6_B)
s_d, d6 = gap(b6, 2025, f"ENTRY:{row6}")
h.check("R8-N06 gap face: no ENTRY gap may be opened for the row "
        "whose historical name A is proven by the bound document",
        s_d >= 400, f"{s_d} {d6}")
corr6 = {
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row6,
    "management_contract_id": c6, "owner_party_id": p6,
    "statutory_items": dict(ITEMS6_A),
    "source_event_ref": f"R8-N06C-{tag}",
    "correction_reason": "文书で証明された歴史名称Aを維持する訂正",
    "correction_event_ref": f"R8-N06EV-{tag}", "terms_version_id": tv6}
s, e = post_protected(corr6)
h.check("R8-N06 registration face: a CORRECTION keeping the "
        "document-proven historical name A is accepted",
        s == 201, f"{s} {e}")
s_p, prep6 = prepare(b6, 2025)
assert s_p == 201, (s_p, prep6)
s_c, closed6 = close(prep6["id"])
h.check("R8-N06 closure face: the year closes with the proven "
        "historical name A on the root row",
        s_c == 200 and closed6["status"] == "CLOSED",
        f"{s_c} {closed6}")
_, body6 = finance.call("GET", f"{G}/book-closures/{prep6['id']}")
disp_n = int(h.sql(
    "SELECT COUNT(*) FROM closure_gap_dispositions WHERE "
    f"branch_id={b6} AND fiscal_year=2025"))
h.check("R8-N06 the three faces passed on the source proof "
        "directly: the closure carries no gap disposition and no "
        "disposition exemption was used anywhere",
        len(body6.get("gaps") or []) == 0 and disp_n == 0,
        f"gaps={body6.get('gaps')} disp={disp_n}")
print(f"stage3r8_book N06: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

h.finish()
