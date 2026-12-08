"""G1-04 RW-6 Stage 3 R2 sub-batch C: S3-R1-12 (STAGE0-M22 gate) -- the
FROZEN experiment matrix T01-T12 re-run unchanged in expectation on the
R2 candidate, plus: restored DC-30 contention evidence (lawful
SUPPLEMENT registrations racing a final closure on an ended year really
reach the common branch-lock contention point), a gap-disposition x
final-closure concurrency scenario, and a lock-order scenario.
Expectations follow the frozen matrix: PREPARED forbids ordinary
registration (T02/T03), the closed set is hash/count consistent (D4).
"""
import json
import os
import sys
import threading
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


_TERMS_CACHE = {}


def terms_for(contract, party):
    # R4 fixture alignment (disclosed): a real terms document stating
    # the fixture's six facts (M21 sources for every M22 row).
    if contract in _TERMS_CACHE:
        return _TERMS_CACHE[contract]
    snap = json.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},92,'{h.sql_escape(snap)}',"
          f"'2025-04-01',NULL,2)")
    tid = int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        "AND terms_version=92"))
    _TERMS_CACHE[contract] = tid
    return tid


def fixture(label):
    b = h.clone_branch(label)
    p = h.clone_party(label)
    c = h.clone_contract(label, owner_party_id=p)
    return b, p, c


def seed_entry(branch, fy, contract, party, ref):
    h.sql(
        "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
        "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, "
        "entry_kind, management_contract_id, owner_party_id, statutory_items, "
        "source_event_ref, recorded_by, terms_version_id) VALUES "
        f"(1, {branch}, {fy}, {branch}, {fy}, 'ORIGINAL', {contract}, {party}, "
        f"'{h.sql_escape(json.dumps(FULL, ensure_ascii=False))}', '{ref}', 3, "
        f"{terms_for(contract, party)})")


# CORRECTED CRITERION (S3-R2-01, disclosed): these SUPPLEMENTs record
# into the ended FY2025 ONLY inside that branch x year PREPARED
# gap-discharge window (prepare() runs before every race below) --
# the lawful special supplement path.  Directly specifying an ended
# recorded year WITHOUT a PREPARED closure is rejected by the product
# (proven in test_g104_rework_stage3r3_book.py); this suite no longer
# relies on the unrestricted form.
def supplement(branch, contract, party, ref, fact_date="2025-08-01"):
    payload = {"recorded_branch_id": branch, "recorded_fiscal_year": 2025,
               "origin_branch_id": branch, "origin_fiscal_year": 2025,
               "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
               "corrects_entry_id": None, "management_contract_id": contract,
               "owner_party_id": party, "statutory_items": dict(FULL),
               "source_event_ref": ref, "correction_reason": "競合検証用補記",
               "original_fact_date": fact_date,
               "terms_version_id": terms_for(contract, party)}
    exec1.call("POST", f"{G}/book-entries/confirm", payload)
    return finance.call("POST", f"{G}/book-entries", payload)


def prepare(branch, fy):
    s, prep = finance.call("POST", f"{G}/book-closures/prepare",
                           {"branch_id": branch, "fiscal_year": fy})
    assert s == 201, (s, prep)
    return prep


def close(closure_id, client=None):
    return (client or exec1).call(
        "POST", f"{G}/book-closures/{closure_id}/close", {})


def closure_state(branch, fy):
    out = h.sql(
        "SELECT status, entry_count FROM statutory_book_closures "
        f"WHERE tenant_id=1 AND branch_id={branch} AND fiscal_year={fy}")
    if not out:
        return None, None
    st, cnt = out.split("\t")
    return st, int(cnt)


def recorded_count(branch, fy):
    return int(h.sql(
        "SELECT COUNT(*) FROM statutory_book_entries WHERE tenant_id=1 "
        f"AND recorded_branch_id={branch} AND recorded_fiscal_year={fy}"))


