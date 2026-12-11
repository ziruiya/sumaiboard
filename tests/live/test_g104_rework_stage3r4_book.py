"""G1-04 RW-6 Stage 3 R4 sub-batch A: S3-R3-03 (M21 core: compat
fallback elimination, verifiable source_confirmation, exact housing
set, historical presumption elimination, UNKNOWN provenance chain,
registration/closure as_of equivalence), S3-R3-01 (concretization
correspondence, PREPARED gap binding, recorded-year legality),
S3-R3-02 (event-level CONCL-UNKNOWN identity, event-granularity
branch attribution, coverage identity closure).

Frozen principle (R3 signoff + R4 authorization): absence of an
authoritative source is a GAP, never a pass by shape; a confirmation
proves only the fact it actually binds; carryover never launders an
unproven origin row.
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
               effective_to=None, version=1, created_by=2):
    snap = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snap)}',"
          f"'{effective_from}',{to_sql},{created_by})")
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
        "gap_reason": "R4検証用", "supplement_plan": "補記予定"})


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


def confirm_fact(contract, fact, value, client=manager, **kw):
    payload = {"contract_id": contract, "fact": fact, "value": value}
    payload.update(kw)
    return client.call("POST", f"{G}/book/source-confirmations", payload)


FULL = {"委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
        "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
        "報酬の額": 50000, "特約・参考事項": "特約A"}
SNAP_FULL = {"fee_amount": 50000, "business": "維持管理",
             "special": "特約A", "conclusion_date": "2026-05-01"}

# ===========================================================================
# N05 (S3-R3-03/1): no authoritative source in ANY form -- unbound terms,
# empty snapshot, legacy snapshot (bare fee), owner-only snapshot.
# ===========================================================================
b = h.clone_branch("R4N05")
p = h.clone_party("R4N05")
c = h.clone_contract("R4N05", owner_party_id=p)


def n05_attempt(ref, terms_id_marker):
    payload = {
        "recorded_branch_id": b, "recorded_fiscal_year": 2026,
        "entry_kind": "ORIGINAL", "management_contract_id": c,
        "owner_party_id": p, "statutory_items": dict(FULL),
        "source_event_ref": ref, "original_fact_date": "2026-06-01"}
    if terms_id_marker is not None:
        payload["terms_version_id"] = terms_id_marker
    return post_book(payload)


s, e = n05_attempt(f"R4-N05A-{tag}", None)
h.check("N05 unbound terms: a well-shaped entry with NO bound terms "
        "document is rejected (shape is not completeness)",
        s >= 400, f"{s} {e}")
tv_empty = make_terms(c, {}, version=11)
s, e = n05_attempt(f"R4-N05B-{tag}", tv_empty)
h.check("N05 empty snapshot: bound terms with an EMPTY snapshot proves "
        "no statutory fact and is rejected", s >= 400, f"{s} {e}")
tv_legacy = make_terms(c, {"owner_party_id": p, "fee": 1}, version=12)
s, e = n05_attempt(f"R4-N05C-{tag}", tv_legacy)
h.check("N05 legacy snapshot {owner_party_id, fee:1}: the bare 'fee' "
        "marker proves no fee fact; a 50000 claim is rejected",
        s >= 400, f"{s} {e}")
tv_owneronly = make_terms(c, {"owner_party_id": p}, version=13)
s, e = n05_attempt(f"R4-N05D-{tag}", tv_owneronly)
h.check("N05 owner-only snapshot proves no statutory fact and is "
        "rejected", s >= 400, f"{s} {e}")

# Closure side of the tv_v pattern: a stored row bound to the legacy
# {fee:1} snapshot carrying a 50000 fee claim must NOT pass closure;
# it is discharged only through its ENTRY gap.
b_v = h.clone_branch("R4N05V")
p_v = h.clone_party("R4N05V")
c_v = h.clone_contract("R4N05V", owner_party_id=p_v)
h.sql(f"UPDATE management_contracts SET branch_id={b_v}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c_v}")
tv_v = make_terms(c_v, {"owner_party_id": p_v, "fee": 1},
                  effective_from="2025-04-01", version=1)
s_ev, ev = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c_v, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-01T00:00:00Z", "terms_version_id": tv_v})
assert s_ev == 201, (s_ev, ev)
row_v = seed_row(b_v, 2025, c_v, p_v, f"CONCL:{ev['id']}",
                 dict(FULL, 締結年月日="2025-05-01"),
                 terms_id=str(tv_v), fact_date="'2025-05-01'")
s_p, prep = prepare(b_v, 2025)
s_c, closed = close(prep["id"])
h.check("N05 closure: a row bound to the legacy {fee:1} snapshot does "
        "NOT pass annual closure on shape (the R3 tv_v path is closed)",
        s_c >= 400 and f"ENTRY:{row_v}" in str(closed), f"{s_c} {closed}")
s_d, d = gap(b_v, 2025, f"ENTRY:{row_v}")
assert s_d == 201, (s_d, d)
s_f, fin = finance.call(
    "POST", f"{G}/gap-dispositions/{d['id']}/final",
    {"final_disposition_basis": "R4検証: 無根拠スナップショット行の最終処置"})
assert s_f == 200, (s_f, fin)
s_c, closed = close(prep["id"])
h.check("N05 closure succeeds only after the unproven row is "
        "discharged through its ENTRY gap disposition",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

print(f"stage3r4_book N05: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N06 (S3-R3-03/2): source_confirmation must be a VERIFIABLE binding --
# real authenticated confirmer, specific contract + fact + value,
# traceable evidence; one confirmation never proves another fact.
# ===========================================================================
b6 = h.clone_branch("R4N06")
p6 = h.clone_party("R4N06")
c6 = h.clone_contract("R4N06", owner_party_id=p6)
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R4-B6-{tag}', '帳簿検証住宅', '名古屋市6-6', 'RC', "
      f"'ACTIVE', {b6})")
bld6 = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R4-B6-{tag}'"))
h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
      "owner_party_id, advertised_rent, advertised_common_fee, "
      "management_status, occupancy_status) VALUES "
      f"(1, {bld6}, '101', {p6}, 50000, 5000, 'MANAGED', 'VACANT')")
u6 = int(h.sql(f"SELECT id FROM units WHERE building_id={bld6} "
               "AND unit_number='101'"))
h.sql("INSERT INTO management_contract_units (tenant_id, "
      "management_contract_id, unit_id, valid_from, valid_to) VALUES "
      f"(1, {c6}, {u6}, '2026-04-01', NULL)")
snap6 = {"fee_amount": 50000, "business": "維持管理", "special": "特約A",
         "owner_party_id": p6}  # NOTE: no conclusion_date in the document

# (1) A fabricated confirmation (no real record behind it) proves nothing.
tv_fake = make_terms(c6, dict(snap6, source_confirmation={
    "kind": "MANUAL_CONFIRMATION", "ref": f"CONF-FAKE-{tag}",
    "confirmed_by": 2, "fact": "締結年月日", "value": "2026-05-01"}),
    version=21)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6, "statutory_items": dict(FULL),
    "source_event_ref": f"R4-N06A-{tag}", "terms_version_id": tv_fake,
    "original_fact_date": "2026-06-01"})
h.check("N06 a fabricated source_confirmation {kind, ref, confirmed_by} "
        "with no real confirmation record behind it is rejected",
        s >= 400, f"{s} {e}")

# (2) The confirmation endpoint binds the confirmer to the AUTHENTICATED
# actor: a client-supplied confirmed_by is not honoured.
s_bad, bad = confirm_fact(c6, "締結年月日", "2026-05-01",
                          confirmed_by=999999)
h.check("N06 a confirmation-creation payload carrying a "
        "client-supplied confirmed_by is rejected outright (the "
        "confirmer can only ever be the authenticated actor)",
        s_bad >= 400, f"{s_bad} {bad}")
s_cf, cf = confirm_fact(c6, "締結年月日", "2026-05-01")
h.check("N06 confirmation creation records the authenticated actor "
        "as confirmer", s_cf == 201 and cf.get("confirmed_by") is not None,
        f"{s_cf} {cf}")
conf_ref = cf["confirmation_ref"]
conf_by = cf["confirmed_by"]

# (3) A real confirmation proves exactly the fact+value it binds.
tv_real = make_terms(c6, dict(snap6, source_confirmation={
    "kind": "MANUAL_CONFIRMATION", "ref": conf_ref,
    "confirmed_by": conf_by, "fact": "締結年月日",
    "value": "2026-05-01"}), version=22)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6, "statutory_items": dict(FULL),
    "source_event_ref": f"R4-N06B-{tag}", "terms_version_id": tv_real,
    "original_fact_date": "2026-06-01"})
h.check("N06 a real, traceable confirmation of the conclusion date "
        "proves that date", s == 201, f"{s} {e}")

# (4) The same confirmation must NOT prove a different date value.
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6,
    "statutory_items": dict(FULL, 締結年月日="2026-05-02"),
    "source_event_ref": f"R4-N06C-{tag}", "terms_version_id": tv_real,
    "original_fact_date": "2026-06-01"})
h.check("N06 the same confirmation does NOT prove a different "
        "conclusion date (value binding)", s >= 400, f"{s} {e}")

# (5) The same confirmation must NOT prove another contract's fact.
c6b = h.clone_contract("R4N06B", owner_party_id=p6)
tv_other = make_terms(c6b, dict(snap6, source_confirmation={
    "kind": "MANUAL_CONFIRMATION", "ref": conf_ref,
    "confirmed_by": conf_by, "fact": "締結年月日",
    "value": "2026-05-01"}), version=23)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6b,
    "owner_party_id": p6, "statutory_items": dict(FULL),
    "source_event_ref": f"R4-N06D-{tag}", "terms_version_id": tv_other,
    "original_fact_date": "2026-06-01"})
h.check("N06 a confirmation bound to contract A does NOT prove "
        "contract B's conclusion date (contract binding)",
        s >= 400, f"{s} {e}")

# (6) A confirmer mismatch (real ref, wrong confirmed_by) fails.
tv_who = make_terms(c6, dict(snap6, source_confirmation={
    "kind": "MANUAL_CONFIRMATION", "ref": conf_ref,
    "confirmed_by": 999999, "fact": "締結年月日",
    "value": "2026-05-01"}), version=24)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6, "statutory_items": dict(FULL),
    "source_event_ref": f"R4-N06E-{tag}", "terms_version_id": tv_who,
    "original_fact_date": "2026-06-01"})
h.check("N06 confirmed_by that does not match the real confirmation "
        "record's actor is rejected", s >= 400, f"{s} {e}")

# (7) A date confirmation must NOT prove the fee fact: a document whose
# only extra source is the date confirmation still proves no fee.
snap7 = {"business": "維持管理", "special": "特約A",
         "owner_party_id": p6, "source_confirmation": {
             "kind": "MANUAL_CONFIRMATION", "ref": conf_ref,
             "confirmed_by": conf_by, "fact": "締結年月日",
             "value": "2026-05-01"}}
tv_nofee = make_terms(c6, snap7, version=25)
s, e = post_book({
    "recorded_branch_id": b6, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c6,
    "owner_party_id": p6, "statutory_items": dict(FULL),
    "source_event_ref": f"R4-N06F-{tag}", "terms_version_id": tv_nofee,
    "original_fact_date": "2026-06-01"})
h.check("N06 a conclusion-date confirmation does NOT prove the fee "
        "fact (one confirmation, one fact)", s >= 400, f"{s} {e}")

print(f"stage3r4_book N06: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N07 (S3-R3-03/3): housing identity is an EXACT set correspondence --
# no building-less dict bypass, no substring match, no extra units,
# same number in two buildings needs both records.
# ===========================================================================
b7 = h.clone_branch("R4N07")
p7 = h.clone_party("R4N07")
c7 = h.clone_contract("R4N07", owner_party_id=p7)
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R4-BA-{tag}', '青葉マンション', '名古屋市1-1', 'RC', "
      f"'ACTIVE', {b7})")
bld_a = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R4-BA-{tag}'"))
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R4-BB-{tag}', '若葉マンション', '名古屋市2-2', 'RC', "
      f"'ACTIVE', {b7})")
bld_b = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R4-BB-{tag}'"))


def add_unit7(building, number):
    h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
          "owner_party_id, advertised_rent, advertised_common_fee, "
          "management_status, occupancy_status) VALUES "
          f"(1, {building}, '{number}', {p7}, 50000, 5000, 'MANAGED', "
          "'VACANT')")
    uid = int(h.sql(
        f"SELECT id FROM units WHERE building_id={building} "
        f"AND unit_number='{number}' ORDER BY id DESC LIMIT 1"))
    h.sql("INSERT INTO management_contract_units (tenant_id, "
          "management_contract_id, unit_id, valid_from, valid_to) VALUES "
          f"(1, {c7}, {uid}, '2026-04-01', NULL)")
    return uid


add_unit7(bld_a, "101")
add_unit7(bld_a, "102")
add_unit7(bld_b, "101")
tv7 = make_terms(c7, dict(SNAP_FULL, owner_party_id=p7), version=31)


def housing7(housing, ref):
    return post_book({
        "recorded_branch_id": b7, "recorded_fiscal_year": 2026,
        "entry_kind": "ORIGINAL", "management_contract_id": c7,
        "owner_party_id": p7,
        "statutory_items": dict(FULL, 対象住宅=housing),
        "source_event_ref": ref, "terms_version_id": tv7,
        "original_fact_date": "2026-06-01"})


s, e = housing7([{"unit": "101"}, {"unit": "102"}, {"unit": "101"}],
                f"R4-N07A-{tag}")
h.check("N07 structured housing WITHOUT building identity does not "
        "match by room number alone (bval-is-None bypass closed)",
        s >= 400, f"{s} {e}")
s, e = housing7("青葉マンション 1010号室、青葉マンション 102号室、"
                "若葉マンション 101号室", f"R4-N07B-{tag}")
h.check("N07 unit 1010 does not substring-match unit 101",
        s >= 400, f"{s} {e}")
s, e = housing7("青葉マンション 101号室、青葉マンション 102号室、"
                "若葉マンション 101号室、青葉マンション 999号室",
                f"R4-N07C-{tag}")
h.check("N07 an EXTRA unproven unit (B... 999) makes the recorded set "
        "non-corresponding and is rejected", s >= 400, f"{s} {e}")
s, e = housing7("青葉マンション 101号室、青葉マンション 102号室",
                f"R4-N07D-{tag}")
h.check("N07 same room number in two buildings: recording only "
        "building A's 101 does not cover building B's 101",
        s >= 400, f"{s} {e}")
s, e = housing7([{"building": "青葉マンション", "unit": "101"},
                 {"building": "青葉マンション", "unit": "102"},
                 {"building": "若葉マンション", "unit": "101"}],
                f"R4-N07E-{tag}")
h.check("N07 the exact authoritative set (structured, with building "
        "identity) is accepted", s == 201, f"{s} {e}")
s, e = housing7("青葉マンション 101号室、青葉マンション 102号室、"
                "若葉マンション 101号室", f"R4-N07F-{tag}")
h.check("N07 the exact authoritative set (text form) is accepted",
        s == 201, f"{s} {e}")

print(f"stage3r4_book N07: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N08 (S3-R3-03/5): UNKNOWN historical qualification needs a SPECIFIC
# row-level provenance chain.  A raw unproven origin row must not be
# laundered by carryover; a zero-hash test-style migration record does
# not qualify; a branch/year-level carryover audit does not qualify a
# different row; a real chain (migration record with integrity hash
# stating the row's items -> carryover) does qualify.
# ===========================================================================
HIST_ITEMS = {"委託者名": "帳簿検証委託者",
              "締結年月日": {"value_status": "UNKNOWN"},
              "対象住宅": "帳簿検証住宅 101号室",
              "受託業務内容": "維持管理・清掃", "報酬の額": 50000,
              "特約・参考事項": "NONE_CONFIRMED"}

# (a) Unproven origin row: carryover must skip it, not launder it.
b8 = h.clone_branch("R4N08")
p8 = h.clone_party("R4N08")
c8 = h.clone_contract("R4N08", owner_party_id=p8)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c8}")
seed_row(b8, 2024, c8, p8, f"R4-RAW-{tag}", HIST_ITEMS)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b8})
h.check("N08 carryover does NOT launder an unproven raw origin row "
        "(no provenance chain -> skipped, not carried)",
        s_co == 200 and co.get("created_count") == 0
        and c8 in (co.get("skipped_contract_ids") or []),
        f"{s_co} {co}")


def migration_record(row_id, ref, items, hash_mode="real"):
    payload = {"statutory_items": items, "source_event_ref": ref}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    digest = ("0" * 64 if hash_mode == "zero"
              else hashlib.sha256(raw.encode()).hexdigest())
    h.sql("INSERT INTO migration_batches (tenant_id, batch_code, "
          "migration_kind, source_description, cutoff_date, "
          "first_open_month, status, posted_by, control_totals, "
          "created_by) VALUES (1, "
          f"'MB-{ref}', 'INITIAL_ONBOARDING', 'R4検証用移行', '2024-03-31', "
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


# (b) Zero-hash migration record: NOT a provenance chain.
b8z = h.clone_branch("R4N08Z")
p8z = h.clone_party("R4N08Z")
c8z = h.clone_contract("R4N08Z", owner_party_id=p8z)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c8z}")
row_z = seed_row(b8z, 2024, c8z, p8z, f"HISTORICAL:R4-Z-{tag}",
                 HIST_ITEMS)
migration_record(row_z, f"HISTORICAL:R4-Z-{tag}", HIST_ITEMS,
                 hash_mode="zero")
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b8z})
h.check("N08 a zero-hash test-style migration record does NOT qualify "
        "the origin row for carryover inheritance",
        s_co == 200 and co.get("created_count") == 0,
        f"{s_co} {co}")
s_p, prep = prepare(b8z, 2024)
s_c, closed = close(prep["id"])
h.check("N08 the zero-hash row itself gets no UNKNOWN exception at "
        "closure (ENTRY gap required)",
        s_c >= 400 and f"ENTRY:{row_z}" in str(closed), f"{s_c} {closed}")

# (c) Real chain: integrity-hashed migration record stating the row's
# items -> carryover qualifies -> target-year closure passes.
b8g = h.clone_branch("R4N08G")
p8g = h.clone_party("R4N08G")
c8g = h.clone_contract("R4N08G", owner_party_id=p8g)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c8g}")
row_g = seed_row(b8g, 2024, c8g, p8g, f"HISTORICAL:R4-G-{tag}",
                 HIST_ITEMS)
migration_record(row_g, f"HISTORICAL:R4-G-{tag}", HIST_ITEMS)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b8g})
h.check("N08 a provenance-chained origin row (integrity-hashed "
        "migration record stating its items) IS carried over",
        s_co == 200 and co.get("created_count") == 1, f"{s_co} {co}")
s_p, prep = prepare(b8g, 2025)
s_c, closed = close(prep["id"])
h.check("N08 the genuinely carried row keeps UNKNOWN semantics at "
        "target-year closure (chain: migration -> carryover)",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

# (d) Branch/year-level carryover audit must not qualify a DIFFERENT
# forged row of the same branch x year.
b8f = h.clone_branch("R4N08F")
p8f = h.clone_party("R4N08F")
c8f = h.clone_contract("R4N08F", owner_party_id=p8f)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c8f}")
row_f0 = seed_row(b8f, 2024, c8f, p8f, f"HISTORICAL:R4-F-{tag}",
                  HIST_ITEMS)
migration_record(row_f0, f"HISTORICAL:R4-F-{tag}", HIST_ITEMS)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2025, "branch_id": b8f})
assert s_co == 200 and co.get("created_count") == 1, (s_co, co)
c8f2 = h.clone_contract("R4N08F2", owner_party_id=p8f)
h.sql(f"UPDATE management_contracts SET start_date='2024-06-01', "
      f"end_date=NULL WHERE id={c8f2}")
row_f2 = seed_row(b8f, 2025, c8f2, p8f, f"CARRYOVER:{c8f2}:2025",
                  HIST_ITEMS)
s_p, prep = prepare(b8f, 2025)
s_c, closed = close(prep["id"])
h.check("N08 a forged CARRYOVER row for another contract does NOT "
        "inherit trust from the branch x year carryover audit of a "
        "different contract (row-level chain required)",
        s_c >= 400 and f"ENTRY:{row_f2}" in str(closed), f"{s_c} {closed}")

print(f"stage3r4_book N08: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N09 (S3-R3-03/6, X-4): registration and closure judge the SAME
# immutable fact by the SAME sources and time semantics.  Registration
# uses the FACT date (not today) for the housing set; after
# registration, assignment change + entrustor rename + terms switch
# must not change the closure verdict for that fact.
# ===========================================================================
b9 = h.clone_branch("R4N09")
p9 = h.clone_party("R4N09")
c9 = h.clone_contract("R4N09", owner_party_id=p9)
h.sql(f"UPDATE parties SET display_name='登記時委託者' WHERE id={p9}")
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R4-B9-{tag}', '楓マンション', '名古屋市9-9', 'RC', "
      f"'ACTIVE', {b9})")
bld9 = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R4-B9-{tag}'"))


def add_unit9(number, valid_from, valid_to):
    h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
          "owner_party_id, advertised_rent, advertised_common_fee, "
          "management_status, occupancy_status) VALUES "
          f"(1, {bld9}, '{number}', {p9}, 50000, 5000, 'MANAGED', "
          "'VACANT')")
    uid = int(h.sql(
        f"SELECT id FROM units WHERE building_id={bld9} "
        f"AND unit_number='{number}' ORDER BY id DESC LIMIT 1"))
    to_sql = "NULL" if valid_to is None else f"'{valid_to}'"
    h.sql("INSERT INTO management_contract_units (tenant_id, "
          "management_contract_id, unit_id, valid_from, valid_to) VALUES "
          f"(1, {c9}, {uid}, '{valid_from}', {to_sql})")


add_unit9("101", "2026-04-01", "2026-08-31")   # managed at the fact date
add_unit9("102", "2026-09-01", None)           # managed today (2026-11-30)
tv9 = make_terms(c9, {"owner_party_id": p9, "owner_name": "登記時委託者",
                      "fee_amount": 50000, "business": "維持管理",
                      "special": "特約A",
                      "conclusion_date": "2026-05-01"},
                 "2026-04-01", "2026-08-31", 1)
items9 = {"委託者名": "登記時委託者", "締結年月日": "2026-05-01",
          "対象住宅": "楓マンション 101号室",
          "受託業務内容": "維持管理", "報酬の額": 50000,
          "特約・参考事項": "特約A"}
s_ev, ev9 = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c9, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-05-01T00:00:00Z", "terms_version_id": tv9})
assert s_ev == 201, (s_ev, ev9)
s, e = post_book({
    "recorded_branch_id": b9, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c9,
    "owner_party_id": p9, "statutory_items": items9,
    "source_event_ref": f"CONCL:{ev9['id']}", "terms_version_id": tv9,
    "original_fact_date": "2026-05-01"})
h.check("N09 registration judges the housing set AS OF THE FACT DATE "
        "(unit 101, effective then), not as of today (unit 102)",
        s == 201, f"{s} {e}")
# After registration: the entrustor renames and a new terms version
# takes over.  Closure of FY2026 must still judge the stored fact by
# its own bound sources.
h.sql(f"UPDATE parties SET display_name='変更後委託者' WHERE id={p9}")
make_terms(c9, {"owner_party_id": p9, "owner_name": "変更後委託者",
                "fee_amount": 60000, "business": "維持管理",
                "special": "特約B", "conclusion_date": "2026-05-01"},
           "2026-09-01", None, 2)
# FY2026 has not ended at the frozen clock (2026-11-30), so a full
# close cannot run; the closure-equivalence probe is the ENTRY gap
# check, which revalidates the stored row through the SAME predicate,
# sources and as_of semantics as closure itself: a complete row must
# be refused as a gap fact.
row9 = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='CONCL:{ev9['id']}'"))
s_d, d = gap(b9, 2026, f"ENTRY:{row9}")
h.check("N09 after rename + terms switch + assignment change, the "
        "closure-side revalidation still judges the stored row "
        "COMPLETE (ENTRY gap refused: same fact, same sources, same "
        "time semantics as registration)",
        s_d >= 400, f"{s_d} {d}")
# Reverse control: today's housing set (102) must NOT satisfy a June
# fact at registration either -- the time semantics are symmetric.
s, e = post_book({
    "recorded_branch_id": b9, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c9,
    "owner_party_id": p9,
    "statutory_items": dict(items9, 対象住宅="楓マンション 102号室"),
    "source_event_ref": f"R4-N09B-{tag}", "terms_version_id": tv9,
    "original_fact_date": "2026-05-01"})
h.check("N09 today's housing set (102) does not satisfy a June fact "
        "at registration (fact-date semantics are symmetric)",
        s >= 400, f"{s} {e}")

print(f"stage3r4_book N09: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N01 (S3-R3-01/1): concretizing an UNKNOWN fact date requires proof
# of correspondence with THE target fact itself.  Another event of
# the same contract (INITIAL vs CHANGE) never proves it, even when
# its date equals the claimed date.
# ===========================================================================
b1 = h.clone_branch("R4N01")
p1 = h.clone_party("R4N01")
c1 = h.clone_contract("R4N01", owner_party_id=p1)
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R4-B1-{tag}', '帳簿検証住宅', '名古屋市1-1', 'RC', "
      f"'ACTIVE', {b1})")
bld1 = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R4-B1-{tag}'"))
h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
      "owner_party_id, advertised_rent, advertised_common_fee, "
      "management_status, occupancy_status) VALUES "
      f"(1, {bld1}, '101', {p1}, 50000, 5000, 'MANAGED', 'VACANT')")
u1 = int(h.sql(f"SELECT id FROM units WHERE building_id={bld1} "
               "AND unit_number='101'"))
h.sql("INSERT INTO management_contract_units (tenant_id, "
      "management_contract_id, unit_id, valid_from, valid_to) VALUES "
      f"(1, {c1}, {u1}, '2026-04-01', NULL)")
snap1 = dict(SNAP_FULL, owner_party_id=p1)
del snap1["conclusion_date"]  # the date must be proven by the event
tv1 = make_terms(c1, snap1, effective_from="2026-04-01", version=41)
s_ev, ev_init = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c1, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-05-01T00:00:00Z", "terms_version_id": tv1})
assert s_ev == 201, (s_ev, ev_init)
s_ev, ev_chg = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c1, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2026-06-15T00:00:00Z", "terms_version_id": tv1})
assert s_ev == 201, (s_ev, ev_chg)
# Target fact: the book row OF the CHANGE event, its own fact date
# still unknown (original_fact_date NULL).
s, target = post_book({
    "recorded_branch_id": b1, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c1,
    "owner_party_id": p1,
    "statutory_items": dict(FULL, 締結年月日="2026-06-15"),
    "source_event_ref": f"CONCL:{ev_chg['id']}",
    "terms_version_id": tv1})
assert s == 201, (s, target)
target_id = target["id"]


def concretize(claimed, cite_ref, ref):
    corr = {"recorded_branch_id": b1, "recorded_fiscal_year": 2026,
            "entry_kind": "CORRECTION", "corrects_entry_id": target_id,
            "management_contract_id": c1, "owner_party_id": p1,
            "statutory_items": dict(FULL, 締結年月日=claimed),
            "source_event_ref": ref,
            "correction_reason": "未知事実日の具体化",
            "correction_event_ref": cite_ref,
            "original_fact_date": claimed,
            "terms_version_id": tv1}
    exec1.call("POST", f"{G}/book-entries/confirm", corr)
    return post_book(corr)


s, e = concretize("2026-05-01", f"CONCL:{ev_init['id']}",
                  f"R4-N01A-{tag}")
h.check("N01 citing the INITIAL event does NOT concretize the CHANGE "
        "fact's unknown date, even though the cited date equals the "
        "claimed date (same contract + same date != same fact)",
        s >= 400, f"{s} {e}")
s, e = concretize("2026-06-15", f"CONCL:{ev_chg['id']}",
                  f"R4-N01B-{tag}")
h.check("N01 the target fact's OWN bound event proves its date: "
        "concretization to the CHANGE event's date is accepted",
        s == 201 and e.get("original_fact_date") == "2026-06-15",
        f"{s} {e}")

print(f"stage3r4_book N01: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N02 (S3-R3-01/2): PREPARED alone is not a lawful gap window -- an
# ended-year CORRECTION/SUPPLEMENT must bind to an ACTUAL gap
# disposition for that branch x year.  Explicit future/other recorded
# years are rejected; omitting recorded_fiscal_year derives the
# current open year.
# ===========================================================================
b2 = h.clone_branch("R4N02")
p2 = h.clone_party("R4N02")
c2 = h.clone_contract("R4N02", owner_party_id=p2)
h.sql("INSERT INTO buildings (tenant_id, building_code, building_name, "
      "address, building_type, status, branch_id) VALUES "
      f"(1, 'R4-B2-{tag}', '帳簿検証住宅', '名古屋市2-2', 'RC', "
      f"'ACTIVE', {b2})")
bld2 = int(h.sql(f"SELECT id FROM buildings WHERE building_code='R4-B2-{tag}'"))
h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
      "owner_party_id, advertised_rent, advertised_common_fee, "
      "management_status, occupancy_status) VALUES "
      f"(1, {bld2}, '101', {p2}, 50000, 5000, 'MANAGED', 'VACANT')")
u2 = int(h.sql(f"SELECT id FROM units WHERE building_id={bld2} "
               "AND unit_number='101'"))
h.sql("INSERT INTO management_contract_units (tenant_id, "
      "management_contract_id, unit_id, valid_from, valid_to) VALUES "
      f"(1, {c2}, {u2}, '2025-04-01', NULL)")
tv2 = make_terms(c2, dict(SNAP_FULL, owner_party_id=p2,
                          conclusion_date="2025-05-01"),
                 effective_from="2025-04-01", version=42)
row2 = seed_row(b2, 2025, c2, p2, f"R4-N02-TGT-{tag}",
                dict(FULL, 締結年月日="2025-05-01", 報酬の額=99999),
                terms_id=str(tv2), fact_date="'2025-06-01'")
s_p, prep = prepare(b2, 2025)
assert s_p == 201, (s_p, prep)
corr2 = {"recorded_branch_id": b2, "recorded_fiscal_year": 2025,
         "entry_kind": "CORRECTION", "corrects_entry_id": row2,
         "management_contract_id": c2, "owner_party_id": p2,
         "statutory_items": dict(FULL, 締結年月日="2025-05-01"),
         "source_event_ref": f"R4-N02C-{tag}",
         "correction_reason": "PREPARED窓口の悪用試行",
         "correction_event_ref": f"R4-N02EV-{tag}",
         "terms_version_id": tv2}
exec1.call("POST", f"{G}/book-entries/confirm", corr2)
s, e = post_book(corr2)
h.check("N02 PREPARED status alone does NOT authorize an ended-year "
        "correction with no actual gap disposition behind it",
        s >= 400, f"{s} {e}")
s_d, d = gap(b2, 2025, f"ENTRY:{row2}")
assert s_d == 201, (s_d, d)
exec1.call("POST", f"{G}/book-entries/confirm", corr2)
s, e = post_book(corr2)
h.check("N02 the same correction IS accepted inside the PREPARED "
        "window once an actual ENTRY gap disposition exists for the "
        "target fact", s == 201, f"{s} {e}")
# Future recorded year and non-current other year.
supp_f = {"recorded_branch_id": b2, "recorded_fiscal_year": 2027,
          "origin_branch_id": b2, "origin_fiscal_year": 2025,
          "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
          "corrects_entry_id": None, "management_contract_id": c2,
          "owner_party_id": p2,
          "statutory_items": dict(FULL, 締結年月日="2025-05-01"),
          "source_event_ref": f"R4-N02F-{tag}",
          "correction_reason": "未来年度への記録試行",
          "original_fact_date": "2025-08-01",
          "terms_version_id": tv2}
exec1.call("POST", f"{G}/book-entries/confirm", supp_f)
s, e = post_book(supp_f)
h.check("N02 a SUPPLEMENT explicitly recorded into the FUTURE fiscal "
        "year 2027 is rejected", s >= 400, f"{s} {e}")
supp_o = dict(supp_f, recorded_fiscal_year=2024,
              source_event_ref=f"R4-N02O-{tag}")
exec1.call("POST", f"{G}/book-entries/confirm", supp_o)
s, e = post_book(supp_o)
h.check("N02 a SUPPLEMENT explicitly recorded into another (ended, "
        "non-PREPARED) fiscal year 2024 is rejected",
        s >= 400, f"{s} {e}")
# Omitted recorded_fiscal_year derives the current open year (2026).
supp_d = {"origin_branch_id": b2, "origin_fiscal_year": 2025,
          "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
          "corrects_entry_id": None, "management_contract_id": c2,
          "owner_party_id": p2,
          "statutory_items": dict(FULL, 締結年月日="2025-05-01"),
          "source_event_ref": f"R4-N02D-{tag}",
          "correction_reason": "記録年度省略の派生確認",
          "original_fact_date": "2025-08-01",
          "terms_version_id": tv2}
exec1.call("POST", f"{G}/book-entries/confirm", supp_d)
s, e = post_book(supp_d)
h.check("N02 omitting recorded_fiscal_year derives the current open "
        "fiscal year (2026) for a SUPPLEMENT",
        s == 201 and e.get("recorded_fiscal_year") == 2026, f"{s} {e}")

print(f"stage3r4_book N02: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N03 (S3-R3-02/1): two independent UNKNOWN-date events of one contract
# carry EVENT-LEVEL identities -- each is disposed independently; one
# disposition never discharges the other; a later unknown event is
# not covered by an earlier disposition.
# (fact_at is NOT NULL in the current schema; the column is relaxed
# INSIDE THIS SUITE ONLY to simulate the legacy store, per the A-2
# evidence-form ruling, and restored in the finally block.)
# ===========================================================================
b3 = h.clone_branch("R4N03")
p3 = h.clone_party("R4N03")
c3 = h.clone_contract("R4N03", owner_party_id=p3)
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c3}")
ev3 = []
try:
    # PATCH-04-09 (G1-05 B1): fact_at is nullable by design and an
    # unknown-date event takes the UNKNOWN form (both values NULL).
    for kind in ("INITIAL", "CHANGE"):
        h.sql("INSERT INTO conclusion_events (tenant_id, contract_id, "
              "event_kind, fact_at, fact_date, fact_precision, source, "
              "recorded_by) "
              f"VALUES (1, {c3}, '{kind}', NULL, NULL, 'UNKNOWN', "
              "'MANUAL', 2)")
        ev3.append(int(h.sql(
            f"SELECT id FROM conclusion_events WHERE contract_id={c3} "
            "AND fact_at IS NULL ORDER BY id DESC LIMIT 1")))
    ev3 = sorted(set(ev3))
    assert len(ev3) == 2, ev3
    s_p, prep = prepare(b3, 2025)
    s_c, closed = close(prep["id"])
    h.check("N03 two unknown-date events surface as two INDEPENDENT "
            "event-level pending facts (CONCL-UNKNOWN:<contract>:<event>)",
            s_c >= 400
            and f"CONCL-UNKNOWN:{c3}:{ev3[0]}" in str(closed)
            and f"CONCL-UNKNOWN:{c3}:{ev3[1]}" in str(closed),
            f"{s_c} {closed}")
    s_d, d = gap(b3, 2025, f"CONCL-UNKNOWN:{c3}:{ev3[0]}")
    assert s_d == 201, (s_d, d)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d['id']}/final",
        {"final_disposition_basis": "R4検証: 片方の未知イベントのみ最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed = close(prep["id"])
    h.check("N03 disposing ONE unknown event does NOT discharge the "
            "other (closure still blocked by the second event's fact)",
            s_c >= 400
            and f"CONCL-UNKNOWN:{c3}:{ev3[1]}" in str(closed)
            and f"CONCL-UNKNOWN:{c3}:{ev3[0]}" not in str(closed),
            f"{s_c} {closed}")
    s_d, d = gap(b3, 2025, f"CONCL-UNKNOWN:{c3}:{ev3[1]}")
    assert s_d == 201, (s_d, d)
    s_f, fin = finance.call(
        "POST", f"{G}/gap-dispositions/{d['id']}/final",
        {"final_disposition_basis": "R4検証: 第二未知イベントの最終処置"})
    assert s_f == 200, (s_f, fin)
    s_c, closed = close(prep["id"])
    h.check("N03 closure succeeds once BOTH independent unknown events "
            "are disposed", s_c == 200 and closed["status"] == "CLOSED",
            f"{s_c} {closed}")
finally:
    for eid in ev3:
        h.sql(f"DELETE FROM conclusion_events WHERE id={eid}")
    # PATCH-04-09: fact_at stays nullable by design; nothing to
    # restore beyond removing the fixture rows above.

print(f"stage3r4_book N03: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# N04 (S3-R3-02/2): branch attribution is proven at EVENT granularity.
# A contract managing branch-A units in Apr-Aug and branch-B units
# in Sep-Mar has its May event expected ONLY in A and its October
# event ONLY in B.
# ===========================================================================
bA = h.clone_branch("R4N04A")
bB = h.clone_branch("R4N04B")
p4 = h.clone_party("R4N04")
c4 = h.clone_contract("R4N04", owner_party_id=p4)
h.sql(f"UPDATE management_contracts SET branch_id={bA}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c4}")
for bld_branch, code, name, number, vf, vt in (
        (bA, "R4-B4A", "葵マンション", "301", "2025-04-01", "2025-08-31"),
        (bB, "R4-B4B", "葵マンション", "302", "2025-09-01", None)):
    h.sql("INSERT INTO buildings (tenant_id, building_code, "
          "building_name, address, building_type, status, branch_id) "
          f"VALUES (1, '{code}-{tag}', '{name}', '名古屋市4-4', 'RC', "
          f"'ACTIVE', {bld_branch})")
    bld = int(h.sql(
        f"SELECT id FROM buildings WHERE building_code='{code}-{tag}'"))
    h.sql("INSERT INTO units (tenant_id, building_id, unit_number, "
          "owner_party_id, advertised_rent, advertised_common_fee, "
          "management_status, occupancy_status) VALUES "
          f"(1, {bld}, '{number}', {p4}, 50000, 5000, 'MANAGED', "
          "'VACANT')")
    uid = int(h.sql(f"SELECT id FROM units WHERE building_id={bld} "
                    f"AND unit_number='{number}'"))
    to_sql = "NULL" if vt is None else f"'{vt}'"
    h.sql("INSERT INTO management_contract_units (tenant_id, "
          "management_contract_id, unit_id, valid_from, valid_to) "
          f"VALUES (1, {c4}, {uid}, '{vf}', {to_sql})")
s_ev, ev_may = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2025-05-10T00:00:00Z"})
assert s_ev == 201, (s_ev, ev_may)
s_ev, ev_oct = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c4, "event_kind": "CHANGE", "source": "MANUAL",
    "fact_at": "2025-10-10T00:00:00Z"})
assert s_ev == 201, (s_ev, ev_oct)
s_p, prepA = prepare(bA, 2025)
s_c, closedA = close(prepA["id"])
h.check("N04 branch A expects the May event but NOT the October "
        "event (event-granularity attribution)",
        s_c >= 400 and f"CONCL:{ev_may['id']}" in str(closedA)
        and f"CONCL:{ev_oct['id']}" not in str(closedA),
        f"{s_c} {closedA}")
s_p, prepB = prepare(bB, 2025)
s_c, closedB = close(prepB["id"])
h.check("N04 branch B expects the October event but NOT the May "
        "event (an event is never attributed to two branches)",
        s_c >= 400 and f"CONCL:{ev_oct['id']}" in str(closedB)
        and f"CONCL:{ev_may['id']}" not in str(closedB),
        f"{s_c} {closedB}")

print(f"stage3r4_book N04: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")

# ===========================================================================
# S3-R3-02/3: coverage identity closure -- a CONTRACT:<cid> fact is
# NOT discharged by an arbitrary ORIGINAL/CHANGE row of the contract;
# the row must denote the contract's initial fact (fact date equal
# to the contract start, or bound to its conclusion event).
# ===========================================================================
b5 = h.clone_branch("R4COV")
p5 = h.clone_party("R4COV")
c5 = h.clone_contract("R4COV", owner_party_id=p5)
h.sql(f"UPDATE management_contracts SET branch_id={b5}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c5}")
seed_row(b5, 2025, c5, p5, f"R4-COV-WRONG-{tag}",
         dict(FULL, 締結年月日="2025-05-01"),
         fact_date="'2025-12-01'")  # a row, but not the initial fact
s_p, prep = prepare(b5, 2025)
s_c, closed = close(prep["id"])
h.check("S3-R3-02 CONTRACT:<cid> is NOT covered by an arbitrary "
        "ORIGINAL row of the same contract whose fact date is not "
        "the contract's initial fact",
        s_c >= 400 and f"CONTRACT:{c5}" in str(closed), f"{s_c} {closed}")
seed_row(b5, 2025, c5, p5, f"R4-COV-RIGHT-{tag}",
         dict(FULL, 締結年月日="2025-05-01"),
         fact_date="'2025-06-01'")  # the initial fact itself
s_c, closed = close(prep["id"])
h.check("S3-R3-02 CONTRACT:<cid> IS covered once a row denoting "
        "the contract's initial fact (start-date fact) exists "
        "(closure then only waits on that row's own completeness "
        "disposition, not on the CONTRACT fact)",
        f"CONTRACT:{c5}" not in str(closed), f"{s_c} {closed}")

print(f"stage3r4_book: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} "
      f"{h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
