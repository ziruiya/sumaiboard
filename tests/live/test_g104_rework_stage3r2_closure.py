"""G1-04 RW-6 Stage 3 R2 sub-batch C: S3-R1-02 (closure expected set at
recordable-fact granularity: event identity + effective attribution +
terms facts; carryover side judged at the target-year boundary),
S3-R1-04 (carryover re-derives the six statutory contents from target-year
boundary facts, sharing the M21 predicate), S3-R1-05 (PREPARED freezes
ordinary registration; FINAL_DISPOSITION gaps may be lawfully reopened
while the closure itself is not CLOSED; CLOSED facts stay frozen).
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
    "対象住宅": "帳簿検証住宅 101号室",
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


def prepare(branch, fy):
    return finance.call("POST", f"{G}/book-closures/prepare",
                        {"branch_id": branch, "fiscal_year": fy})


def close(closure_id):
    return exec1.call("POST", f"{G}/book-closures/{closure_id}/close", {})


def gap(branch, fy, ref):
    return finance.call("POST", f"{G}/gap-dispositions", {
        "branch_id": branch, "fiscal_year": fy, "fact_ref": ref,
        "gap_reason": "R2検証用", "supplement_plan": "補記予定"})


def make_event(contract, fact_at, terms_id=None):
    payload = {"contract_id": contract, "event_kind": "INITIAL",
               "source": "MANUAL", "fact_at": fact_at}
    if terms_id is not None:
        payload["terms_version_id"] = terms_id
    s, ev = manager.call("POST", f"{G}/conclusion-events", payload)
    assert s == 201, (s, ev)
    return ev["id"]


def seed_entry(branch, fy, contract, party, ref, items=None,
               terms_id="NULL"):
    items = dict(items if items is not None else FULL)
    h.sql(
        "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
        "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, "
        "entry_kind, management_contract_id, owner_party_id, statutory_items, "
        "source_event_ref, recorded_by, terms_version_id) VALUES "
        f"(1, {branch}, {fy}, {branch}, {fy}, 'ORIGINAL', {contract}, {party}, "
        f"'{h.sql_escape(json.dumps(items, ensure_ascii=False))}', "
        f"'{ref}', 3, {terms_id})")
    return int(h.sql(
        "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
        f"AND source_event_ref='{ref}'"))


# ---------------------------------------------------------------------------
# S3-R1-02a: one contract, several recordable events, only some recorded.
# A book row for the contract must NOT cover the other events' facts.
# ---------------------------------------------------------------------------
b2 = h.clone_branch("R2C02")
p2 = h.clone_party("R2C02")
c2 = h.clone_contract("R2C02", owner_party_id=p2)
h.sql(f"UPDATE management_contracts SET branch_id={b2}, "
      f"start_date='2025-04-01', end_date=NULL WHERE id={c2}")
# R4 fixture alignment (disclosed): the terms document for c2 is
# created BEFORE the events so ev1 is bound to the same document as
# its book row (coverage identity verifies event terms == row terms).
_snap_c2 = json.dumps(
    {"owner_party_id": p2, "fee_amount": 50000,
     "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
     "conclusion_date": "2025-05-01",
     "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
    sort_keys=True, ensure_ascii=False)
h.sql("INSERT INTO contract_terms_versions "
      "(tenant_id,contract_id,terms_version,terms_snapshot,"
      "effective_from,effective_to,created_by) "
      f"VALUES (1,{c2},71,'{h.sql_escape(_snap_c2)}',"
      f"'2025-04-01',NULL,2)")
_tv_c2 = int(h.sql(
    f"SELECT id FROM contract_terms_versions WHERE contract_id={c2} "
    "AND terms_version=71"))
ev1 = make_event(c2, "2025-05-01T00:00:00Z", terms_id=_tv_c2)
ev2 = make_event(c2, "2025-09-01T00:00:00Z")
# FIXTURE ALIGNMENT (S3-R2-03 item 6, disclosed): the seeded row is
# bound to ev1 (fact date 2025-05-01); its recorded conclusion date
# must not postdate the fact it records -- closure revalidation now
# applies the same trusted fact date as registration.
seed_entry(b2, 2025, c2, p2, f"CONCL:{ev1}",
           items=dict(FULL, 締結年月日="2025-05-01"),
           terms_id=str(_tv_c2))
s_p, prep2 = prepare(b2, 2025)
s_c, closed2 = close(prep2["id"])
h.check("S3-R1-02 closure is blocked when one of several recordable events "
        "of the same contract is unrecorded (fact-level set, not contract id)",
        s_c >= 400 and f"CONCL:{ev2}" in str(closed2),
        f"{s_c} {closed2}")
s_d, d = gap(b2, 2025, f"CONCL:{ev2}")
h.check("S3-R1-02 gap disposition binds to the specific missing event fact",
        s_d == 201, f"{s_d} {d}")
s_c, closed2 = close(prep2["id"])
h.check("S3-R1-02 closure succeeds once the specific event fact is disposed",
        s_c == 200 and closed2["status"] == "CLOSED", f"{s_c} {closed2}")

# ---------------------------------------------------------------------------
# S3-R1-02b: carryover side of the expected set is judged at the TARGET
# year's boundary, not by the contract's current status.
# - cA: has a previous-year book row, was effective at the FY2025 boundary,
#   but its status TODAY is ENDED -> still an expected carryover fact.
# - cB: has a previous-year book row and is ACTIVE today, but was NOT
#   effective at the FY2025 boundary (ended 2025-03-01) -> not expected.
# ---------------------------------------------------------------------------
b2b = h.clone_branch("R2C02B")
p2b = h.clone_party("R2C02B")
cA = h.clone_contract("R2C02A", owner_party_id=p2b)
h.sql(f"UPDATE management_contracts SET branch_id={b2b}, "
      f"start_date='2024-06-01', end_date='2025-12-31', status='ENDED' "
      f"WHERE id={cA}")
seed_entry(b2b, 2024, cA, p2b, f"R2C02A-PREV-{tag}")
cB = h.clone_contract("R2C02B2", owner_party_id=p2b)
h.sql(f"UPDATE management_contracts SET branch_id={b2b}, "
      f"start_date='2024-06-01', end_date='2025-03-01', status='ACTIVE' "
      f"WHERE id={cB}")
seed_entry(b2b, 2024, cB, p2b, f"R2C02B-PREV-{tag}")
s_p, prep2b = prepare(b2b, 2025)
s_c, closed2b = close(prep2b["id"])
h.check("S3-R1-02 contract effective at the target boundary but ENDED today "
        "still yields an expected carryover fact",
        s_c >= 400 and f"CARRYOVER:{cA}:2025" in str(closed2b),
        f"{s_c} {closed2b}")
h.check("S3-R1-02 contract ACTIVE today but not effective at the target "
        "boundary yields no carryover expectation",
        f"CARRYOVER:{cB}:2025" not in str(closed2b),
        f"{s_c} {closed2b}")
s_d, d = gap(b2b, 2025, f"CARRYOVER:{cA}:2025")
assert s_d == 201, (s_d, d)
s_c, closed2b = close(prep2b["id"])
h.check("S3-R1-02 closure succeeds after the boundary carryover fact is disposed",
        s_c == 200 and closed2b["status"] == "CLOSED", f"{s_c} {closed2b}")

# ---------------------------------------------------------------------------
# S3-R1-04: carryover re-derives the six statutory contents from the
# target-year boundary facts (new owner / new terms), it does not copy
# the previous row's contents under new references.
# ---------------------------------------------------------------------------
def make_terms(contract, snapshot, effective_from, effective_to, version):
    # R4 fixture alignment (disclosed): the formal document states
    # the managed housing (authoritative housing source, A-3).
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


b4 = h.clone_branch("R2C04")
p4a = h.clone_party("R2C04A")
p4b = h.clone_party("R2C04B")
c4 = h.clone_contract("R2C04", owner_party_id=p4a)
tv1 = make_terms(c4, {"owner_party_id": p4a, "fee_amount": 50000,
                      "business": "維持管理", "special": "NONE_CONFIRMED",
                      "conclusion_date": "2026-05-01"},
                 "2026-04-01", "2026-12-31", 1)
tv2 = make_terms(c4, {"owner_party_id": p4b, "fee_amount": 60000,
                      "business": "維持管理・清掃", "special": "特約X",
                      "conclusion_date": "2026-05-01"},
                 "2027-01-01", None, 2)
prev_items = {"委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
              "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
              "報酬の額": 50000, "特約・参考事項": "NONE_CONFIRMED"}
s, e4 = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b4, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c4,
    "owner_party_id": p4a, "statutory_items": prev_items,
    "source_event_ref": f"R2C04-{tag}", "terms_version_id": tv1,
    "original_fact_date": "2026-06-01"})
assert s == 201, (s, e4)
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2027, "branch_id": b4})
_, rows27 = finance.call(
    "GET", f"{G}/book-entries?branch_id={b4}&fiscal_year=2027"
    f"&management_contract_id={c4}")
carried = [r for r in rows27
           if r["source_event_ref"] == f"CARRYOVER:{c4}:2027"]
ok = (s_co == 200 and len(carried) == 1)
if ok:
    items = carried[0]["statutory_items"]
    ok = (carried[0]["terms_version_id"] == tv2
          and carried[0]["owner_party_id"] == p4b
          and items.get("委託者名") == "帳簿検証委託者"
          and items.get("報酬の額") == 60000
          and items.get("受託業務内容") == "維持管理・清掃"
          and items.get("特約・参考事項") == "特約X")
h.check("S3-R1-04 carryover contents are re-derived from target-year "
        "boundary facts (owner, fee, business, special terms follow the "
        "boundary terms version, not the previous row)",
        ok, f"{s_co} {co} carried={carried}")

# ---------------------------------------------------------------------------
# S3-R1-05a: PREPARED freezes ordinary registration (ORIGINAL/CHANGE and
# carryover); restoring it is not implicit. Gap operations stay available.
# ---------------------------------------------------------------------------
b5 = h.clone_branch("R2C05")
p5 = h.clone_party("R2C05")
c5 = h.clone_contract("R2C05", owner_party_id=p5)
s_p, prep5 = prepare(b5, 2026)
assert s_p == 201 and prep5["status"] == "PREPARED", (s_p, prep5)
s, e = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b5, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c5,
    "owner_party_id": p5, "statutory_items": dict(FULL),
    "source_event_ref": f"R2C05-{tag}"})
h.check("S3-R1-05 ordinary registration after PREPARED is rejected",
        s >= 400, f"{s} {e}")
s_co, co = finance.call("POST", f"{G}/book/carryover",
                        {"fiscal_year": 2026, "branch_id": b5})
h.check("S3-R1-05 carryover after PREPARED is rejected",
        s_co >= 400, f"{s_co} {co}")

# ---------------------------------------------------------------------------
# S3-R1-05b: a FINAL_DISPOSITION gap may be lawfully reopened while its
# closure is not CLOSED; a CLOSED closure's facts may not be reopened.
# ---------------------------------------------------------------------------
b5b = h.clone_branch("R2C05B")
p5b = h.clone_party("R2C05B")
c5b = h.clone_contract("R2C05B", owner_party_id=p5b)
h.sql(f"UPDATE management_contracts SET branch_id={b5b}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c5b}")
s_d, disp5 = gap(b5b, 2025, f"CONTRACT:{c5b}")
assert s_d == 201, (s_d, disp5)
s_f, fin = finance.call("POST", f"{G}/gap-dispositions/{disp5['id']}/final",
                        {"final_disposition_basis": "R2検証用最終処置"})
assert s_f == 200 and fin["disposition_status"] == "FINAL_DISPOSITION", (s_f, fin)
# S3-R2-04 TEST-CRITERION CORRECTION (disclosed): the R2 version of
# this check accepted a basis-only reopen.  The Stage-3 R2 signoff
# rejected basis-only as insufficient proof of a LAWFUL reopen
# (S3-R1-05 residual), so the check now exercises the strict lawful
# flow: basis-only is refused, an executive reopen-confirm over the
# same content plus a physically verified evidence file is required,
# and only then does the reopen succeed.
ev_id, _ev_hash = h.make_stored_file("reopen-evidence")
s_r, reopened = finance.call(
    "POST", f"{G}/gap-dispositions/{disp5['id']}/reopen",
    {"reopen_basis": "新たな補記事実が判明したため再開",
     "reopen_evidence_file_id": ev_id})
h.check("S3-R2-04 a basis-only reopen (no executive confirmation) is "
        "refused",
        s_r >= 400 and reopened is not None, f"{s_r} {reopened}")
s_rc, conf = exec1.call(
    "POST", f"{G}/gap-dispositions/{disp5['id']}/reopen-confirm",
    {"reopen_basis": "新たな補記事実が判明したため再開",
     "reopen_evidence_file_id": ev_id})
assert s_rc == 200, (s_rc, conf)
s_r, reopened = finance.call(
    "POST", f"{G}/gap-dispositions/{disp5['id']}/reopen",
    {"reopen_basis": "新たな補記事実が判明したため再開",
     "reopen_evidence_file_id": ev_id})
h.check("S3-R1-05 a FINAL_DISPOSITION gap may be lawfully reopened before "
        "the closure is CLOSED",
        s_r == 200 and reopened.get("disposition_status") == "PENDING_SUPPLEMENT",
        f"{s_r} {reopened}")
prev_ok = False
rows = h.sql(
    "SELECT reason FROM audit_events WHERE action="
    "'g104.gap_dispositions.reopen' AND object_id=" + str(disp5["id"])
    + " ORDER BY id DESC LIMIT 1")
prev_ok = "R2検証用最終処置" in rows and "previous_final_disposition" in rows
h.check("S3-R2-04 the reopen audit preserves the previous final "
        "disposition basis snapshot (historical traceability)",
        prev_ok, rows[:200])
s_f, fin = finance.call("POST", f"{G}/gap-dispositions/{disp5['id']}/final",
                        {"final_disposition_basis": "再処置"})
assert s_f == 200, (s_f, fin)
s_p, prep5b = prepare(b5b, 2025)
s_c, closed5b = close(prep5b["id"])
assert s_c == 200 and closed5b["status"] == "CLOSED", (s_c, closed5b)
s_rc, conf = exec1.call(
    "POST", f"{G}/gap-dispositions/{disp5['id']}/reopen-confirm",
    {"reopen_basis": "閉鎖後の再開試行", "reopen_evidence_file_id": ev_id})
s_r, reopened = finance.call(
    "POST", f"{G}/gap-dispositions/{disp5['id']}/reopen",
    {"reopen_basis": "閉鎖後の再開試行", "reopen_evidence_file_id": ev_id})
h.check("S3-R1-05 a gap of a CLOSED closure may not be reopened "
        "(original closed set stays frozen)",
        s_r >= 400, f"{s_r} {reopened}")

print(f"stage3r2_closure: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