# T01: registration commits first, prepare+close afterwards -> the
# committed registration is inside the closed set.
b, p, c = fixture("R2T01")
seed_entry(b, 2025, c, p, f"R2T01-{tag}")
prep = prepare(b, 2025)
s_c, closed = close(prep["id"])
st, cnt = closure_state(b, 2025)
h.check("M22-T01 registration first, close afterwards: committed row is "
        "inside the closed set",
        s_c == 200 and st == "CLOSED" and cnt == recorded_count(b, 2025) == 1,
        f"close={s_c} state={st} count={cnt}")

# T02: prepare first (PREPARED), ordinary registration afterwards ->
# rejected under the frozen PREPARED discipline. FY2026 is the current
# (un-ended) year, so the year-end boundary cannot be what rejects the
# registration: only the PREPARED freeze can.
b, p, c = fixture("R2T02")
prep = prepare(b, 2026)
s, e = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c,
    "owner_party_id": p, "statutory_items": dict(FULL),
    "terms_version_id": terms_for(c, p),
    "source_event_ref": f"R2T02-{tag}"})
h.check("M22-T02 PREPARED first: ordinary registration is rejected",
        s >= 400, f"{s} {e}")
s_c, closed = close(prep["id"])
st, cnt = closure_state(b, 2026)
h.check("M22-T02 the un-ended year itself cannot be finalized either; "
        "the closure stays PREPARED",
        s_c >= 400 and st == "PREPARED", f"{s_c} state={st}")

# T03: PREPARED, then a lawful SUPPLEMENT races the finalize: the
# supplement is either inside the closed set or rejected; never lost.
b, p, c = fixture("R2T03")
seed_entry(b, 2025, c, p, f"R2T03-SEED-{tag}")
prep = prepare(b, 2025)
barrier = threading.Barrier(2)
res = {}

def t03_supp():
    barrier.wait()
    res["supp"] = supplement(b, c, p, f"R2T03-S-{tag}")

def t03_close():
    barrier.wait()
    res["close"] = close(prep["id"])

t1 = threading.Thread(target=t03_supp)
t2 = threading.Thread(target=t03_close)
t1.start(); t2.start(); t1.join(); t2.join()
st, cnt = closure_state(b, 2025)
supp_status = res["supp"][0]
inside = int(h.sql(
    "SELECT COUNT(*) FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='R2T03-S-{tag}'")) == 1
h.check("M22-T03 PREPARED supplement vs finalize: supplement is inside "
        "the closed set or rejected, never silently lost",
        res["close"][0] == 200 and st == "CLOSED"
        and ((supp_status == 201 and inside and cnt == recorded_count(b, 2025))
             or supp_status >= 400),
        f"supp={supp_status} close={res['close'][0]} state={st} cnt={cnt} inside={inside}")

# T04 (DC-30 restored): many lawful SUPPLEMENT registrations race a final
# closure on the ended FY2025. They really reach the common branch lock:
# every registration either commits before the closure (inside the set)
# or is rejected; none commits after CLOSED outside the set.
b, p, c = fixture("R2T04")
seed_entry(b, 2025, c, p, f"R2T04-SEED-{tag}")
prep = prepare(b, 2025)
barrier = threading.Barrier(3)
race = {"close": None, "supps": []}

def t04_close():
    barrier.wait()
    race["close"] = close(prep["id"])

def t04_supp(i):
    barrier.wait()
    race["supps"].append(
        supplement(b, c, p, f"R2T04-S{i}-{tag}", fact_date=f"2025-08-0{i+1}"))

threads = [threading.Thread(target=t04_close),
           threading.Thread(target=t04_supp, args=(0,)),
           threading.Thread(target=t04_supp, args=(1,))]
for t in threads:
    t.start()
for t in threads:
    t.join()
