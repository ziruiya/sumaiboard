"""G1-04 RW-6 Stage 3 R2 sub-batch C: S3-R1-11 (STAGE0-M21 gate) -- the six
statutory predicates perform real source-consistency checks against the
actual contract / terms version / entrustor / housing facts; forged
historical prefixes on the ordinary registration path no longer obtain
the conclusion-date UNKNOWN exception; the exception survives only on
the genuine historical-inheritance path (stored historical facts at
closure revalidation).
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
    for num, start, end in ((2025, "2025-04-01", "2026-03-31"),
                            (2026, "2026-04-01", "2027-03-31"),
                            (2027, "2027-04-01", "2028-03-31")):
        if num not in have:
            s, b = manager.call("POST", f"{G}/fiscal-years", {
                "fiscal_year": num, "start_date": start, "end_date": end})
            assert s == 201, (s, b)


ensure_fys()

b = h.clone_branch("R2M21")
p = h.clone_party("R2M21")
c = h.clone_contract("R2M21", owner_party_id=p)
owner_name = h.sql(f"SELECT display_name FROM parties WHERE id={p}")


def make_terms(contract, snapshot, effective_from="2026-04-01",
               effective_to=None, version=1):
    # R4 fixture alignment (disclosed): the formal document states the
    # managed housing -- an authoritative housing source (A-3).
    snapshot = dict(snapshot)
    snapshot.setdefault(
        "housing", [{"building": "帳簿検証住宅", "unit": "101"}])
    snap = json.dumps(snapshot, sort_keys=True)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snap)}',"
          f"'{effective_from}',{to_sql})")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


tv = make_terms(c, {"owner_party_id": p, "fee_amount": 50000,
                    "business": "維持管理", "special": "特約A",
                    "conclusion_date": "2026-05-01"})
BASE = {"委託者名": owner_name, "締結年月日": "2026-05-01",
        "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
        "報酬の額": 50000, "特約・参考事項": "特約A"}


def attempt(items, ref, **kw):
    payload = {"recorded_branch_id": b, "recorded_fiscal_year": 2026,
               "entry_kind": "ORIGINAL", "management_contract_id": c,
               "owner_party_id": p, "statutory_items": items,
               "source_event_ref": ref, "terms_version_id": tv,
               "original_fact_date": "2026-06-01"}
    payload.update(kw)
    return finance.call("POST", f"{G}/book-entries", payload)


s, e = attempt(dict(BASE), f"R2M21-OK-{tag}")
h.check("S3-R1-11 entry fully consistent with authoritative sources is accepted",
        s == 201, f"{s} {e}")

cases = [
    ("entrustor name not matching the actual entrustor",
     dict(BASE, 委託者名="別人委託者")),
    ("fee not matching the terms fee fact",
     dict(BASE, 報酬の額=99999)),
    ("fee as unstructured unknown string",
     dict(BASE, 報酬の額="不明")),
    ("zero fee contradicting a positive fee fact",
     dict(BASE, 報酬の額=0)),
    ("housing as a list of nulls",
     dict(BASE, 対象住宅=[None])),
    ("housing as an unrelated object",
     dict(BASE, 対象住宅={"unrelated": True})),
    ("business content as an unrelated object",
     dict(BASE, 受託業務内容={"unrelated": True})),
    ("business content as a list of nulls",
     dict(BASE, 受託業務内容=[None])),
    ("no-special-terms claim contradicting the terms special fact",
     dict(BASE, 特約・参考事項="NONE_CONFIRMED")),
    ("special terms not matching the terms special fact",
     dict(BASE, 特約・参考事項="特約B")),
]
for i, (label, items) in enumerate(cases):
    s, e = attempt(items, f"R2M21-BAD{i}-{tag}")
    h.check(f"S3-R1-11 rejected: {label}", s >= 400, f"{s} {e}")

# Zero fee is a fact when the authoritative fee fact is zero.
c0 = h.clone_contract("R2M21Z", owner_party_id=p)
tv0 = make_terms(c0, {"owner_party_id": p, "fee_amount": 0,
                      "business": "維持管理・清掃",
                      "special": "NONE_CONFIRMED",
                      "conclusion_date": "2026-05-01"}, version=1)
s, e = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c0,
    "owner_party_id": p,
    "statutory_items": dict(BASE, 報酬の額=0, 特約・参考事項="NONE_CONFIRMED",
                            受託業務内容="維持管理・清掃"),
    "source_event_ref": f"R2M21-ZERO-{tag}", "terms_version_id": tv0,
    "original_fact_date": "2026-06-01"})
h.check("S3-R1-11 zero fee is accepted when the authoritative fee fact is zero",
        s == 201, f"{s} {e}")

# A lawful confirmation of no special terms is accepted when the terms
# carry no special-terms fact.
c1 = h.clone_contract("R2M21N", owner_party_id=p)
tv1 = make_terms(c1, {"owner_party_id": p, "fee_amount": 50000,
                      "business": "維持管理",
                      "special": "NONE_CONFIRMED",
                      "conclusion_date": "2026-05-01"}, version=1)
s, e = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c1,
    "owner_party_id": p,
    "statutory_items": dict(BASE, 特約・参考事項={"confirmed_none": True}),
    "source_event_ref": f"R2M21-NONE-{tag}", "terms_version_id": tv1,
    "original_fact_date": "2026-06-01"})
h.check("S3-R1-11 lawful no-special-terms confirmation is accepted when the "
        "bound document explicitly confirms none (corrected criterion: a "
        "missing special field is not a none source)", s == 201, f"{s} {e}")

# Forged historical prefixes on the ordinary path obtain no UNKNOWN
# exception for the conclusion date.
for prefix in ("HISTORICAL:", "CARRYOVER:", "MIGRATION:"):
    items = dict(BASE)
    items["締結年月日"] = {"value_status": "UNKNOWN"}
    s, e = attempt(items, f"{prefix}R2M21-FORGE-{tag}",
                   terms_version_id=None, original_fact_date=None)
    h.check(f"S3-R1-11 forged {prefix} prefix on the ordinary path does not "
            "obtain the UNKNOWN conclusion-date exception",
            s >= 400, f"{s} {e}")

# Genuine historical inheritance: a stored historical fact whose
# conclusion date is not obtainable keeps UNKNOWN semantics and is not
# treated as incomplete at closure revalidation.
bh = h.clone_branch("R2M21H")
ph = h.clone_party("R2M21H")
ch = h.clone_contract("R2M21H", owner_party_id=ph)
hist_items = {"委託者名": owner_name, "締結年月日": {"value_status": "UNKNOWN"},
              "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理・清掃",
              "報酬の額": 50000, "特約・参考事項": "NONE_CONFIRMED"}
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {bh}, 2025, {bh}, 2025, 'ORIGINAL', {ch}, {ph}, "
    f"'{h.sql_escape(json.dumps(hist_items, ensure_ascii=False))}', "
    f"'HISTORICAL:R2M21H-{tag}', 3)")
s_p, prep = finance.call("POST", f"{G}/book-closures/prepare",
                         {"branch_id": bh, "fiscal_year": 2025})
# CORRECTED CRITERION (S3-R2-03, disclosed): a bare SQL-inserted row
# carrying a HISTORICAL: prefix is NOT a trusted historical fact --
# the prefix alone proves nothing at closure either.  Closure must
# treat the row as incomplete until a traceable takeover record
# (migration registry: POSTED batch + POSTED item targeting this
# entry) proves its historical qualification.
s_c, closed = exec1.call("POST", f"{G}/book-closures/{prep['id']}/close", {})
h.check("S3-R2-03 prefix-only historical row is NOT trusted at closure "
        "revalidation (no provenance record)",
        s_c >= 400, f"{s_c} {closed}")
hist_entry_id = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='HISTORICAL:R2M21H-{tag}'"))
h.sql(
    "INSERT INTO migration_batches (tenant_id, batch_code, migration_kind, "
    "source_description, cutoff_date, first_open_month, status, "
    "control_totals, created_by, posted_by) VALUES "
    f"(1, 'MB-R3A-{tag}', 'INITIAL_ONBOARDING', 'R3A historical takeover', "
    "'2025-03-31', '2025-04-01', 'POSTED', '{}', 3, 3)")
batch_id = int(h.sql(
    f"SELECT id FROM migration_batches WHERE batch_code='MB-R3A-{tag}'"))
# R4 criterion correction (disclosed): the R3 signoff (R3-03-E, A-1
# third group) rejected the all-zero-hash migration record as proof
# of a real inheritance chain.  The takeover record now carries a
# real integrity hash over a source payload that states the row's
# statutory items -- the same genuine-record intent, in genuine form.
_payload = json.dumps(
    {"statutory_items": hist_items, "source_event_ref":
     f"HISTORICAL:R2M21H-{tag}"}, sort_keys=True, ensure_ascii=False)
_real_hash = hashlib.sha256(_payload.encode()).hexdigest()
h.sql(
    "INSERT INTO migration_batch_items (tenant_id, batch_id, source_system, "
    "source_namespace, source_record_key, source_identity_key, "
    "object_category, source_payload_hash, source_payload, "
    "target_entity_type, "
    "target_entity_id, source_amount, result, item_role, created_by) VALUES "
    f"(1, {batch_id}, 'LEGACY_BOOK', 'statutory_book', 'R2M21H-{tag}', "
    f"'statutory_book_entries:{hist_entry_id}', 'BOOK_ENTRY', "
    f"'{_real_hash}', '{h.sql_escape(_payload)}', "
    f"'statutory_book_entries', {hist_entry_id}, 0, "
    "'POSTED', 'ROOT', 3)")
s_c, closed = exec1.call("POST", f"{G}/book-closures/{prep['id']}/close", {})
h.check("S3-R1-11 genuine historical fact (proven by a POSTED migration "
        "takeover record) keeps UNKNOWN conclusion-date semantics at "
        "closure revalidation (not treated as incomplete)",
        s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

print(f"stage3r2_m21: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
