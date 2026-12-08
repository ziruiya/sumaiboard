"""G1-04 RW-6 Stage 3 sub-batch C: STAGE0-M21 registration-side predicates.

Six statutory items are validated independently at registration
(M21-D2/D3/D4): missing key / null / empty or blank string / empty
array or object = MISSING; explicit UNKNOWN is a distinct state that
only the conclusion date may carry, and only on the historical
inheritance path; a lawful zero fee is SET; an explicit confirmation
of no special terms is a valid fact.
"""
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

FULL = {
    "委託者名": "帳簿検証委託者",
    "締結年月日": "2026-05-01",
    "対象住宅": "検証住宅 101号室",
    "受託業務内容": "維持管理・清掃",
    "報酬の額": 50000,
    "特約・参考事項": "NONE_CONFIRMED",
}
FIELDS = list(FULL.keys())


def ensure_fys():
    _, fys = finance.call("GET", f"{G}/fiscal-years")
    have = {int(f["fiscal_year"]) for f in fys}
    for num, start, end in ((2026, "2026-04-01", "2027-03-31"),
                            (2027, "2027-04-01", "2028-03-31")):
        if num not in have:
            s, b = manager.call("POST", f"{G}/fiscal-years", {
                "fiscal_year": num, "start_date": start, "end_date": end})
            assert s == 201, (s, b)


ensure_fys()

b = h.clone_branch("S3C21")
p = h.clone_party("S3C21")
c = h.clone_contract("S3C21", owner_party_id=p)


def _make_terms_c21(snapshot, version):
    snap = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{c},{version},'{h.sql_escape(snap)}',"
          f"'2026-04-01',NULL,2)")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={c} "
        f"AND terms_version={version}"))


# R4 fixture alignment (disclosed): entries bind a real terms
# document stating the six facts of FULL (no-source shape pass was
# eliminated by the R3 signoff, N05).
TV_FULL_C21 = _make_terms_c21(
    {"owner_party_id": p, "fee_amount": 50000,
     "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
     "conclusion_date": "2026-05-01",
     "housing": [{"building": "検証住宅", "unit": "101"}]}, 81)
TV_ZERO_C21 = _make_terms_c21(
    {"owner_party_id": p, "fee_amount": 0,
     "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
     "conclusion_date": "2026-05-01",
     "housing": [{"building": "検証住宅", "unit": "101"}]}, 82)


def attempt(items, ref, **kw):
    payload = {"recorded_branch_id": b, "recorded_fiscal_year": 2026,
               "entry_kind": "ORIGINAL", "management_contract_id": c,
               "owner_party_id": p, "statutory_items": items,
               "source_event_ref": ref, "terms_version_id": TV_FULL_C21}
    payload.update(kw)
    return finance.call("POST", f"{G}/book-entries", payload)


s, e = attempt(dict(FULL), f"S3C21-OK-{tag}")
h.check("S3C-M21 complete six-item entry is accepted",
        s == 201, f"{s} {e}")

for field in FIELDS:
    items = dict(FULL)
    del items[field]
    s, e = attempt(items, f"S3C21-MISS-{tag}-{abs(hash(field)) % 99999}")
    h.check(f"S3C-M21 missing key rejected: {field}", s >= 400, f"{s} {e}")

for field, bad in (("委託者名", ""), ("委託者名", "   "), ("対象住宅", None),
                   ("受託業務内容", []), ("報酬の額", ""), ("特約・参考事項", {})):
    items = dict(FULL)
    items[field] = bad
    s, e = attempt(items, f"S3C21-BAD-{tag}-{abs(hash((field, str(bad)))) % 99999}")
    h.check(f"S3C-M21 empty/null/blank value rejected: {field}={bad!r}",
            s >= 400, f"{s} {e}")

# UNKNOWN handling per field.
for field in FIELDS:
    items = dict(FULL)
    items[field] = {"value_status": "UNKNOWN"}
    s, e = attempt(items, f"S3C21-UNK-{tag}-{abs(hash(field)) % 99999}")
    h.check(f"S3C-M21 UNKNOWN does not qualify an ordinary entry: {field}",
            s >= 400, f"{s} {e}")

# CORRECTED CRITERION (S3-R1-11, disclosed): a caller-chosen HISTORICAL:
# prefix on the ordinary registration path must NOT obtain the UNKNOWN
# conclusion-date exception; the exception belongs only to the genuine
# historical-inheritance context. This case previously expected 201 and
# is corrected to the rejection side.
items = dict(FULL)
items["締結年月日"] = {"value_status": "UNKNOWN"}
s, e = attempt(items, f"HISTORICAL:S3C21-{tag}")
h.check("S3C-M21 a caller-chosen HISTORICAL: prefix does not obtain the UNKNOWN conclusion-date exception",
        s >= 400, f"{s} {e}")
s, e = attempt(items, f"S3C21-NOTHIST-{tag}")
h.check("S3C-M21 UNKNOWN conclusion date on a non-historical path is rejected",
        s >= 400, f"{s} {e}")

# Lawful zero fee is a SET fact, not a missing amount.
items = dict(FULL)
items["報酬の額"] = 0
s, e = attempt(items, f"S3C21-ZERO-{tag}",
               terms_version_id=TV_ZERO_C21)
h.check("S3C-M21 zero fee is accepted as a lawful fact",
        s == 201, f"{s} {e}")

# Explicit confirmation of no special terms, structured form.
items = dict(FULL)
items["特約・参考事項"] = {"confirmed_none": True}
s, e = attempt(items, f"S3C21-NONE-{tag}")
h.check("S3C-M21 structured confirmation of no special terms is accepted",
        s == 201, f"{s} {e}")

# A single-item JSON (the pre-M21 shape) no longer qualifies.
s, e = attempt({"fee": "5%"}, f"S3C21-LEGACYSHAPE-{tag}")
h.check("S3C-M21 single-item JSON does not qualify as a statutory entry",
        s >= 400, f"{s} {e}")

# Structured housing identification is accepted; an unrelated object is not.
items = dict(FULL)
items["対象住宅"] = {"building_name": "検証住宅", "unit_number": "101"}
s, e = attempt(items, f"S3C21-HOUSE-{tag}")
h.check("S3C-M21 structured housing identification is accepted",
        s == 201, f"{s} {e}")
items = dict(FULL)
items["対象住宅"] = {"unrelated": "x"}
s, e = attempt(items, f"S3C21-HOUSEBAD-{tag}")
h.check("S3C-M21 an object that does not identify the housing is rejected",
        s >= 400, f"{s} {e}")

print(f"stage3c_m21: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