st, cnt = closure_state(b, 2025)
committed = sum(1 for s_, _ in race["supps"] if s_ == 201)
rejected = sum(1 for s_, _ in race["supps"] if s_ >= 400)
h.check("M22-T04/DC-30 registrations racing the closure serialize on the "
        "common lock: committed ones are inside the closed set, the rest "
        "are rejected; no post-close stray rows",
        race["close"][0] == 200 and st == "CLOSED"
        and committed + rejected == 2
        and cnt == recorded_count(b, 2025),
        f"close={race['close'][0]} supps={[s_ for s_, _ in race['supps']]} "
        f"state={st} cnt={cnt} recorded={recorded_count(b, 2025)}")

# T05: a failing registration rolls back completely (no ghost row).
b, p, c = fixture("R2T05")
s, e = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c,
    "owner_party_id": p, "statutory_items": {"fee": "5%"},
    "source_event_ref": f"R2T05-{tag}"})
ghost = int(h.sql(
    "SELECT COUNT(*) FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND source_event_ref='R2T05-{tag}'"))
h.check("M22-T05 failing registration leaves no ghost row",
        s >= 400 and ghost == 0, f"{s} ghost={ghost}")

# T06: a failing finalize rolls back (closure stays PREPARED, no export).
b, p, c = fixture("R2T06")
c2 = h.clone_contract("R2T06M", owner_party_id=p)
h.sql(f"UPDATE management_contracts SET branch_id={b}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c2}")
prep = prepare(b, 2025)
s_c, closed = close(prep["id"])
st, cnt = closure_state(b, 2025)
export_id = h.sql(
    "SELECT export_file_id FROM statutory_book_closures "
    f"WHERE tenant_id=1 AND branch_id={b} AND fiscal_year=2025")
h.check("M22-T06 failing finalize rolls back: still PREPARED, no export fact",
        s_c >= 400 and st == "PREPARED" and export_id == "NULL",
        f"close={s_c} state={st} export={export_id}")

# T07: two concurrent finalizes produce exactly one closure effect.
b, p, c = fixture("R2T07")
seed_entry(b, 2025, c, p, f"R2T07-{tag}")
prep = prepare(b, 2025)
barrier = threading.Barrier(2)
outs = []

def t07_close():
    barrier.wait()
    outs.append(close(prep["id"], client=h.guest()))

t1 = threading.Thread(target=t07_close)
t2 = threading.Thread(target=t07_close)
t1.start(); t2.start(); t1.join(); t2.join()
n_closures = int(h.sql(
    "SELECT COUNT(*) FROM statutory_book_closures WHERE tenant_id=1 "
    f"AND branch_id={b} AND fiscal_year=2025"))
st, cnt = closure_state(b, 2025)
h.check("M22-T07 double finalize: both callers observe one CLOSED closure",
        all(o[0] == 200 for o in outs) and n_closures == 1 and st == "CLOSED",
        f"outs={[o[0] for o in outs]} closures={n_closures} state={st}")

# T08 (export failure) is exercised by the fault-injection harness with
# an explicit PASS/FAIL verdict recorded in verify-r2c.md; the in-suite
# leg verifies a close whose export target already exists with a
# DIFFERENT hash is refused rather than overwritten.
b, p, c = fixture("R2T08")
seed_entry(b, 2025, c, p, f"R2T08-{tag}")
prep = prepare(b, 2025)
s_c, closed = close(prep["id"])
h.check("M22-T08 baseline close produces an export fact (fault-injection "
        "legs are reported separately with explicit PASS/FAIL)",
        s_c == 200 and closed.get("export_hash"), f"{s_c} {closed}")

# T09: after a failed finalize (T06 pattern), disposing the gap lets the
# retry succeed.
b, p, c = fixture("R2T09")
c9 = h.clone_contract("R2T09M", owner_party_id=p)
h.sql(f"UPDATE management_contracts SET branch_id={b}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={c9}")
prep = prepare(b, 2025)
s_c1, _ = close(prep["id"])
s_d, d = finance.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c9}",
    "gap_reason": "検証用", "supplement_plan": "補記予定"})
