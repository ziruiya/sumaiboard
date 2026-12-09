"""G1-04 RW-6 Stage 3 sub-batch C (FIX-C fact layer):
COV03-M03 (correction preserves original fact identity/attribution),
COV03-M04 (dual fiscal-year attribution from the real fact date),
COV03-M09 (idempotency compares full fact identity + actual content),
COV03-M10 (branch x year matched within the same attribution dimension),
COV03-M08 (carryover derived from contract/terms facts effective at the
target fiscal-year boundary).
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

finance = h.demo(3)   # hq_finance
exec1 = h.guest()     # executive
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


# R4 fixture alignment (disclosed): base entries bind a real terms
# document stating the six facts of FULL (N05 eliminated the
# no-source shape pass).
import json as _json_r4f
_TERMS_R4F = {}


def terms_for(contract, party):
    if contract in _TERMS_R4F:
        return _TERMS_R4F[contract]
    snap = _json_r4f.dumps(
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
    _TERMS_R4F[contract] = tid
    return tid


def base_entry(branch, fy, contract, party, ref, items=None, **kw):
    payload = {"recorded_branch_id": branch, "recorded_fiscal_year": fy,
               "entry_kind": "ORIGINAL", "management_contract_id": contract,
               "owner_party_id": party,
               "statutory_items": dict(items if items is not None else FULL),
               "source_event_ref": ref,
               "terms_version_id": terms_for(contract, party)}
    payload.update(kw)
    return payload


# ---------------------------------------------------------------------------
# COV03-M09: idempotency compares full content; conflicts are explicit.
# ---------------------------------------------------------------------------
b = h.clone_branch("S3C09")
p = h.clone_party("S3C09")
c = h.clone_contract("S3C09", owner_party_id=p)
ref9 = f"S3C09-{tag}"
s1, e1 = post_entry(base_entry(b, 2026, c, p, ref9))
h.check("S3C-M09 setup ORIGINAL created", s1 == 201, f"{s1} {e1}")

changed = dict(FULL)
changed["報酬の額"] = 99999
s2, e2 = post_entry(base_entry(b, 2026, c, p, ref9, items=changed))
h.check("S3C-M09 duplicate with different content is an explicit conflict (409)",
        s2 == 409, f"{s2} {e2}")

s3, e3 = post_entry(base_entry(b, 2026, c, p, ref9))
h.check("S3C-M09 identical duplicate returns the existing row (idempotent)",
        s3 in (200, 201) and isinstance(e3, dict) and e3.get("id") == e1.get("id"),
        f"{s3} {e3}")

# ---------------------------------------------------------------------------
# COV03-M03: a CORRECTION derives the corrected fact identity (owner and
# terms version, the INV-04-08 attribution pair) from its target record;
# it expresses corrected content, never a re-attribution of the fact.
# ---------------------------------------------------------------------------
p_other = h.clone_party("S3C03X")


def make_terms_s3c(contract, party, effective_from, effective_to, version):
    import json as _json
    snapshot = _json.dumps({"owner_party_id": party, "fee": version}, sort_keys=True)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snapshot)}',"
          f"'{effective_from}',{to_sql})")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


corr = {"recorded_branch_id": b, "recorded_fiscal_year": 2026,
        "entry_kind": "CORRECTION", "corrects_entry_id": e1["id"],
        "management_contract_id": c, "owner_party_id": p,
        "statutory_items": dict(FULL), "source_event_ref": f"S3C03-A-{tag}",
        "correction_reason": "検証用訂正", "correction_event_ref": f"S3C03-EV-{tag}"}
tv_c = make_terms_s3c(c, p, "2026-04-01", None, 1)
corr_tv = dict(corr, terms_version_id=tv_c,
               correction_event_ref=f"S3C03-EVTV-{tag}")
exec1.call("POST", f"{G}/book-entries/confirm", corr_tv)
s, e = post_entry(corr_tv)
h.check("S3C-M03 correction re-attributing the fact to a different terms version is rejected",
        s >= 400, f"{s} {e}")

# Owner re-attribution through the historical-owner path (ended terms +
# conclusion event): the generic owner checks pass, but the correction
# still must not re-attribute the target fact to a different owner.
tv_hist = make_terms_s3c(c, p_other, "2026-04-01", "2026-06-30", 2)
s_ev, ev = manager.call("POST", f"{G}/conclusion-events", {
    "contract_id": c, "event_kind": "INITIAL", "source": "MANUAL",
    "fact_at": "2026-05-31T00:00:00Z", "terms_version_id": tv_hist})
assert s_ev == 201, (s_ev, ev)
corr_own = dict(corr, owner_party_id=p_other, terms_version_id=tv_hist,
                source_event_ref=f"CONCL:{ev['id']}",
                correction_event_ref=f"S3C03-EVOWN-{tag}")
exec1.call("POST", f"{G}/book-entries/confirm", corr_own)
s, e = post_entry(corr_own)
h.check("S3C-M03 correction re-attributing the fact to a different owner is rejected",
        s >= 400, f"{s} {e}")

corr_ok = dict(corr, correction_event_ref=f"S3C03-EV2-{tag}",
               terms_version_id=terms_for(c, p))
exec1.call("POST", f"{G}/book-entries/confirm", corr_ok)
s, e = post_entry(corr_ok)
h.check("S3C-M03 correction preserving the target fact identity succeeds",
        s == 201 and isinstance(e, dict)
        and e.get("owner_party_id") == p and e.get("corrects_entry_id") == e1["id"],
        f"{s} {e}")

s, e = post_entry(base_entry(b, 2026, c, p, f"S3C03-X-{tag}",
                             origin_branch_id=b, origin_fiscal_year=2027))
h.check("S3C-M03 ORIGINAL with recorded != origin attribution explicitly given is rejected",
        s >= 400, f"{s} {e}")

# ---------------------------------------------------------------------------
# COV03-M04: origin fiscal year must match the fiscal year of the fact date.
# ---------------------------------------------------------------------------
supp = {"recorded_branch_id": b, "recorded_fiscal_year": 2026,
        "origin_branch_id": b, "origin_fiscal_year": 2027,
        "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
        "corrects_entry_id": None, "management_contract_id": c,
        "owner_party_id": p, "statutory_items": dict(FULL),
        "source_event_ref": f"S3C04-{tag}", "correction_reason": "検証用補記",
        "original_fact_date": "2026-10-15",
        "terms_version_id": terms_for(c, p)}
exec1.call("POST", f"{G}/book-entries/confirm", supp)
s, e = post_entry(supp)
h.check("S3C-M04 SUPPLEMENT whose origin_fiscal_year contradicts original_fact_date is rejected",
        s >= 400, f"{s} {e}")

supp_ok = dict(supp, origin_fiscal_year=2026,
               source_event_ref=f"S3C04-OK-{tag}")
exec1.call("POST", f"{G}/book-entries/confirm", supp_ok)
s, e = post_entry(supp_ok)
h.check("S3C-M04 SUPPLEMENT with matching origin year succeeds",
        s == 201 and isinstance(e, dict) and e.get("origin_fiscal_year") == 2026,
        f"{s} {e}")

supp_ne = dict(supp, origin_fiscal_year=2099,
               source_event_ref=f"S3C04-NE-{tag}")
exec1.call("POST", f"{G}/book-entries/confirm", supp_ne)
s, e = post_entry(supp_ne)
h.check("S3C-M04 SUPPLEMENT referencing a non-existent origin fiscal year is rejected",
        s >= 400, f"{s} {e}")

# ---------------------------------------------------------------------------
# COV03-M10: branch x year must match within one attribution dimension.
# ---------------------------------------------------------------------------
b10 = h.clone_branch("S3C10A")
b10x = h.clone_branch("S3C10B")
p10 = h.clone_party("S3C10")
c10 = h.clone_contract("S3C10", owner_party_id=p10)
# R5 fixture alignment (disclosed): the M10 scenario previously recorded
# the supplement into FY2027, a year that has not started, for a fact of
# the current open year FY2026 -- exactly the direct future-year recording
# S3-R4-01-A (R5-N01) rejects. The scenario years are shifted back one
# year (recorded 2026 / origin 2025); the branch x year mismatch in both
# dimensions and all three assertions are unchanged.
supp10 = {"recorded_branch_id": b10, "recorded_fiscal_year": 2026,
          "origin_branch_id": b10x, "origin_fiscal_year": 2025,
          "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
          "corrects_entry_id": None, "management_contract_id": c10,
          "owner_party_id": p10, "statutory_items": dict(FULL),
          "source_event_ref": f"S3C10-{tag}", "correction_reason": "検証用補記",
          "original_fact_date": "2025-06-01",
          "terms_version_id": terms_for(c10, p10)}
exec1.call("POST", f"{G}/book-entries/confirm", supp10)
s10, e10 = post_entry(supp10)
assert s10 == 201, (s10, e10)
_, rows = finance.call(
    "GET", f"{G}/book-entries?branch_id={b10}&fiscal_year=2025&include_origin_view=true")
h.check("S3C-M10 origin view does not splice recorded branch with origin year",
        not any(r["id"] == e10["id"] for r in rows), f"rows={rows}")
_, rows = finance.call(
    "GET", f"{G}/book-entries?branch_id={b10x}&fiscal_year=2025&include_origin_view=true")
h.check("S3C-M10 origin view still finds the row by its true origin pair",
        any(r["id"] == e10["id"] for r in rows), f"rows={rows}")
_, rows = finance.call(
    "GET", f"{G}/book-entries?branch_id={b10}&fiscal_year=2026&include_origin_view=true")
h.check("S3C-M10 origin view still finds the row by its true recorded pair",
        any(r["id"] == e10["id"] for r in rows), f"rows={rows}")

# ---------------------------------------------------------------------------
# COV03-M08: carryover follows facts effective at the target-year boundary.
# ---------------------------------------------------------------------------
def make_terms(contract, party, effective_from, effective_to, version):
    import json as _json
    # R4 fixture alignment (disclosed): the M08 terms versions are
    # real statutory documents stating the six facts (their owner
    # still differs per version, which is what M08 exercises).
    snapshot = _json.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snapshot)}',"
          f"'{effective_from}',{to_sql})")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


b8 = h.clone_branch("S3C08")
p8 = h.clone_party("S3C08")
p8b = h.clone_party("S3C08B")
c8 = h.clone_contract("S3C08", owner_party_id=p8)
s8, e8 = post_entry(base_entry(b8, 2026, c8, p8, f"S3C08-{tag}"))
assert s8 == 201, (s8, e8)
# Contract ends before the FY2027 boundary (2027-04-01): no carryover.
h.sql(f"UPDATE management_contracts SET end_date='2026-12-31' WHERE id={c8}")
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2027, "branch_id": b8})
_, rows27 = finance.call(
    "GET", f"{G}/book-entries?branch_id={b8}&fiscal_year=2027&management_contract_id={c8}")
h.check("S3C-M08 contract not effective at target-year boundary is not carried over",
        s_co == 200 and co.get("created_count") == 0
        and not any(r["source_event_ref"] == f"CARRYOVER:{c8}:2027" for r in rows27),
        f"{s_co} {co} rows={rows27}")

# Contract effective at the boundary; boundary terms supersede the entry's terms.
b8b = h.clone_branch("S3C08B")
c8b = h.clone_contract("S3C08B", owner_party_id=p8)
tv_old = make_terms(c8b, p8, "2026-04-01", "2026-12-31", 1)
tv_new = make_terms(c8b, p8b, "2027-01-01", None, 2)
s8b, e8b = post_entry(base_entry(b8b, 2026, c8b, p8, f"S3C08B-{tag}",
                                 terms_version_id=tv_old,
                                 original_fact_date="2026-06-01"))
assert s8b == 201, (s8b, e8b)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2027, "branch_id": b8b})
_, rows27 = finance.call(
    "GET", f"{G}/book-entries?branch_id={b8b}&fiscal_year=2027&management_contract_id={c8b}")
carried = [r for r in rows27 if r["source_event_ref"] == f"CARRYOVER:{c8b}:2027"]
h.check("S3C-M08 carryover uses the terms version effective at the target-year boundary",
        s_co == 200 and len(carried) == 1
        and carried[0]["terms_version_id"] == tv_new
        and carried[0]["owner_party_id"] == p8b,
        f"{s_co} {co} carried={carried} tv_new={tv_new}")

print(f"stage3c_facts: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
