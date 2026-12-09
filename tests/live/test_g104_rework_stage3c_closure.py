"""G1-04 RW-6 Stage 3 sub-batch C (FIX-C closure layer):
COV03-M05 (closure completeness set built from independent recordable
business facts, not reverse-derived from existing book rows),
COV03-M06 (no final closure before the fiscal year has ended; prepare
stays available inside the year),
COV03-M07 (gap dispositions bind to the same actual missing fact),
COV03-M11 (gap facts of a CLOSED closure are frozen),
STAGE0-M21 closure-side revalidation (incomplete rows block closure
unless disposed through the existing gap mechanism).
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
    "対象住宅": "検証住宅 101号室",
    "受託業務内容": "維持管理・清掃",
    "報酬の額": 50000,
    "特約・参考事項": "NONE_CONFIRMED",
}




# R4 fixture alignment (disclosed): entries bind a real terms
# document stating the six facts of FULL (N05).
import json as _json_r4c
_TERMS_R4C = {}


def terms_for(contract, party):
    if contract in _TERMS_R4C:
        return _TERMS_R4C[contract]
    snap = _json_r4c.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},91,'{h.sql_escape(snap)}',"
          f"'2025-04-01',NULL,2)")
    tid = int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        "AND terms_version=91"))
    _TERMS_R4C[contract] = tid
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


def prepare(branch, fy):
    return finance.call("POST", f"{G}/book-closures/prepare",
                        {"branch_id": branch, "fiscal_year": fy})


def close(closure_id):
    return exec1.call("POST", f"{G}/book-closures/{closure_id}/close", {})


# ---------------------------------------------------------------------------
# COV03-M06: final closure of an un-ended year is rejected; prepare is fine.
# ---------------------------------------------------------------------------
b6 = h.clone_branch("S3C06")
p6 = h.clone_party("S3C06")
c6 = h.clone_contract("S3C06", owner_party_id=p6)
s, e = post_entry(original(b6, 2026, c6, p6, f"S3C06-{tag}"))
assert s == 201, (s, e)
s_p, prep6 = prepare(b6, 2026)
h.check("S3C-M06 prepare inside the fiscal year is allowed",
        s_p == 201 and prep6["status"] == "PREPARED", f"{s_p} {prep6}")
s_c, closed6 = close(prep6["id"])
_, prep6_now = finance.call("GET", f"{G}/book-closures/{prep6['id']}")
h.check("S3C-M06 final closure before fiscal year end (2027-03-31) is rejected and stays PREPARED",
        s_c >= 400 and prep6_now["status"] == "PREPARED",
        f"close={s_c} {closed6} now={prep6_now.get('status')}")
s, e = post_entry(original(b6, 2026, c6, p6, f"S3C06-AFTER-{tag}"))
# CORRECTED CRITERION (S3-R1-05, disclosed): the closure above is
# PREPARED, and the frozen specification forbids ordinary registration
# after PREPARED. The previous version of this check asserted that
# normal registration rights survive -- that premise contradicted the
# frozen specification and is corrected to the rejection side.
h.check("S3C-M06 ordinary registration after PREPARED is frozen (corrected criterion)",
        s >= 400, f"{s} {e}")

# An ended year (FY2025, ended 2026-03-31) closes normally.
b6b = h.clone_branch("S3C06B")
s_p, prep6b = prepare(b6b, 2025)
s_c, closed6b = close(prep6b["id"])
h.check("S3C-M06 final closure of an ended fiscal year succeeds",
        s_c == 200 and closed6b["status"] == "CLOSED", f"{s_c} {closed6b}")

# ---------------------------------------------------------------------------
# COV03-M05: independent recordable facts gate the closure.
# ---------------------------------------------------------------------------
b5 = h.clone_branch("S3C05")
p5 = h.clone_party("S3C05")
c5 = h.clone_contract("S3C05", owner_party_id=p5)
# Bind the contract to the branch and make it effective inside FY2025 --
# an independent business fact with NO book row anywhere.
h.sql(f"UPDATE management_contracts SET branch_id={b5}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c5}")
s_p, prep5 = prepare(b5, 2025)
s_c, closed5 = close(prep5["id"])
h.check("S3C-M05 closure is blocked by an independent recordable fact with no book row",
        s_c >= 400, f"{s_c} {closed5}")
s_d, disp5 = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b5, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c5}",
    "gap_reason": "検証用：独立事実の欠落処置", "supplement_plan": "補記予定"})
h.check("S3C-M05 gap disposition for the independent fact is accepted",
        s_d == 201, f"{s_d} {disp5}")
s_c, closed5 = close(prep5["id"])
h.check("S3C-M05 closure succeeds once the independent fact is disposed",
        s_c == 200 and closed5["status"] == "CLOSED", f"{s_c} {closed5}")

# A contract of a DIFFERENT branch, or not effective in the year, does not block.
b5b = h.clone_branch("S3C05B")
c5x = h.clone_contract("S3C05X", owner_party_id=p5)
h.sql(f"UPDATE management_contracts SET branch_id={b5}, "
      f"start_date='2026-11-01', end_date=NULL WHERE id={c5x}")
s_p, prep5b = prepare(b5b, 2025)
s_c, closed5b = close(prep5b["id"])
h.check("S3C-M05 facts of other branches / other periods do not block this closure",
        s_c == 200 and closed5b["status"] == "CLOSED", f"{s_c} {closed5b}")

# ---------------------------------------------------------------------------
# COV03-M07: gap dispositions bind to the same actual missing fact.
# ---------------------------------------------------------------------------
b7 = h.clone_branch("S3C07")
p7 = h.clone_party("S3C07")
c7a = h.clone_contract("S3C07A", owner_party_id=p7)
c7b = h.clone_contract("S3C07B", owner_party_id=p7)
# Fixture-fact alignment (S3-R1-03): the disposed contracts are facts of
# branch b7 x FY2025, so bind them to that attribution explicitly.
h.sql(f"UPDATE management_contracts SET branch_id={b7}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id IN ({c7a}, {c7b})")
s_d, disp7 = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b7, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c7b}",
    "gap_reason": "検証用", "supplement_plan": "補記予定"})
assert s_d == 201, (s_d, disp7)
supp7 = {"recorded_branch_id": b7, "recorded_fiscal_year": 2026,
         "origin_branch_id": b7, "origin_fiscal_year": 2025,
         "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
         "corrects_entry_id": None, "management_contract_id": c7a,
         "owner_party_id": p7, "statutory_items": dict(FULL),
         "source_event_ref": f"S3C07-{tag}", "correction_reason": "検証用補記",
         "original_fact_date": "2025-08-01",
         "terms_version_id": terms_for(c7a, p7)}
exec1.call("POST", f"{G}/book-entries/confirm", supp7)
s_s, e_s = post_entry(supp7)
assert s_s == 201, (s_s, e_s)
s_m, marked = finance.call(
    "POST", f"{G}/gap-dispositions/{disp7['id']}/mark-supplemented",
    {"supplement_entry_id": e_s["id"]})
h.check("S3C-M07 a supplement of a different contract cannot discharge this gap",
        s_m >= 400, f"{s_m} {marked}")
supp7b = dict(supp7, management_contract_id=c7b,
              source_event_ref=f"S3C07B-{tag}",
              terms_version_id=terms_for(c7b, p7))
exec1.call("POST", f"{G}/book-entries/confirm", supp7b)
s_s, e_sb = post_entry(supp7b)
assert s_s == 201, (s_s, e_sb)
s_m, marked = finance.call(
    "POST", f"{G}/gap-dispositions/{disp7['id']}/mark-supplemented",
    {"supplement_entry_id": e_sb["id"]})
h.check("S3C-M07 the supplement of the same contract discharges the gap",
        s_m == 200 and marked.get("disposition_status") == "SUPPLEMENTED",
        f"{s_m} {marked}")
s_d2, disp7x = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b7, "fiscal_year": 2025, "fact_ref": "CONTRACT:99999999",
    "gap_reason": "検証用", "supplement_plan": "なし"})
h.check("S3C-M07 disposition for a non-existent contract fact is rejected",
        s_d2 >= 400, f"{s_d2} {disp7x}")
s_d3, disp7y = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b7, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c7b}",
    "gap_reason": "重複処置", "supplement_plan": "なし"})
h.check("S3C-M07 duplicate disposition for the same fact is rejected",
        s_d3 >= 400, f"{s_d3} {disp7y}")

# ---------------------------------------------------------------------------
# COV03-M11: gap facts of a CLOSED closure are frozen.
# ---------------------------------------------------------------------------
b11 = h.clone_branch("S3C11")
p11 = h.clone_party("S3C11")
c11 = h.clone_contract("S3C11", owner_party_id=p11)
# Fixture-fact alignment (S3-R1-03): bind the contract to the branch x
# year its gap disposition belongs to.
h.sql(f"UPDATE management_contracts SET branch_id={b11}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c11}")
s_d, disp11 = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b11, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c11}",
    "gap_reason": "検証用", "supplement_plan": "補記予定"})
assert s_d == 201, (s_d, disp11)
s_p, prep11 = prepare(b11, 2025)
s_c, closed11 = close(prep11["id"])
assert s_c == 200 and closed11["status"] == "CLOSED", (s_c, closed11)
s_f, fin = finance.call("POST", f"{G}/gap-dispositions/{disp11['id']}/final",
                        {"final_disposition_basis": "検証用最終処置"})
h.check("S3C-M11 finalize after CLOSED is rejected (frozen closure facts)",
        s_f >= 400, f"{s_f} {fin}")
supp11 = {"recorded_branch_id": b11, "recorded_fiscal_year": 2026,
          "origin_branch_id": b11, "origin_fiscal_year": 2025,
          "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
          "corrects_entry_id": None, "management_contract_id": c11,
          "owner_party_id": p11, "statutory_items": dict(FULL),
          "source_event_ref": f"S3C11-{tag}", "correction_reason": "検証用補記",
          "original_fact_date": "2025-09-01",
          "terms_version_id": terms_for(c11, p11)}
exec1.call("POST", f"{G}/book-entries/confirm", supp11)
s_s, e_s11 = post_entry(supp11)
assert s_s == 201, (s_s, e_s11)
s_m, marked = finance.call(
    "POST", f"{G}/gap-dispositions/{disp11['id']}/mark-supplemented",
    {"supplement_entry_id": e_s11["id"]})
h.check("S3C-M11 mark-supplemented after CLOSED is rejected",
        s_m >= 400, f"{s_m} {marked}")
s_d2, disp11b = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b11, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c11}",
    "gap_reason": "閉鎖後の新規処置", "supplement_plan": "なし"})
h.check("S3C-M11 creating a disposition for a CLOSED year is rejected",
        s_d2 >= 400, f"{s_d2} {disp11b}")

# ---------------------------------------------------------------------------
# STAGE0-M21 (closure side): incomplete rows block closure unless disposed.
# ---------------------------------------------------------------------------
b21 = h.clone_branch("S3C21C")
p21 = h.clone_party("S3C21C")
c21 = h.clone_contract("S3C21C", owner_party_id=p21)
# Legacy-style incomplete row seeded directly (pre-M21 historical row).
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {b21}, 2025, {b21}, 2025, 'ORIGINAL', {c21}, {p21}, "
    f"'{{\"fee\": \"5%\"}}', 'S3C21-LEGACY-{tag}', 3)")
legacy_id = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='S3C21-LEGACY-{tag}'"))
s_p, prep21 = prepare(b21, 2025)
s_c, closed21 = close(prep21["id"])
h.check("S3C-M21 closure revalidation blocks closing over an incomplete legacy row",
        s_c >= 400, f"{s_c} {closed21}")
s_d, disp21 = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b21, "fiscal_year": 2025, "fact_ref": f"ENTRY:{legacy_id}",
    "gap_reason": "検証用：歴史行の六項不完全", "supplement_plan": "補記で処置"})
h.check("S3C-M21 gap disposition for the incomplete entry is accepted",
        s_d == 201, f"{s_d} {disp21}")
s_c, closed21 = close(prep21["id"])
h.check("S3C-M21 closure succeeds once the incomplete row is disposed via the gap mechanism",
        s_c == 200 and closed21["status"] == "CLOSED", f"{s_c} {closed21}")

print(f"stage3c_closure: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
