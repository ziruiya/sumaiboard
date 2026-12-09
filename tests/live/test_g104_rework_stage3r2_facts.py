"""G1-04 RW-6 Stage 3 R2 sub-batch C: S3-R1-01 (fact identity / attribution
correction expression / fact-date identity) and S3-R1-03 (gap dispositions
bind to the same concrete missing fact: strict fact_ref formats, actual
missingness, attribution, ENTRY lineage by corrects_entry_id).
"""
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
    "対象住宅": "帳簿検証住宅 101号室",
    "受託業務内容": "維持管理・清掃",
    "報酬の額": 50000,
    "特約・参考事項": "NONE_CONFIRMED",
}




# R4 fixture alignment (disclosed): book entries now bind a real
# terms document whose snapshot states the six statutory facts of
# FULL (the R3 signoff eliminated the no-source shape pass, N05).
import json as _json_r4
_TERMS_R4 = {}


def terms_for(contract, party):
    if contract in _TERMS_R4:
        return _TERMS_R4[contract]
    snap = _json_r4.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},91,'{h.sql_escape(snap)}',"
          f"'2025-04-01',NULL,2)")
    tid = int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        "AND terms_version=91"))
    _TERMS_R4[contract] = tid
    return tid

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


def post_entry(payload, client=finance):
    return client.call("POST", f"{G}/book-entries", payload)


def original(branch, fy, contract, party, ref, items=None):
    return {"recorded_branch_id": branch, "recorded_fiscal_year": fy,
            "entry_kind": "ORIGINAL", "management_contract_id": contract,
            "owner_party_id": party,
            "statutory_items": dict(items if items is not None else FULL),
            "source_event_ref": ref,
            "terms_version_id": terms_for(contract, party)}


def gap(branch, fy, ref):
    return finance.call("POST", f"{G}/gap-dispositions", {
        "branch_id": branch, "fiscal_year": fy, "fact_ref": ref,
        "gap_reason": "R2検証用", "supplement_plan": "補記予定"})


# ---------------------------------------------------------------------------
# S3-R1-01a: attribution error is expressed by a correction FACT recorded
# at the correct attribution; the original row keeps its original
# attribution (never rewritten).
# ---------------------------------------------------------------------------
b_wrong = h.clone_branch("R2F01W")
b_right = h.clone_branch("R2F01R")
p1 = h.clone_party("R2F01")
c1 = h.clone_contract("R2F01", owner_party_id=p1)
s, e1 = post_entry(original(b_wrong, 2026, c1, p1, f"R2F01-{tag}"))
assert s == 201, (s, e1)
corr = {"recorded_branch_id": b_right, "recorded_fiscal_year": 2026,
        "entry_kind": "CORRECTION", "corrects_entry_id": e1["id"],
        "management_contract_id": c1, "owner_party_id": p1,
        "statutory_items": dict(FULL), "source_event_ref": f"R2F01-C-{tag}",
        "correction_reason": "帰属支店の誤りを訂正事実として表現",
        "correction_event_ref": f"R2F01-EV-{tag}",
        "terms_version_id": terms_for(c1, p1)}
exec1.call("POST", f"{G}/book-entries/confirm", corr)
s, ec = post_entry(corr)
h.check("S3-R1-01 attribution correction is expressed as a correction fact "
        "recorded at the correct branch, origin kept from the target",
        s == 201 and ec.get("recorded_branch_id") == b_right
        and ec.get("origin_branch_id") == b_wrong,
        f"{s} {ec}")
_, rows = finance.call("GET", f"{G}/book-entries?management_contract_id={c1}")
orig_row = [r for r in rows if r["id"] == e1["id"]][0]
h.check("S3-R1-01 the original row's attribution is not rewritten",
        orig_row["recorded_branch_id"] == b_wrong
        and orig_row["origin_branch_id"] == b_wrong,
        f"{orig_row}")