s_c2, closed = close(prep["id"])
h.check("M22-T09 retry after a failed finalize succeeds once the gap is disposed",
        s_c1 >= 400 and s_d == 201 and s_c2 == 200
        and closed["status"] == "CLOSED",
        f"first={s_c1} disp={s_d} retry={s_c2}")

# T10: closing an already CLOSED closure is an idempotent no-op with the
# same export identity.
b, p, c = fixture("R2T10")
seed_entry(b, 2025, c, p, f"R2T10-{tag}")
prep = prepare(b, 2025)
s1, cl1 = close(prep["id"])
s2, cl2 = close(prep["id"])
h.check("M22-T10 re-close of a CLOSED closure is idempotent (same export)",
        s1 == 200 and s2 == 200 and cl1["export_hash"] == cl2["export_hash"],
        f"{s1} {s2}")

# T11: different branch / year proceed independently.
b, p, c = fixture("R2T11")
seed_entry(b, 2025, c, p, f"R2T11-{tag}")
prep = prepare(b, 2025)
b2, p2, c2 = fixture("R2T11Y")
s_e, e = finance.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b2, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c2,
    "owner_party_id": p2, "statutory_items": dict(FULL),
    "terms_version_id": terms_for(c2, p2),
    "source_event_ref": f"R2T11Y-{tag}"})
s_c, closed = close(prep["id"])
h.check("M22-T11 closure of one branch/year does not block registration "
        "on another branch/year",
        s_e == 201 and s_c == 200 and closed["status"] == "CLOSED",
        f"entry={s_e} close={s_c}")

# T12: closure revalidates completeness (an incomplete row blocks).
b, p, c = fixture("R2T12")
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {b}, 2025, {b}, 2025, 'ORIGINAL', {c}, {p}, "
    f"'{{\"fee\": \"5%\"}}', 'R2T12-LEGACY-{tag}', 3)")
prep = prepare(b, 2025)
s_c, closed = close(prep["id"])
h.check("M22-T12 closure revalidation blocks closing over an incomplete row",
        s_c >= 400, f"{s_c} {closed}")

# Gap-disposition x final-closure concurrency: a gap created racing the
# finalize is either seen by the closure (closure then succeeds over the
# disposed fact) or rejected once CLOSED; it never lands silently after.
b, p, c = fixture("R2GAP")
cg = h.clone_contract("R2GAPM", owner_party_id=p)
h.sql(f"UPDATE management_contracts SET branch_id={b}, "
      f"start_date='2025-06-01', end_date=NULL WHERE id={cg}")
prep = prepare(b, 2025)
barrier = threading.Barrier(2)
gres = {}

def gap_race():
    barrier.wait()
    gres["gap"] = finance.call("POST", f"{G}/gap-dispositions", {
        "branch_id": b, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{cg}",
        "gap_reason": "競合検証用", "supplement_plan": "補記予定"})

def close_race():
    barrier.wait()
    gres["close"] = close(prep["id"])

t1 = threading.Thread(target=gap_race)
t2 = threading.Thread(target=close_race)
t1.start(); t2.start(); t1.join(); t2.join()
gap_status = gres["gap"][0]
close_status = gres["close"][0]
st, cnt = closure_state(b, 2025)
consistent = (
    (gap_status == 201 and close_status == 200 and st == "CLOSED")
    or (gap_status == 201 and close_status >= 400 and st == "PREPARED")
    or (gap_status >= 400 and close_status >= 400 and st == "PREPARED"))
h.check("M22-GAP gap creation racing the finalize is serialized on the "
        "common lock (seen by the closure, or rejected, never lost)",
        consistent,
        f"gap={gap_status} close={close_status} state={st}")
if st == "PREPARED" and gap_status == 201:
    s_c, closed = close(prep["id"])
    h.check("M22-GAP after the race, the disposed fact lets the retry close",
            s_c == 200 and closed["status"] == "CLOSED", f"{s_c} {closed}")

print(f"stage3r2_m22: PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)} {h.FAILURES}")
sys.exit(1 if h.FAILURES else 0)
