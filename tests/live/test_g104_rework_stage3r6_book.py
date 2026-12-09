"""G1-04 RW-6 Stage 3 R6 sub-batch: S3-R5-01 (gap authorization category
must be the supplement's OWN fact), S3-R5-02 (gap fact identity must
verify against real records, not ref shapes), S3-R5-03 (M21 final three
residuals: historical-name fact-time semantics separated from
inheritance qualification, no dynamic carryover source fallback,
boundary semantics unified across generation / closure / gap
revalidation).

R6-N01..N07 per the R5 signoff adjudication (2026-12-09).  Every
check is written to FAIL on the R5 candidate (2df2d19) for the
residual it targets and to PASS once the residual is closed.  The
R5-N08 / R5-N09 positive controls are retained verbatim in shape.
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
        "gap_reason": "R6検証用", "supplement_plan": "補記予定"})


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
    code = f"R6-B{suffix}-{tag}"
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
    """Rename a party through the product's own API (the party
    master update path), so the rename is a real system fact with
    an audit trail -- the fact-time validity of the party record
    is judged against it."""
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
          f"'MB-{ref}', 'INITIAL_ONBOARDING', 'R6検証用移行', '2024-03-31', "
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
# R6-N01 (S3-R5-01 / R5-01-A): a SUPPLEMENT for an independent
# conclusion-event fact must NOT borrow the same contract's CONTRACT
# gap disposition to obtain historical-year write authorization.
# ===========================================================================
b1 = h.clone_branch("R6N01")
p1 = h.clone_party("R6N01")
c1 = h.clone_contract("R6N01", owner_party_id=p1)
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
s_d, d1_contract = gap(b1, 2025, f"CONTRACT:{c1}")
assert s_d == 201, (s_d, d1_contract)
s_ev, ev1 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c1, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2025-06-01T00:00:00Z", "terms_version_id": tv1})
assert s_ev == 201, (s_ev, ev1)
supp1 = {
    "recorded_branch_id": b1, "recorded_fiscal_year": 2025,
    "origin_branch_id": b1, "origin_fiscal_year": 2025,
    "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
    "corrects_entry_id": None, "management_contract_id": c1,
    "owner_party_id": p1, "statutory_items": dict(ITEMS1),
    "source_event_ref": f"CONCL:{ev1['id']}",
    "correction_reason": "CONTRACT欠落の借用試行",
    "original_fact_date": "2025-06-01", "terms_version_id": tv1}
s, e = post_protected(supp1)
h.check("R6-N01 a SUPPLEMENT for an independent conclusion-event "
        "fact is NOT authorized by the same contract's CONTRACT gap "
        "disposition (categories may not lend authorization)",
        s >= 400, f"{s} {e}")
if s >= 400:
    s_d, d1_concl = gap(b1, 2025, f"CONCL:{ev1['id']}")
    assert s_d == 201, (s_d, d1_concl)
    s, e = post_protected(supp1)
    h.check("R6-N01 the same supplement IS accepted once the gap "
            "disposition for its OWN conclusion-event fact exists",
            s == 201, f"{s} {e}")
print(f"stage3r6_book N01: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R6-N02 (S3-R5-02 / R5-02-A part 1): mark-supplemented on a CONTRACT
# gap must verify the supplement denotes the truly missing INITIAL
# contract fact -- a supplement for another event of the same
# contract never closes it.
# ===========================================================================
b2 = h.clone_branch("R6N02")
p2 = h.clone_party("R6N02")
c2 = h.clone_contract("R6N02", owner_party_id=p2)
h.sql(f"UPDATE management_contracts SET branch_id={b2}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c2}")
add_housing(b2, c2, p2, "2025-04-01", "2")
tv2 = make_terms(c2, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-04-01",
                      "owner_party_id": p2},
                 effective_from="2025-04-01", version=1)
ITEMS2 = dict(FULL, 締結年月日="2025-04-01")
s_p, prep2 = prepare(b2, 2025)
assert s_p == 201, (s_p, prep2)
s_d, d2 = gap(b2, 2025, f"CONTRACT:{c2}")
assert s_d == 201, (s_d, d2)
s_ev, ev2 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c2, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2025-06-01T00:00:00Z", "terms_version_id": tv2})
assert s_ev == 201, (s_ev, ev2)
supp2_event = {
    "recorded_branch_id": b2, "recorded_fiscal_year": 2026,
    "origin_branch_id": b2, "origin_fiscal_year": 2025,
    "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
    "corrects_entry_id": None, "management_contract_id": c2,
    "owner_party_id": p2, "statutory_items": dict(ITEMS2),
    "source_event_ref": f"CONCL:{ev2['id']}",
    "correction_reason": "別イベント事実の補記",
    "original_fact_date": "2025-06-01", "terms_version_id": tv2}
s, e = post_protected(supp2_event)
assert s == 201, (s, e)
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d2['id']}/mark-supplemented",
    {"supplement_entry_id": e["id"]})
h.check("R6-N02 mark-supplemented refuses a supplement row for "
        "ANOTHER event of the same contract as discharge of the "
        "initial CONTRACT gap (contract-id equality is not fact "
        "identity)", s_m >= 400, f"{s_m} {m}")
h.check("R6-N02 the CONTRACT gap remains PENDING_SUPPLEMENT after "
        "the refused mark",
        gap_status(prep2["id"], d2["id"]) == "PENDING_SUPPLEMENT",
        f"{gap_status(prep2['id'], d2['id'])}")
supp2_init = {
    "recorded_branch_id": b2, "recorded_fiscal_year": 2026,
    "origin_branch_id": b2, "origin_fiscal_year": 2025,
    "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
    "corrects_entry_id": None, "management_contract_id": c2,
    "owner_party_id": p2, "statutory_items": dict(ITEMS2),
    "source_event_ref": f"CONTRACT:{c2}",
    "correction_reason": "初期契約事実そのものの補記",
    "original_fact_date": "2025-04-01", "terms_version_id": tv2}
s, e = post_protected(supp2_init)
assert s == 201, (s, e)
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d2['id']}/mark-supplemented",
    {"supplement_entry_id": e["id"]})
h.check("R6-N02 mark-supplemented accepts a supplement that "
        "denotes the initial contract fact itself (its fact date IS "
        "the contract start date)",
        s_m == 200 and m.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {m}")
print(f"stage3r6_book N02: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R6-N03 (S3-R5-02 / R5-02-A part 2): the ENTRY non-lineage fallback
# must verify the ACTUAL source behind a system-shaped ref.  A
# HISTORICAL:MANUAL-* string with no migration record behind it
# grants no fact identity; a ref backed by a real conclusion event
# keeps the fallback lawful.
# ===========================================================================
b3 = h.clone_branch("R6N03")
p3 = h.clone_party("R6N03")
c3 = h.clone_contract("R6N03", owner_party_id=p3)
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c3}")
add_housing(b3, c3, p3, "2025-04-01", "3")
tv3 = make_terms(c3, dict(SNAP_FULL, owner_party_id=p3,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=1)
ITEMS3 = dict(FULL, 締結年月日="2025-05-01")
s_p, prep3 = prepare(b3, 2025)
assert s_p == 201, (s_p, prep3)
row3t = seed_row(b3, 2025, c3, p3, f"HISTORICAL:MANUAL-{tag}",
                 dict(ITEMS3, 報酬の額=99999), terms_id=str(tv3),
                 fact_date="NULL")
s_d, d3 = gap(b3, 2025, f"ENTRY:{row3t}")
assert s_d == 201, (s_d, d3)
supp3_id = seed_row(b3, 2025, c3, p3, f"HISTORICAL:MANUAL-{tag}",
                    dict(ITEMS3), kind="SUPPLEMENT",
                    terms_id=str(tv3), fact_date="NULL")
h.sql(f"UPDATE statutory_book_entries SET recorded_fiscal_year=2026 "
      f"WHERE id={supp3_id}")
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3['id']}/mark-supplemented",
    {"supplement_entry_id": supp3_id})
h.check("R6-N03 mark-supplemented refuses the ENTRY string "
        "fallback when the HISTORICAL: ref has NO real migration "
        "source behind it (shape is not provenance)",
        s_m >= 400, f"{s_m} {m}")
# Positive control: the same fallback stays lawful when the ref is
# backed by a REAL conclusion event of the same contract.
s_ev, ev3 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c3, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv3})
assert s_ev == 201, (s_ev, ev3)
row3c = seed_row(b3, 2025, c3, p3, f"CONCL:{ev3['id']}",
                 dict(ITEMS3, 報酬の額=99999), terms_id=str(tv3),
                 fact_date="NULL")
s_d, d3c = gap(b3, 2025, f"ENTRY:{row3c}")
assert s_d == 201, (s_d, d3c)
supp3c_id = seed_row(b3, 2025, c3, p3, f"CONCL:{ev3['id']}",
                     dict(ITEMS3), kind="SUPPLEMENT",
                     terms_id=str(tv3), fact_date="NULL")
h.sql(f"UPDATE statutory_book_entries SET recorded_fiscal_year=2026 "
      f"WHERE id={supp3c_id}")
s_m, m = finance.call(
    "POST", f"{G}/gap-dispositions/{d3c['id']}/mark-supplemented",
    {"supplement_entry_id": supp3c_id})
h.check("R6-N03 the ENTRY fallback remains lawful when the ref "
        "verifies against a real conclusion event of the same "
        "contract (verified source, not shape)",
        s_m == 200 and m.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {m}")
print(f"stage3r6_book N03: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R6-N04 (S3-R5-03 / R5-M21-01): an ordinary CONCL historical fact --
# no HISTORICAL/MIGRATION inheritance qualification -- is still a
# fact situated in the past: after an entrustor rename, the CURRENT
# party name must not impersonate the historical name, neither at
# closure revalidation nor in a correction of that row.
# ===========================================================================
b4 = h.clone_branch("R6N04")
p4 = h.clone_party("R6N04")
h.sql(f"UPDATE parties SET display_name='R6N04旧名称' WHERE id={p4}")
c4 = h.clone_contract("R6N04", owner_party_id=p4)
h.sql(f"UPDATE management_contracts SET branch_id={b4}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c4}")
add_housing(b4, c4, p4, "2025-04-01", "4")
tv4 = make_terms(c4, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-05-01",
                      "owner_party_id": p4},
                 effective_from="2025-04-01", version=1)
s_ev, ev4 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv4})
assert s_ev == 201, (s_ev, ev4)
ITEMS4_NEW = {"委託者名": "R6N04新名称", "締結年月日": "2025-05-01",
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理", "報酬の額": 50000,
              "特約・参考事項": "特約A"}
row4 = seed_row(b4, 2025, c4, p4, f"CONCL:{ev4['id']}",
                dict(ITEMS4_NEW), terms_id=str(tv4),
                fact_date="'2025-05-01'")
rename_party(p4, "R6N04新名称")
s_p, prep4 = prepare(b4, 2025)
assert s_p == 201, (s_p, prep4)
s_c, closed4 = close(prep4["id"])
h.check("R6-N04 closure is BLOCKED: an ordinary CONCL historical "
        "row claiming the CURRENT (renamed) party name is not "
        "proven as the historical entrustor name (fact-time "
        "semantics do not depend on inheritance qualification)",
        s_c >= 400 and f"ENTRY:{row4}" in str(closed4),
        f"{s_c} {closed4}")
if s_c >= 400:
    s_d, d4 = gap(b4, 2025, f"ENTRY:{row4}")
    assert s_d == 201, (s_d, d4)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d4['id']}/final",
        {"final_disposition_basis": "R6検証: 歴史名称未証明行の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed4 = close(prep4["id"])
    h.check("R6-N04 closure succeeds after the unproven-name row "
            "is discharged through its ENTRY gap",
            s_c == 200 and closed4["status"] == "CLOSED",
            f"{s_c} {closed4}")
# Registration side: a correction of the historical row that keeps
# the name the row itself states is lawful; one that substitutes
# the current party name is not.
b4x = h.clone_branch("R6N04X")
p4x = h.clone_party("R6N04X")
h.sql(f"UPDATE parties SET display_name='R6N04旧名称' WHERE id={p4x}")
c4x = h.clone_contract("R6N04X", owner_party_id=p4x)
h.sql(f"UPDATE management_contracts SET branch_id={b4x}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c4x}")
add_housing(b4x, c4x, p4x, "2025-04-01", "4x")
# R8 fixture alignment (S3-R7-02): the positive half of this case
# rested on the event-record leg (the row records a real CONCL
# event, therefore its stated name is proven), which the R7
# signoff adjudication REJECTED as name proof.  The stated name
# IS the true historical name; the fixture now constructs the
# real proof from the frozen source list -- the bound terms
# document explicitly states owner_name.  Propositions unchanged.
tv4x = make_terms(c4x, {"fee_amount": 50000, "business": "維持管理",
                        "special": "特約A",
                        "conclusion_date": "2025-05-01",
                        "owner_party_id": p4x,
                        "owner_name": "R6N04旧名称"},
                  effective_from="2025-04-01", version=1)
s_ev, ev4x = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4x, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv4x})
assert s_ev == 201, (s_ev, ev4x)
ITEMS4_OLD = dict(ITEMS4_NEW, 委託者名="R6N04旧名称")
row4x = seed_row(b4x, 2025, c4x, p4x, f"CONCL:{ev4x['id']}",
                 dict(ITEMS4_OLD), terms_id=str(tv4x),
                 fact_date="'2025-05-01'")
rename_party(p4x, "R6N04新名称")
corr4_new = {
    "recorded_branch_id": b4x, "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION", "corrects_entry_id": row4x,
    "management_contract_id": c4x, "owner_party_id": p4x,
    "statutory_items": dict(ITEMS4_NEW),
    "source_event_ref": f"R6-N04C1-{tag}",
    "correction_reason": "現在名称への置換試行",
    "correction_event_ref": f"R6-N04EV1-{tag}", "terms_version_id": tv4x}
s, e = post_protected(corr4_new)
h.check("R6-N04 a CORRECTION of the historical CONCL row that "
        "substitutes the CURRENT party name for the historical "
        "name is rejected at registration",
        s >= 400, f"{s} {e}")
corr4_old = dict(corr4_new, statutory_items=dict(ITEMS4_OLD),
                 source_event_ref=f"R6-N04C2-{tag}",
                 correction_event_ref=f"R6-N04EV2-{tag}",
                 correction_reason="歴史名称を維持する訂正")
s, e = post_protected(corr4_old)
h.check("R6-N04 a CORRECTION keeping the name the historical "
        "row itself states is accepted (the lineage record proves "
        "the historical name)",
        s == 201, f"{s} {e}")
print(f"stage3r6_book N04: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R6-N05 (S3-R5-03 / R5-M21-01 second half): with a REAL historical
# name basis (a verified source confirmation of the old name), the
# historical name must NOT be refused merely for differing from the
# current party name.
# ===========================================================================
b5 = h.clone_branch("R6N05")
p5 = h.clone_party("R6N05")
h.sql(f"UPDATE parties SET display_name='R6N05旧名称' WHERE id={p5}")
c5 = h.clone_contract("R6N05", owner_party_id=p5)
h.sql(f"UPDATE management_contracts SET branch_id={b5}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c5}")
add_housing(b5, c5, p5, "2025-04-01", "5")
s_cf, conf = finance.call("POST", f"{G}/book/source-confirmations", {
    "contract_id": c5, "fact": "委託者名", "value": "R6N05旧名称"})
assert s_cf == 201, (s_cf, conf)
tv5 = make_terms(c5, {"fee_amount": 50000, "business": "維持管理",
                      "special": "特約A", "conclusion_date": "2025-05-01",
                      "owner_party_id": p5,
                      "source_confirmation": {
                          "kind": "MANUAL_CONFIRMATION",
                          "ref": conf["confirmation_ref"],
                          "confirmed_by": conf["confirmed_by"],
                          "fact": "委託者名", "value": "R6N05旧名称"}},
                 effective_from="2025-04-01", version=1)
s_ev, ev5 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c5, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv5})
assert s_ev == 201, (s_ev, ev5)
ITEMS5 = {"委託者名": "R6N05旧名称", "締結年月日": "2025-05-01",
          "対象住宅": "帳簿検証住宅 101号室",
          "受託業務内容": "維持管理", "報酬の額": 50000,
          "特約・参考事項": "特約A"}
seed_row(b5, 2025, c5, p5, f"CONCL:{ev5['id']}", dict(ITEMS5),
         terms_id=str(tv5), fact_date="'2025-05-01'")
rename_party(p5, "R6N05新名称")
s_p, prep5 = prepare(b5, 2025)
assert s_p == 201, (s_p, prep5)
s_c, closed5 = close(prep5["id"])
h.check("R6-N05 closure PASSES for the historical name proven by "
        "a verified source confirmation, although it differs from "
        "the current party name (historical basis is verified "
        "first, not pre-refused on mismatch)",
        s_c == 200 and closed5["status"] == "CLOSED",
        f"{s_c} {closed5}")
print(f"stage3r6_book N05: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R6-N06 (S3-R5-03 / R5-M21-02): a carryover row with NO generation
# binding, or with a binding whose target is invalid, must NOT
# dynamically adopt the latest previous-year row as its source.
# Plus the R5-N08 positive control (genuine binding + later
# previous-year append) retained.
# ===========================================================================
HIST_ITEMS = {"委託者名": "帳簿検証委託者",
              "締結年月日": {"value_status": "UNKNOWN"},
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理・清掃", "報酬の額": 50000,
              "特約・参考事項": "NONE_CONFIRMED"}
# (a) No binding at all: a branch-level carryover audit exists (a
# genuine carryover ran for another contract), and a trusted
# previous-year row exists -- the dynamic fallback would adopt it.
b6 = h.clone_branch("R6N06")
p6 = h.clone_party("R6N06")
c6a = h.clone_contract("R6N06A", owner_party_id=p6)
h.sql(f"UPDATE management_contracts SET branch_id={b6}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c6a}")
prev6a = seed_row(b6, 2024, c6a, p6, f"HISTORICAL:R6-N06A-{tag}",
                  dict(HIST_ITEMS), fact_date="'2024-06-01'")
migration_record(prev6a, f"HISTORICAL:R6-N06A-{tag}", HIST_ITEMS)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b6})
assert s_co == 200 and co.get("created_count") == 1, (s_co, co)
c6b = h.clone_contract("R6N06B", owner_party_id=p6)
h.sql(f"UPDATE management_contracts SET branch_id={b6}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c6b}")
prev6b = seed_row(b6, 2024, c6b, p6, f"HISTORICAL:R6-N06B-{tag}",
                  dict(HIST_ITEMS), fact_date="'2024-06-01'")
migration_record(prev6b, f"HISTORICAL:R6-N06B-{tag}", HIST_ITEMS)
row6b = seed_row(b6, 2025, c6b, p6, f"CARRYOVER:{c6b}:2025",
                 dict(HIST_ITEMS), fact_date="'2025-04-01'")
s_p, prep6 = prepare(b6, 2025)
assert s_p == 201, (s_p, prep6)
s_c, closed6 = close(prep6["id"])
h.check("R6-N06a closure is BLOCKED: a carryover row with NO "
        "generation binding does not adopt the latest previous-"
        "year row as its source (no dynamic fallback)",
        s_c >= 400, f"{s_c} {closed6}")
if s_c >= 400:
    s_d, d6e = gap(b6, 2025, f"ENTRY:{row6b}")
    assert s_d == 201, (s_d, d6e)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d6e['id']}/final",
        {"final_disposition_basis": "R6検証: 束縛なき結転行の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_d, d6c = gap(b6, 2025, f"CARRYOVER:{c6b}:2025")
    assert s_d == 201, (s_d, d6c)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d6c['id']}/final",
        {"final_disposition_basis": "R6検証: 出典未証明結転事実の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed6 = close(prep6["id"])
    h.check("R6-N06a closure succeeds once the unbound carryover "
            "row and its fact are discharged through gap "
            "dispositions (safe failure routes to the gap path)",
            s_c == 200 and closed6["status"] == "CLOSED",
            f"{s_c} {closed6}")
# (b) Binding present but its target no longer exists (the bound
# previous-year row was removed); a LATER previous-year row of the
# same contract exists and the dynamic fallback would adopt it.
# (The binding is invalidated by removing its target row, not by
# rewriting the audit record -- the audit chain stays intact.)
b6x = h.clone_branch("R6N06X")
p6x = h.clone_party("R6N06X")
c6x = h.clone_contract("R6N06X", owner_party_id=p6x)
h.sql(f"UPDATE management_contracts SET branch_id={b6x}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c6x}")
prev6x = seed_row(b6x, 2024, c6x, p6x, f"HISTORICAL:R6-N06X-{tag}",
                  dict(HIST_ITEMS), fact_date="'2024-06-01'")
migration_record(prev6x, f"HISTORICAL:R6-N06X-{tag}", HIST_ITEMS)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b6x})
assert s_co == 200 and co.get("created_count") == 1, (s_co, co)
carry6x = co["entries"][0]["id"]
late6x = seed_row(b6x, 2024, c6x, p6x, f"HISTORICAL:R6-N06XL-{tag}",
                  dict(HIST_ITEMS), fact_date="'2024-07-01'")
migration_record(late6x, f"HISTORICAL:R6-N06XL-{tag}", HIST_ITEMS)
h.sql(f"DELETE FROM statutory_book_entries WHERE id={prev6x}")
s_p, prep6x = prepare(b6x, 2025)
assert s_p == 201, (s_p, prep6x)
s_c, closed6x = close(prep6x["id"])
h.check("R6-N06b closure is BLOCKED: a carryover row whose "
        "generation binding target does not exist does not fall "
        "back to the latest previous-year row",
        s_c >= 400, f"{s_c} {closed6x}")
if s_c >= 400:
    s_d, d6xe = gap(b6x, 2025, f"ENTRY:{carry6x}")
    assert s_d == 201, (s_d, d6xe)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d6xe['id']}/final",
        {"final_disposition_basis": "R6検証: 束縛先不存在行の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_d, d6xc = gap(b6x, 2025, f"CARRYOVER:{c6x}:2025")
    assert s_d == 201, (s_d, d6xc)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d6xc['id']}/final",
        {"final_disposition_basis": "R6検証: 出典未証明結転事実の最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed6x = close(prep6x["id"])
    h.check("R6-N06b closure succeeds after the invalid-binding "
            "carryover row is discharged through gap dispositions",
            s_c == 200 and closed6x["status"] == "CLOSED",
            f"{s_c} {closed6x}")
# (c) R5-N08 positive control retained: genuine binding, then a
# later previous-year row is appended -- the source stays bound.
b6c = h.clone_branch("R6N06C")
p6c = h.clone_party("R6N06C")
c6c = h.clone_contract("R6N06C", owner_party_id=p6c)
h.sql(f"UPDATE management_contracts SET branch_id={b6c}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c6c}")
ITEMS6C = {"委託者名": "帳簿検証委託者", "締結年月日": "2024-06-01",
           "対象住宅": "帳簿検証住宅 101号室",
           "受託業務内容": "維持管理", "報酬の額": 50000,
           "特約・参考事項": "特約A"}
row6c = seed_row(b6c, 2024, c6c, p6c, f"HISTORICAL:R6-N06C-{tag}",
                 dict(ITEMS6C), fact_date="'2024-06-01'")
migration_record(row6c, f"HISTORICAL:R6-N06C-{tag}", ITEMS6C)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b6c})
assert s_co == 200 and co.get("created_count") == 1, (s_co, co)
seed_row(b6c, 2024, c6c, p6c, f"R6-N06C-LATE-{tag}",
         dict(ITEMS6C, 対象住宅="帳簿検証住宅 202号室"),
         fact_date="'2024-07-01'")
s_p, prep6c = prepare(b6c, 2025)
assert s_p == 201, (s_p, prep6c)
s_c, closed6c = close(prep6c["id"])
h.check("R6-N06c (R5-N08 control) target-year closure still "
        "passes after a later previous-year row is appended: the "
        "carryover source remains the generation-bound row",
        s_c == 200 and closed6c["status"] == "CLOSED",
        f"{s_c} {closed6c}")
print(f"stage3r6_book N06: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

# ===========================================================================
# R6-N07 (S3-R5-03 / R5-M21-03): when the entrustor at the target-
# year boundary differs from the previous year's name, carryover
# generation, closure revalidation and gap revalidation judge the
# row by the SAME boundary semantics.  Plus the R5-N09 housing
# boundary true chain retained.
# ===========================================================================
b7 = h.clone_branch("R6N07")
p7 = h.clone_party("R6N07")
h.sql(f"UPDATE parties SET display_name='R6N07旧名称' WHERE id={p7}")
c7 = h.clone_contract("R6N07", owner_party_id=p7)
h.sql(f"UPDATE management_contracts SET branch_id={b7}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c7}")
add_housing(b7, c7, p7, "2024-04-01", "7")
ITEMS7 = {"委託者名": "R6N07旧名称", "締結年月日": "2024-06-01",
          "対象住宅": "帳簿検証住宅 101号室",
          "受託業務内容": "維持管理", "報酬の額": 50000,
          "特約・参考事項": "特約A"}
row7 = seed_row(b7, 2024, c7, p7, f"HISTORICAL:R6-N07-{tag}",
                dict(ITEMS7), fact_date="'2024-06-01'")
migration_record(row7, f"HISTORICAL:R6-N07-{tag}", ITEMS7)
# The entrustor is renamed BEFORE the target-year boundary: the
# name effective at the boundary is the new name.
h.sql(f"UPDATE parties SET display_name='R6N07新名称' WHERE id={p7}")
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b7})
h.check("R6-N07 carryover generation succeeds with the boundary "
        "entrustor name (the name effective at the target-year "
        "boundary)",
        s_co == 200 and co.get("created_count") == 1, f"{s_co} {co}")
carry7 = co["entries"][0]["id"] if co.get("entries") else None
s_p, prep7 = prepare(b7, 2025)
assert s_p == 201, (s_p, prep7)
s_c, closed7 = close(prep7["id"])
h.check("R6-N07 closure judges the carried row by the SAME "
        "boundary semantics as generation (the boundary name is "
        "not re-judged as an unproven historical name)",
        s_c == 200 and closed7["status"] == "CLOSED",
        f"{s_c} {closed7}")
s_d, d7 = gap(b7, 2025, f"ENTRY:{carry7}")
h.check("R6-N07 gap revalidation agrees: the boundary-generated "
        "row is complete, so no ENTRY gap may be opened for it",
        s_d >= 400, f"{s_d} {d7}")
# R5-N09 positive control retained: housing boundary true chain.
b7h = h.clone_branch("R6N07H")
p7h = h.clone_party("R6N07H")
c7h = h.clone_contract("R6N07H", owner_party_id=p7h)
h.sql(f"UPDATE management_contracts SET branch_id={b7h}, "
      f"start_date='2024-06-01', end_date=NULL WHERE id={c7h}")
add_housing(b7h, c7h, p7h, "2024-04-01", "7ha", unit="201",
            valid_to="2025-03-31")
add_housing(b7h, c7h, p7h, "2024-04-01", "7hb", unit="202")
ITEMS7H = {"委託者名": "帳簿検証委託者", "締結年月日": "2024-06-01",
           "対象住宅": ["帳簿検証住宅 201号室", "帳簿検証住宅 202号室"],
           "受託業務内容": "維持管理", "報酬の額": 50000,
           "特約・参考事項": "特約A"}
row7h = seed_row(b7h, 2024, c7h, p7h, f"HISTORICAL:R6-N07H-{tag}",
                 dict(ITEMS7H), fact_date="'2024-06-01'")
migration_record(row7h, f"HISTORICAL:R6-N07H-{tag}", ITEMS7H)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b7h})
h.check("R6-N07 (R5-N09 control) carryover generation succeeds "
        "at the target-year boundary (only unit 202 remains)",
        s_co == 200 and co.get("created_count") == 1, f"{s_co} {co}")
s_p, prep7h = prepare(b7h, 2025)
assert s_p == 201, (s_p, prep7h)
s_c, closed7h = close(prep7h["id"])
h.check("R6-N07 (R5-N09 control) closure judges the SAME "
        "boundary housing set as generation",
        s_c == 200 and closed7h["status"] == "CLOSED",
        f"{s_c} {closed7h}")
print(f"stage3r6_book N07: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")

h.finish()