# ---------------------------------------------------------------------------
# S3-R1-01b: a correction must not change the original fact date identity.
# ---------------------------------------------------------------------------
supp = {"recorded_branch_id": b_wrong, "recorded_fiscal_year": 2026,
        "origin_branch_id": b_wrong, "origin_fiscal_year": 2026,
        "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
        "corrects_entry_id": None, "management_contract_id": c1,
        "owner_party_id": p1, "statutory_items": dict(FULL),
        "source_event_ref": f"R2F01-S-{tag}", "correction_reason": "検証用補記",
        "original_fact_date": "2026-05-20",
        "terms_version_id": terms_for(c1, p1)}
exec1.call("POST", f"{G}/book-entries/confirm", supp)
s, es = post_entry(supp)
assert s == 201, (s, es)
corr2 = {"recorded_branch_id": b_wrong, "recorded_fiscal_year": 2026,
         "entry_kind": "CORRECTION", "corrects_entry_id": es["id"],
         "management_contract_id": c1, "owner_party_id": p1,
         "statutory_items": dict(FULL), "source_event_ref": f"R2F01-C2-{tag}",
         "correction_reason": "事実日のすり替え試行",
         "correction_event_ref": f"R2F01-EV2-{tag}",
         "original_fact_date": "2026-08-15",
         "terms_version_id": terms_for(c1, p1)}
exec1.call("POST", f"{G}/book-entries/confirm", corr2)
s, e = post_entry(corr2)
h.check("S3-R1-01 a correction changing the original fact date is rejected "
        "(fact identity may not be re-dated)",
        s >= 400, f"{s} {e}")
corr3 = dict(corr2, original_fact_date="2026-05-20",
             source_event_ref=f"R2F01-C3-{tag}",
             correction_event_ref=f"R2F01-EV3-{tag}")
exec1.call("POST", f"{G}/book-entries/confirm", corr3)
s, e = post_entry(corr3)
h.check("S3-R1-01 a correction preserving the original fact date succeeds",
        s == 201, f"{s} {e}")

# ---------------------------------------------------------------------------
# S3-R1-03a: unknown / unparseable fact_ref formats are rejected explicitly.
# ---------------------------------------------------------------------------
b3 = h.clone_branch("R2F03")
for bad_ref in ("FOO:1", "CONTRACT:", "CONTRACT:abc", "ENTRY:xyz",
                "CARRYOVER:1", "contract:1", "RANDOM-TEXT"):
    s_d, d = gap(b3, 2025, bad_ref)
    h.check(f"S3-R1-03 unknown fact_ref format rejected: {bad_ref}",
            s_d >= 400, f"{s_d} {d}")

# ---------------------------------------------------------------------------
# S3-R1-03b: a gap may only be created for a fact that is actually missing
# and belongs to the target branch x year x contract attribution.
# ---------------------------------------------------------------------------
p3 = h.clone_party("R2F03")
c3 = h.clone_contract("R2F03", owner_party_id=p3)
# R5 fixture alignment (disclosed): S3-R4-02-A (R5) abolished the
# unknown-date coverage basis -- an ORIGINAL/CHANGE row whose
# original_fact_date is NULL no longer discharges the CONTRACT fact
# (coverage now requires the row's fact date to equal the contract
# start date, or a verified CONCL binding).  The pre-R5 construction
# below recorded the row with no fact date against the template
# contract's unpinned start date, so under the frozen R5 identity the
# row no longer constitutes the recorded CONTRACT fact and the gap
# became lawful.  The proposition (a gap for an already-recorded fact
# is rejected) is unchanged; the construction now records the fact
# under the R5-lawful identity: the contract begins on the very
# conclusion date the fixture states (FULL / terms snapshot:
# 2026-05-01) and the ORIGINAL row carries that explicit fact date.
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2026-05-01', end_date=NULL WHERE id={c3}")
_payload3 = original(b3, 2026, c3, p3, f"R2F03-{tag}")
_payload3["original_fact_date"] = "2026-05-01"
s, e3 = post_entry(_payload3)
assert s == 201, (s, e3)
# The contract fact for FY2026 is recorded (not missing): gap rejected.
s_d, d = gap(b3, 2026, f"CONTRACT:{c3}")
h.check("S3-R1-03 gap for an already-recorded fact is rejected",
        s_d >= 400, f"{s_d} {d}")
# Same contract claimed under a different branch: attribution mismatch.
b3x = h.clone_branch("R2F03X")
s_d, d = gap(b3x, 2025, f"CONTRACT:{c3}")
h.check("S3-R1-03 gap under a branch the contract does not belong to is rejected",
        s_d >= 400, f"{s_d} {d}")
# A genuinely missing fact of the target attribution is accepted.
c3m = h.clone_contract("R2F03M", owner_party_id=p3)
h.sql(f"UPDATE management_contracts SET branch_id={b3}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c3m}")
s_d, d = gap(b3, 2025, f"CONTRACT:{c3m}")
h.check("S3-R1-03 gap for a genuinely missing fact of the target attribution "
        "is accepted", s_d == 201, f"{s_d} {d}")

# ---------------------------------------------------------------------------
# S3-R1-03c: ENTRY lineage -- a CORRECTION whose corrects_entry_id points
# at the incomplete original discharges the gap; the new row's own id is
# different from the original's (no primary-key equality).
# ---------------------------------------------------------------------------
b3e = h.clone_branch("R2F03E")
p3e = h.clone_party("R2F03E")
c3e = h.clone_contract("R2F03E", owner_party_id=p3e)
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {b3e}, 2025, {b3e}, 2025, 'ORIGINAL', {c3e}, {p3e}, "
    f"'{{\"fee\": \"5%\"}}', 'R2F03-LEGACY-{tag}', 3)")
legacy_id = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='R2F03-LEGACY-{tag}'"))
s_d, disp = gap(b3e, 2025, f"ENTRY:{legacy_id}")
assert s_d == 201, (s_d, disp)
corr_e = {"recorded_branch_id": b3e, "recorded_fiscal_year": 2026,
          "origin_branch_id": b3e, "origin_fiscal_year": 2025,
          "entry_kind": "CORRECTION", "corrects_entry_id": legacy_id,
          "management_contract_id": c3e, "owner_party_id": p3e,
          "statutory_items": dict(FULL),
          "source_event_ref": f"R2F03-CE-{tag}",
          "correction_reason": "不完全な歴史行の訂正",
          "correction_event_ref": f"R2F03-EVE-{tag}",
          "terms_version_id": terms_for(c3e, p3e)}
exec1.call("POST", f"{G}/book-entries/confirm", corr_e)
s, e_corr = post_entry(corr_e)
assert s == 201, (s, e_corr)
assert e_corr["id"] != legacy_id
s_m, marked = finance.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/mark-supplemented",
    {"supplement_entry_id": e_corr["id"]})
h.check("S3-R1-03 ENTRY gap is discharged by a correction bound through "
        "corrects_entry_id (lineage, not primary-key equality)",
        s_m == 200 and marked.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {marked}")

# A supplement for a DIFFERENT event of the same contract cannot discharge
# an ENTRY gap about this incomplete row.
s_d, disp2 = gap(b3e, 2025, f"ENTRY:{legacy_id}")
# (duplicate disposition for the same fact is rejected -- the first one is
# already SUPPLEMENTED; use a second incomplete row instead.)
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {b3e}, 2025, {b3e}, 2025, 'ORIGINAL', {c3e}, {p3e}, "
    f"'{{\"fee\": \"7%\"}}', 'R2F03-LEGACY2-{tag}', 3)")
legacy2_id = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='R2F03-LEGACY2-{tag}'"))
s_d, disp3 = gap(b3e, 2025, f"ENTRY:{legacy2_id}")
assert s_d == 201, (s_d, disp3)
s_m, marked = finance.call(
    "POST", f"{G}/gap-dispositions/{disp3['id']}/mark-supplemented",
    {"supplement_entry_id": e_corr["id"]})
h.check("S3-R1-03 a correction of a different fact cannot discharge this "
        "ENTRY gap (no cross-fact substitution)",
        s_m >= 400, f"{s_m} {marked}")

print(f"stage3r2_facts: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
