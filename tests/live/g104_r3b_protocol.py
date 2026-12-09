"""S3-R2-04 (B cluster) FROZEN M22 MATRIX -- PROTOCOL-LEVEL RE-RUN.

Runs INSIDE the g104r3b app container.  Every experiment uses REAL
MySQL independent connections (pymysql, separate sessions per actor)
and DETERMINISTIC transaction barriers: a control session holds a
known row lock, the product transaction under test is observed --
via lock-acquisition probes (innodb_lock_wait_timeout=1) and
performance_schema.data_lock_waits snapshots -- to be blocked at the
expected lock point, and only then is the barrier released.  No
sleep-and-hope interleavings: every contention claim is backed by a
probe or a data_lock_waits snapshot printed to this log.

Frozen matrix source: stage3 predisposition ruling M22-D2 (T01-T12)
plus the Stage-3 R2 signoff residuals for each T item.

R4 (S3-R3-04): assertion strengthening per the Stage-3 R3 signoff
table for S3-R2-04 -- T01 thread-bound prepare wait + real gap
basis, T03 specific rejection categories + final fact sets, T04
per-request MySQL waiting threads, T05/T06 injection-point
attribution (HTTP 500 + differential) and full rollback scope,
T07 full export-set difference (N11), T08 generation-point vs
metadata-INSERT faults as separate legs, T09/T10 full physical
hash chains, T11 lock-wait observation of A's waiting point, T12
dependency-labelled current-predicate run -- plus the REOPEN-GEN
(N10 generation replay) and REOPEN-FILEBIND (confirmation-time
content hash) legs for R3-04-A.
"""
import http.cookiejar
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

import pymysql

BASE = "http://127.0.0.1:18599"
ORIGIN = "http://127.0.0.1:18299"
G = "/api/rental/g104"
ROOT_PW = os.environ["MYSQL_ROOT_PW"]
TAG = uuid.uuid4().hex[:6]

RESULTS = []
FAILURES = []


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}.{int(time.time()*1000)%1000:03d}] "
          f"[t{threading.get_ident() % 10000}] {msg}", flush=True)


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    if cond:
        log(f"PASS {name}")
    else:
        log(f"FAIL {name} :: {detail}")
        FAILURES.append(name)


# ---------------------------------------------------------------- DB
def conn(user="root", pw=None, autocommit=True):
    return pymysql.connect(
        host="127.0.0.1", port=13606, user=user,
        password=ROOT_PW if pw is None else pw, database="sb_g104",
        autocommit=autocommit, charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor)


CTL = conn()  # control/query connection (autocommit)


def q(sql, args=(), c=None):
    c = c or CTL
    with c.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def q1(sql, args=(), c=None):
    rows = q(sql, args, c)
    return rows[0] if rows else None


def exe(sql, args=(), c=None):
    c = c or CTL
    with c.cursor() as cur:
        cur.execute(sql, args)
        return cur.lastrowid


def lock_probe(table, row_id, timeout=1):
    """True if the row is currently locked by another transaction."""
    c = conn(autocommit=False)
    try:
        with c.cursor() as cur:
            cur.execute(f"SET innodb_lock_wait_timeout={timeout}")
            try:
                cur.execute(
                    f"SELECT id FROM {table} WHERE tenant_id=1 AND id=%s "
                    "FOR UPDATE", (row_id,))
                return False
            except pymysql.err.OperationalError as e:
                return e.args[0] in (1205, 1213)
    finally:
        c.rollback()
        c.close()


def lock_waits_snapshot(label):
    # NOTE: data_locks WAITING rows are used directly -- the
    # data_lock_waits JOIN was observed to miss a genuinely waiting
    # branches lock in the T04 experiment (the waiting lock was
    # present in data_locks and innodb_trx showed LOCK WAIT on the
    # branches FOR UPDATE query), so the direct table is the
    # reliable observation surface.
    rows = q(
        "SELECT OBJECT_SCHEMA, OBJECT_NAME, LOCK_TYPE, LOCK_MODE, "
        "LOCK_STATUS, THREAD_ID FROM performance_schema.data_locks "
        "WHERE LOCK_STATUS='WAITING'")
    log(f"data_lock_waits[{label}]: {len(rows)} waiting lock(s)")
    for r in rows:
        log(f"  WAIT object={r['OBJECT_NAME']} type={r['LOCK_TYPE']} "
            f"mode={r['LOCK_MODE']} status={r['LOCK_STATUS']} "
            f"thread={r['THREAD_ID']}")
    return rows


def thread_map():
    """THREAD_ID -> row(processlist_id, trx_query) for live threads."""
    rows = q("SELECT t.THREAD_ID AS tid, t.PROCESSLIST_ID AS pid, "
             "trx.trx_query AS query FROM performance_schema.threads t "
             "LEFT JOIN information_schema.innodb_trx trx "
             "ON trx.trx_mysql_thread_id = t.PROCESSLIST_ID")
    return {int(r["tid"]): r for r in rows}


def waits_by_thread():
    """Waiting locks grouped by requesting THREAD_ID, with the set of
    blocking THREAD_IDs (data_lock_waits) and waited object names
    (data_locks WAITING rows)."""
    by = {}
    for r in q("SELECT REQUESTING_THREAD_ID AS rt, "
               "BLOCKING_THREAD_ID AS bt FROM "
               "performance_schema.data_lock_waits"):
        by.setdefault(int(r["rt"]), {"blocking": set(), "objects": set()})
        by[int(r["rt"])]["blocking"].add(int(r["bt"]))
    for r in q("SELECT THREAD_ID AS tid, OBJECT_NAME AS obj FROM "
               "performance_schema.data_locks "
               "WHERE LOCK_STATUS='WAITING'"):
        by.setdefault(int(r["tid"]), {"blocking": set(), "objects": set()})
        by[int(r["tid"])]["objects"].add(r["obj"])
    return by


def ps_thread_id(pymysql_conn):
    """performance_schema THREAD_ID for a pymysql connection."""
    rows = q("SELECT THREAD_ID AS tid FROM performance_schema.threads "
             "WHERE PROCESSLIST_ID=%s", (pymysql_conn.thread_id(),))
    return int(rows[0]["tid"]) if rows else None


def closure_fileset():
    rows = q("SELECT id, storage_key, sha256, size_bytes FROM "
             "stored_files WHERE tenant_id=1 AND storage_key LIKE %s",
             ("g104/closures/%",))
    return {int(r["id"]): r for r in rows}


def closure_physet():
    d = "/app/attachments/g104/closures"
    return set(os.listdir(d)) if os.path.isdir(d) else set()


def export_hash_chain(closure):
    """Physical bytes <-> stored_files row <-> closure.export_hash."""
    import hashlib as _h
    row = q1("SELECT * FROM stored_files WHERE id=%s",
             (closure["export_file_id"],))
    if row is None:
        return False, "no stored_files row"
    fpath = os.path.join("/app/attachments", row["storage_key"])
    if not os.path.isfile(fpath):
        return False, "no physical file"
    with open(fpath, "rb") as fh:
        digest = _h.sha256(fh.read()).hexdigest()
    ok = (digest == row["sha256"] == closure["export_hash"]
          and int(row["size_bytes"]) == os.path.getsize(fpath))
    return ok, (f"digest={digest} row={row['sha256']} "
                f"closure={closure['export_hash']}")


def wait_until(pred, label, timeout=20):
    # Iteration-counted, NOT wall-clock: this script runs inside the
    # app container where LD_PRELOAD faketime freezes time.time() at
    # 2026-11-30 12:00:00, so a time-based deadline never expires.
    for _ in range(int(timeout / 0.2)):
        if pred():
            log(f"barrier reached: {label}")
            return True
        time.sleep(0.2)
    log(f"BARRIER TIMEOUT: {label}")
    return False


# ---------------------------------------------------------------- API
class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", ORIGIN)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return e.code, {"raw": raw}


def guest():
    c = Client()
    s, b = c.call("POST", "/api/auth/guest-login", {})
    assert s == 200, (s, b)
    return c


def demo(account_id):
    c = Client()
    s, b = c.call("POST", "/api/auth/demo-login", {"account_id": account_id})
    assert s == 200, (s, b)
    return c


FIN = demo(3)      # hq_finance, user 3
EXEC = guest()     # executive
MGR = demo(2)      # manager

FULL = {
    "委託者名": "帳簿検証委託者",
    "締結年月日": "2026-05-01",
    "対象住宅": "帳簿検証住宅 101号室",
    "受託業務内容": "維持管理・清掃",
    "報酬の額": 50000,
    "特約・参考事項": "NONE_CONFIRMED",
}

# R4 fixture alignment (disclosed, single-point fix 3): every book
# entry this protocol constructs binds a REAL terms document stating
# the six facts recorded in FULL (N05) -- the same alignment the R4
# A cluster applied to the neighbour suites and the r4fix / r4fix2
# single-point fixes applied to rework_rw6 and the FI closure
# fixture.  The protocol previously carried terms_version_id=NULL
# rows and payloads throughout: no terms document, a bare
# source_event_ref tag (no bound conclusion event), no source
# confirmation and no gap disposition proved five of the six items
# (only the entrustor name was proven, by the cloned party record),
# and they passed only through the shape-pass compatibility fallback
# that R4 eliminated (S3-R3-01/03).  The cloned fixture contracts
# carry NO unit assignment (clone_row copies the contract row only;
# the template contract's own assignment stays with the template),
# so the bound document's snapshot-stated housing is the
# authoritative housing source (A-3).  A CORRECTION must bind the
# SAME terms version as its target (COV03-M03), so the corrected
# payloads below record FULL verbatim: the previously used fee
# overrides (51000 / 52000 / 53000) stated a fee no authoritative
# source proves -- the same drift class.  No check assertion,
# injection point or wait relation is changed.
_TERMS = {}


def terms_for(contract, party):
    if contract in _TERMS:
        return _TERMS[contract]
    snap = json.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理・清掃", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        ensure_ascii=False)
    exe("INSERT INTO contract_terms_versions (tenant_id, contract_id, "
        "terms_version, terms_snapshot, effective_from, effective_to, "
        "created_by) VALUES (1, %s, 91, %s, '2025-04-01', NULL, 2)",
        (contract, snap))
    tid = int(q1("SELECT id FROM contract_terms_versions WHERE "
                 "tenant_id=1 AND contract_id=%s AND terms_version=91",
                 (contract,))["id"])
    _TERMS[contract] = tid
    return tid


def ensure_fys():
    _, fys = FIN.call("GET", f"{G}/fiscal-years")
    have = {int(f["fiscal_year"]) for f in fys}
    for num, start, end in ((2025, "2025-04-01", "2026-03-31"),
                            (2026, "2026-04-01", "2027-03-31"),
                            (2027, "2027-04-01", "2028-03-31")):
        if num not in have:
            s, b = MGR.call("POST", f"{G}/fiscal-years", {
                "fiscal_year": num, "start_date": start, "end_date": end})
            assert s == 201, (s, b)


ensure_fys()


# ---------------------------------------------------------------- fixtures
def clone_row(table, template_id, overrides, where_col, where_val):
    cols = [r["column_name"] for r in q(
        "SELECT column_name AS column_name FROM information_schema.columns "
        "WHERE table_schema='sb_g104' AND table_name=%s AND extra NOT LIKE "
        "'%%GENERATED%%' AND column_name<>'id' AND column_name NOT IN "
        "('created_at','updated_at') ORDER BY ordinal_position", (table,))]
    exprs = ", ".join(overrides.get(c, f"`{c}`") for c in cols)
    exe(f"INSERT INTO {table} ({', '.join('`'+c+'`' for c in cols)}) "
        f"SELECT {exprs} FROM {table} WHERE id=%s", (template_id,))
    return int(q1(f"SELECT id FROM {table} WHERE {where_col}=%s "
                  "ORDER BY id DESC LIMIT 1", (where_val,))["id"])


def esc(s):
    return str(s).replace("\\", "\\\\").replace("'", "\\'")


def fixture(label):
    bcode = f"BR-{label}-{TAG}"
    b = clone_row("branches", 2,
                  {"branch_code": f"'{bcode}'", "branch_name": f"'{bcode}'",
                   "status": "'ACTIVE'"}, "branch_code", bcode)
    pcode = f"G104-P-{label}-{TAG}"
    p = clone_row("parties", 2,
                  {"party_code": f"'{pcode}'",
                   "display_name": "'帳簿検証委託者'"}, "party_code", pcode)
    ccode = f"G104-MC-{label}-{TAG}"
    c = clone_row("management_contracts", 2,
                  {"contract_code": f"'{ccode}'", "status": "'ACTIVE'",
                   "owner_party_id": str(p), "principal_party_id": str(p),
                   "payee_party_id": str(p)}, "contract_code", ccode)
    return b, p, c


def seed_entry(branch, fy, contract, party, ref, items=None):
    exe("INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
        "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, "
        "entry_kind, management_contract_id, owner_party_id, statutory_items, "
        "source_event_ref, recorded_by, terms_version_id) VALUES "
        "(1, %s, %s, %s, %s, 'ORIGINAL', %s, %s, %s, %s, 3, %s)",
        (branch, fy, branch, fy, contract, party,
         json.dumps(items or FULL, ensure_ascii=False), ref,
         terms_for(contract, party)))


def supplement(branch, contract, party, ref, fact_date="2025-08-01",
               client=None):
    payload = {"recorded_branch_id": branch, "recorded_fiscal_year": 2025,
               "origin_branch_id": branch, "origin_fiscal_year": 2025,
               "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
               "corrects_entry_id": None, "management_contract_id": contract,
               "owner_party_id": party, "statutory_items": dict(FULL),
               "terms_version_id": terms_for(contract, party),
               "source_event_ref": ref, "correction_reason": "競合検証用補記",
               "original_fact_date": fact_date}
    guest().call("POST", f"{G}/book-entries/confirm", payload)
    return (client or FIN).call("POST", f"{G}/book-entries", payload)


def prepare(branch, fy, client=None):
    s, prep = (client or FIN).call(
        "POST", f"{G}/book-closures/prepare",
        {"branch_id": branch, "fiscal_year": fy})
    assert s == 201, (s, prep)
    return prep


def close(closure_id, client=None):
    return (client or EXEC).call(
        "POST", f"{G}/book-closures/{closure_id}/close", {})


def closure_row(branch, fy):
    return q1("SELECT * FROM statutory_book_closures WHERE tenant_id=1 "
              "AND branch_id=%s AND fiscal_year=%s", (branch, fy))


def recorded_count(branch, fy):
    return int(q1("SELECT COUNT(*) AS n FROM statutory_book_entries "
                  "WHERE tenant_id=1 AND recorded_branch_id=%s "
                  "AND recorded_fiscal_year=%s", (branch, fy))["n"])


def detail_text(body):
    return json.dumps(body, ensure_ascii=False) if body is not None else ""


def hold_lock(table, row_id):
    """Control session holding a row lock until .release() is called."""
    c = conn(autocommit=False)
    with c.cursor() as cur:
        cur.execute(f"SELECT id FROM {table} WHERE tenant_id=1 AND id=%s "
                    "FOR UPDATE", (row_id,))
    log(f"barrier: control session holds {table}#{row_id} FOR UPDATE")
    return c


def release(c):
    c.rollback()
    c.close()
    log("barrier: control session released (rollback)")


def spawn(fn, *args):
    box = {}

    def run():
        try:
            box["result"] = fn(*args)
        except Exception as e:  # noqa: BLE001
            box["error"] = repr(e)
        box["done_at"] = time.time()

    t = threading.Thread(target=run)
    t.start()
    return t, box


# ================================================================ T01
# Frozen: no closure; registration takes the common lock first,
# prepare takes it after; the committed registration is inside the
# closure completeness set / closed set.
# R4 STRENGTHENING (S3-R3-04; signoff table T01 = PARTIAL):
#  (a) the transaction observed under the barrier is the actual
#      book-entry WRITE transaction -- the executive confirmation is
#      completed BEFORE the barrier is set (the R3 leg's in-flight
#      supplement was still in its confirm phase when the barrier
#      was observed, and the write itself only proceeded after
#      prepare had created the PREPARED window);
#  (b) the prepare waiting point is proven by THREAD-BOUND lock
#      evidence: data_lock_waits mapped through
#      performance_schema.threads must show the chain
#      ctl thread -> registration thread (waiting on
#      management_contracts, blocked by ctl) -> prepare thread
#      (waiting on branches, blocked BY the registration thread);
#  (c) the historical supplement's lawfulness premise is a REAL gap
#      basis: a gap disposition for the contract fact is created
#      BEFORE the supplement and is discharged by THIS supplement
#      entry (mark-supplemented) before the closure is finalized.
#      DEPENDENCY (disclosed): the A cluster (S3-R3-01/02, N02) is
#      tightening the rule that PREPARED alone must not authorize a
#      historical supplement without an actual gap basis.  This leg
#      constructs the strongest basis the CURRENT tree expresses
#      (PREPARED window + a real gap disposition discharged by the
#      very entry under test) and must be re-run on the merged tree
#      by the coordinator.
log("=== T01 registration-first vs prepare (thread-bound waits) ===")
b, p, c = fixture("PT01")
exe("UPDATE management_contracts SET branch_id=%s, "
    "start_date='2025-06-01', end_date=NULL WHERE id=%s", (b, c))
# The gap disposition is created BEFORE any book entry records the
# contract fact (a disposition for an already-recorded fact is
# lawfully refused: it would not be a real gap).
s_d, disp01 = FIN.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c}",
    "gap_reason": "T01補記根拠の欠落", "supplement_plan": "補記予定"})
assert s_d == 201, (s_d, disp01)
seed_entry(b, 2025, c, p, f"PT01-SEED-{TAG}")
prep01 = prepare(b, 2025)
supp_payload = {"recorded_branch_id": b, "recorded_fiscal_year": 2025,
                "origin_branch_id": b, "origin_fiscal_year": 2025,
                "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
                "corrects_entry_id": None, "management_contract_id": c,
                "owner_party_id": p, "statutory_items": dict(FULL),
                "terms_version_id": terms_for(c, p),
                "source_event_ref": f"PT01-S-{TAG}",
                "correction_reason": "欠落補記（T01）",
                "original_fact_date": "2025-08-01"}
s_cf, cf_body = EXEC.call("POST", f"{G}/book-entries/confirm",
                          supp_payload)
assert s_cf == 200, (s_cf, cf_body)
ctl = hold_lock("management_contracts", c)
ctl_tid = ps_thread_id(ctl)
t_reg, reg = spawn(lambda: FIN.call("POST", f"{G}/book-entries",
                                    supp_payload))
reg_wait = {}


def _reg_waiting():
    for rtid, info in waits_by_thread().items():
        if ("management_contracts" in info["objects"]
                and ctl_tid in info["blocking"]):
            reg_wait["tid"] = rtid
            return True
    return False


ok_wait = wait_until(
    _reg_waiting,
    "T01 write txn waits on the contract row, blocked by ctl thread")
t_prep, prepbox = spawn(prepare, b, 2025)
prep_wait = {}


def _prep_waiting():
    if "tid" not in reg_wait:
        return False
    for rtid, info in waits_by_thread().items():
        if ("branches" in info["objects"]
                and reg_wait["tid"] in info["blocking"]):
            prep_wait["tid"] = rtid
            return True
    return False


prep_blocked = wait_until(
    _prep_waiting,
    "T01 prepare waits on branches, blocked by registration thread")
log(f"T01 thread chain: ctl={ctl_tid} reg={reg_wait.get('tid')} "
    f"prep={prep_wait.get('tid')}")
release(ctl)
t_reg.join(30); t_prep.join(30)
s_reg, reg_body = reg["result"]
new_entry = q1("SELECT id FROM statutory_book_entries WHERE "
               "tenant_id=1 AND source_event_ref=%s",
               (f"PT01-S-{TAG}",))
s_ms, ms_body = (0, None)
if new_entry is not None:
    s_ms, ms_body = FIN.call(
        "POST", f"{G}/gap-dispositions/{disp01['id']}/mark-supplemented",
        {"supplement_entry_id": int(new_entry["id"])})
disp01_now = q1("SELECT disposition_status FROM "
                "closure_gap_dispositions WHERE id=%s", (disp01["id"],))
s_cl, closed = close(prep01["id"])
cl = closure_row(b, 2025)
check("T01 write transaction (not its confirm) held the branches "
      "common lock while blocked on the contract row by the ctl "
      "thread; prepare waited on branches blocked BY the write "
      "thread (thread-bound chain ctl->reg->prep); the supplement "
      "discharges a real pre-created gap disposition and the "
      "committed registration is inside the closed set",
      ok_wait and prep_blocked and s_reg == 201 and s_ms == 200
      and disp01_now["disposition_status"] == "SUPPLEMENTED"
      and s_cl == 200 and cl["status"] == "CLOSED"
      and int(cl["entry_count"]) == recorded_count(b, 2025) == 2,
      f"reg={s_reg} ms={s_ms} {ms_body} close={s_cl} "
      f"state={cl and cl['status']} count={cl and cl['entry_count']} "
      f"recorded={recorded_count(b, 2025)} chain=({ctl_tid},"
      f"{reg_wait.get('tid')},{prep_wait.get('tid')})")

# ================================================================ T02
# Frozen: no closure; prepare takes the common lock and commits;
# ordinary registration afterwards is rejected (PREPARED freeze).
log("=== T02 prepare-first, ordinary registration rejected ===")
b, p, c = fixture("PT02")
prep = prepare(b, 2026)
for kind in ("ORIGINAL", "CHANGE"):
    s, e = FIN.call("POST", f"{G}/book-entries", {
        "recorded_branch_id": b, "recorded_fiscal_year": 2026,
        "entry_kind": kind, "management_contract_id": c,
        "owner_party_id": p, "statutory_items": dict(FULL),
        "terms_version_id": terms_for(c, p),
        "source_event_ref": f"PT02-{kind}-{TAG}"})
    check(f"T02 PREPARED-first: {kind} registration rejected with the "
          "PREPARED freeze as the stated reason",
          s >= 400 and "閉鎖準備中" in detail_text(e), f"{s} {e}")

# ================================================================ T03
# Frozen: PREPARED exists; registration and finalize run
# concurrently; ordinary registrations must NOT succeed.  All frozen
# state conditions are exercised: ORIGINAL, CHANGE, SUPPLEMENT and
# CORRECTION each race an in-flight finalize (finalize is held
# mid-transaction by a barrier on a recorded entry row, so it holds
# the branches common lock while the registrations contend for it).
log("=== T03 PREPARED: every entry kind races an in-flight finalize ===")


def race_finalize(label, kind):
    b, p, c = fixture(label)
    seed_entry(b, 2025, c, p, f"{label}-SEED-{TAG}")
    seed = q1("SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
              "AND source_event_ref=%s", (f"{label}-SEED-{TAG}",))
    prep = prepare(b, 2025)
    ctl = hold_lock("statutory_book_entries", int(seed["id"]))
    t_cl, clbox = spawn(lambda: close(prep["id"], guest()))
    held = wait_until(lambda: lock_probe("branches", b),
                      f"T03-{kind} finalize holds branches lock")
    if kind == "SUPPLEMENT":
        fn = lambda: supplement(b, c, p, f"{label}-S-{TAG}")  # noqa: E731
    elif kind == "CORRECTION":
        def fn():
            payload = {
                "recorded_branch_id": b, "recorded_fiscal_year": 2025,
                "origin_branch_id": b, "origin_fiscal_year": 2025,
                "entry_kind": "CORRECTION",
                "corrects_entry_id": int(seed["id"]),
                "management_contract_id": c, "owner_party_id": p,
                "statutory_items": dict(FULL),
                "terms_version_id": terms_for(c, p),
                "source_event_ref": f"{label}-SEED-{TAG}",
                "correction_reason": "競合検証用訂正",
                "correction_event_ref": f"{label}-CE-{TAG}"}
            EXEC.call("POST", f"{G}/book-entries/confirm", payload)
            return FIN.call("POST", f"{G}/book-entries", payload)
    else:
        def fn():
            return FIN.call("POST", f"{G}/book-entries", {
                "recorded_branch_id": b, "recorded_fiscal_year": 2025,
                "entry_kind": kind, "management_contract_id": c,
                "owner_party_id": p, "statutory_items": dict(FULL),
                "terms_version_id": terms_for(c, p),
                "source_event_ref": f"{label}-{kind}-{TAG}"})
    t_rg, rgbox = spawn(fn)
    # Poll (bounded) until the racing registration is SEEN waiting
    # on the branches common lock -- a single fixed-point snapshot
    # can precede the request reaching its first lock.
    waits = []
    rg_waits_branch = False
    for _poll in range(200):
        waits = lock_waits_snapshot(f"T03-{kind} poll {_poll}")
        if any(r["OBJECT_NAME"] == "branches" for r in waits):
            rg_waits_branch = True
            break
        if "result" in rgbox:
            break
        time.sleep(0.05)
    rg_blocked = "result" not in rgbox
    release(ctl)
    t_cl.join(30); t_rg.join(30)
    s_close, _ = clbox["result"]
    s_rg, rg_body = rgbox["result"]
    cl = closure_row(b, 2025)
    rows = recorded_count(b, 2025)
    # R4 STRENGTHENING (signoff T03 = PARTIAL): the racing write's
    # outcome is asserted by SPECIFIC rejection category and by the
    # FINAL FACT SET (exact recorded refs / correction lineage), not
    # by a generic >=400.
    fact_rows = q("SELECT source_event_ref, entry_kind, "
                  "corrects_entry_id FROM statutory_book_entries "
                  "WHERE tenant_id=1 AND recorded_branch_id=%s "
                  "AND recorded_fiscal_year=2025", (b,))
    seed_ref = f"{label}-SEED-{TAG}"
    detail = detail_text(rg_body)
    if kind in ("ORIGINAL", "CHANGE"):
        category = ("閉鎖準備中" in detail) or ("既に確定" in detail)
        ok = (held and rg_blocked and rg_waits_branch
              and s_close == 200 and s_rg >= 400 and category
              and cl["status"] == "CLOSED" and rows == 1
              and [r["source_event_ref"] for r in fact_rows]
                  == [seed_ref]
              and int(cl["entry_count"]) == 1)
        why = "ordinary registration rejected with the PREPARED-freeze "              "or CLOSED category; final fact set is exactly the seed"
    elif kind == "SUPPLEMENT":
        if s_rg == 201:
            outcome = (rows == 2 and int(cl["entry_count"]) == 2
                       and sorted(r["source_event_ref"]
                                  for r in fact_rows)
                           == sorted([seed_ref, f"{label}-S-{TAG}"]))
            cat = "inside closed set with exact fact set"
        else:
            outcome = (s_rg >= 400 and "既に確定" in detail
                       and rows == 1 and int(cl["entry_count"]) == 1
                       and [r["source_event_ref"] for r in fact_rows]
                           == [seed_ref])
            cat = "CLOSED-category rejection, fact set unchanged"
        ok = (held and rg_blocked and rg_waits_branch
              and s_close == 200 and cl["status"] == "CLOSED" and outcome)
        why = f"protected supplement: {cat}"
    else:  # CORRECTION
        corr_rows = [r for r in fact_rows
                     if r["entry_kind"] == "CORRECTION"]
        if s_rg == 201:
            outcome = (rows == 2 and int(cl["entry_count"]) == 2
                       and len(corr_rows) == 1
                       and int(corr_rows[0]["corrects_entry_id"])
                           == int(seed["id"]))
            cat = "inside closed set, exactly one correction of the seed"
        else:
            outcome = (s_rg >= 400 and "既に確定" in detail
                       and rows == 1 and int(cl["entry_count"]) == 1
                       and not corr_rows)
            cat = "CLOSED-category rejection, no correction row"
        ok = (held and rg_blocked and rg_waits_branch
              and s_close == 200 and cl["status"] == "CLOSED" and outcome)
        why = f"protected correction: {cat}"
    check(f"T03-{kind} PREPARED + finalize race: {why}",
          ok, f"close={s_close} reg={s_rg} state={cl['status']} "
              f"count={cl['entry_count']} recorded={rows} "
              f"held={held} blocked={rg_blocked} "
              f"waits_branch={rg_waits_branch} body={rg_body}")


for _kind in ("ORIGINAL", "CHANGE", "SUPPLEMENT", "CORRECTION"):
    race_finalize(f"PT03{_kind[:4]}", _kind)

# ================================================================ T04
# Frozen DC-30: final closure vs new rows concurrently; after CLOSED
# no illegal new original row exists.  Competition point and the
# rejection reason are asserted strictly.
log("=== T04 DC-30 supplements racing finalize (strict reason) ===")
b, p, c = fixture("PT04")
seed_entry(b, 2025, c, p, f"PT04-SEED-{TAG}")
seed = q1("SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
          "AND source_event_ref=%s", (f"PT04-SEED-{TAG}",))
prep = prepare(b, 2025)
ctl = hold_lock("statutory_book_entries", int(seed["id"]))
t_cl, clbox = spawn(lambda: close(prep["id"], guest()))
held = wait_until(lambda: lock_probe("branches", b),
                  "T04 finalize holds branches lock")
t_s1, s1box = spawn(supplement, b, c, p, f"PT04-S1-{TAG}")
t_s2, s2box = spawn(supplement, b, c, p, f"PT04-S2-{TAG}",
                    "2025-08-02")
both_blocked = "result" not in s1box and "result" not in s2box
wait_on_branch = False
# R4 STRENGTHENING (signoff T04 = PARTIAL): each competing request
# is bound to a CONCRETE MySQL waiting thread -- the two supplement
# requests must appear as two DISTINCT requesting threads waiting on
# the branches common lock, and the finalize as a third distinct
# thread waiting on the seed entry row (held by ctl).
supp_threads = set()
fin_threads = set()
for _i in range(100):
    waits = lock_waits_snapshot(f"T04 contention poll {_i}")
    if any(r["OBJECT_NAME"] == "branches" for r in waits):
        wait_on_branch = True
    for rtid, info in waits_by_thread().items():
        if "branches" in info["objects"]:
            supp_threads.add(rtid)
        if "statutory_book_entries" in info["objects"]:
            fin_threads.add(rtid)
    if len(supp_threads) >= 2 and len(fin_threads) >= 1:
        break
    if _i in (10, 50, 99):
        for tr in q("SELECT trx_state, LEFT(trx_query, 90) AS qq "
                    "FROM information_schema.innodb_trx "
                    "WHERE trx_state='LOCK WAIT'"):
            log(f"  TRX-WAIT {tr}")
    if "result" in s1box and "result" in s2box:
        break
    time.sleep(0.2)
log(f"T04 waiting threads: supplements={sorted(supp_threads)} "
    f"finalize={sorted(fin_threads)}")
threads_bound = (len(supp_threads) >= 2 and len(fin_threads) >= 1
                 and not (supp_threads & fin_threads))
both_blocked = both_blocked and "result" not in s1box
release(ctl)
t_cl.join(30); t_s1.join(30); t_s2.join(30)
s_close, _ = clbox["result"]
cl = closure_row(b, 2025)
res = [s1box["result"], s2box["result"]]
check("T04/DC-30 contention point is the branches common lock, "
      "each racing supplement is bound to its own MySQL waiting "
      "thread (finalize on a third), and every racing supplement is "
      "rejected with the CLOSED reason; no post-close stray rows",
      held and both_blocked and wait_on_branch and threads_bound
      and s_close == 200
      and cl["status"] == "CLOSED"
      and all(s >= 400 and "既に確定" in detail_text(body)
              for s, body in res)
      and int(cl["entry_count"]) == recorded_count(b, 2025) == 1,
      f"close={s_close} supps={[s for s, _ in res]} "
      f"count={cl['entry_count']} recorded={recorded_count(b, 2025)} "
      f"bodies={[detail_text(x[1])[:120] for x in res]}")

# ================================================================ T05
# Frozen: registration transaction takes locks, then ROLLS BACK
# mid-write (fault injected AFTER the entry INSERT, at the audit
# write of the same transaction) -- no ghost book fact, nothing
# counted into any closure set.
log("=== T05 in-write fault injection: registration rolls back ===")
exe("DROP TRIGGER IF EXISTS r3b_fi_book_audit")
exe("CREATE TABLE IF NOT EXISTS r3b_fi_flags (k VARCHAR(64) PRIMARY KEY)")
exe("DELETE FROM r3b_fi_flags")
exe("""CREATE TRIGGER r3b_fi_book_audit BEFORE INSERT ON audit_logs
       FOR EACH ROW BEGIN
         IF NEW.action='g104.book_entries.create'
            AND EXISTS (SELECT 1 FROM r3b_fi_flags WHERE k='book') THEN
           SIGNAL SQLSTATE '45000'
             SET MESSAGE_TEXT='R3B FI book audit failure';
         END IF;
       END""")
trig = q1("SELECT TRIGGER_NAME AS n FROM information_schema.triggers "
          "WHERE TRIGGER_SCHEMA='sb_g104' AND "
          "TRIGGER_NAME='r3b_fi_book_audit'")
b, p, c = fixture("PT05")
exe("INSERT INTO r3b_fi_flags (k) VALUES ('book')")
pt05_payload = {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c,
    "owner_party_id": p, "statutory_items": dict(FULL),
    "terms_version_id": terms_for(c, p),
    "source_event_ref": f"PT05-{TAG}"}
s, e = FIN.call("POST", f"{G}/book-entries", pt05_payload)
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_book_audit")
ghost = int(q1("SELECT COUNT(*) AS n FROM statutory_book_entries "
               "WHERE tenant_id=1 AND source_event_ref=%s",
               (f"PT05-{TAG}",))["n"])
audits = int(q1("SELECT COUNT(*) AS n FROM audit_events WHERE "
                "action='g104.book_entries.create' AND reason LIKE %s",
                (f"%PT05-{TAG}%",))["n"])
audit_logs_n = int(q1(
    "SELECT COUNT(*) AS n FROM audit_logs WHERE "
    "action='g104.book_entries.create' AND detail LIKE %s",
    (f"%PT05-{TAG}%",))["n"])
# R4 STRENGTHENING (signoff T05 = PARTIAL): the failure must be
# attributable to the SPECIFIED injection point.  The API surfaces a
# trigger SIGNAL (SQLSTATE 45000) as HTTP 500 -- a business
# rejection (M21 predicate, permission, validation) would be a 4xx
# with a reason body.  Attribution is completed by the differential
# below: the IDENTICAL request succeeds once the FI flag is cleared,
# which excludes every upstream rejection cause.  Rollback scope is
# asserted over ALL side-effect tables of the registration
# transaction (book entries, audit_events, audit_logs).
check("T05 fault injected mid-write (after entry INSERT, at the "
      "audit write) rolls the whole registration transaction back: "
      "HTTP 500 from the named trigger (not a 4xx business "
      "rejection), no ghost row, no audit fact in audit_events or "
      "audit_logs",
      trig is not None and s == 500 and ghost == 0 and audits == 0
      and audit_logs_n == 0,
      f"status={s} ghost={ghost} audits={audits} "
      f"audit_logs={audit_logs_n} trig={trig} body={e}")
s_ok, ok_body = FIN.call("POST", f"{G}/book-entries", pt05_payload)
ghost2 = int(q1("SELECT COUNT(*) AS n FROM statutory_book_entries "
                "WHERE tenant_id=1 AND source_event_ref=%s",
                (f"PT05-{TAG}",))["n"])
check("T05 differential: the identical registration succeeds (201, "
      "exactly one row) once the FI flag is cleared -- the 500 above "
      "was caused by the injected audit point, not by an upstream "
      "M21/permission/validation rejection",
      s_ok == 201 and ghost2 == 1,
      f"status={s_ok} rows={ghost2} body={ok_body}")

# ================================================================ T06
# Frozen: prepare/finalize transaction takes locks, then ROLLS BACK
# mid-write -- the export stored_files row is written BEFORE the
# closure UPDATE inside the finalize transaction; a fault at the
# closure UPDATE must roll back BOTH (no wrong CLOSED state, no
# incomplete closure fact, no orphan export fact).
log("=== T06 in-write fault injection: finalize rolls back ===")
exe("DROP TRIGGER IF EXISTS r3b_fi_closure_upd")
exe("""CREATE TRIGGER r3b_fi_closure_upd BEFORE UPDATE
       ON statutory_book_closures FOR EACH ROW BEGIN
         IF NEW.status='CLOSED'
            AND EXISTS (SELECT 1 FROM r3b_fi_flags WHERE k='closure')
         THEN
           SIGNAL SQLSTATE '45000'
             SET MESSAGE_TEXT='R3B FI closure update failure';
         END IF;
       END""")
trig6 = q1("SELECT TRIGGER_NAME AS n FROM information_schema.triggers "
           "WHERE TRIGGER_SCHEMA='sb_g104' AND "
           "TRIGGER_NAME='r3b_fi_closure_upd'")
b, p, c = fixture("PT06")
seed_entry(b, 2025, c, p, f"PT06-SEED-{TAG}")
prep = prepare(b, 2025)
cl_before = closure_row(b, 2025)
fileset_before = closure_fileset()
physet_before = closure_physet()
exe("INSERT INTO r3b_fi_flags (k) VALUES ('closure')")
s_c, closed = close(prep["id"])
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_closure_upd")
cl = closure_row(b, 2025)
close_audits = int(q1(
    "SELECT COUNT(*) AS n FROM audit_events WHERE "
    "action='g104.book_closures.close' AND object_type="
    "'statutory_book_closures' AND object_id=%s AND "
    "result='SUCCEEDED'", (prep["id"],))["n"])
# R4 STRENGTHENING (signoff T06 = PARTIAL): FULL rollback scope --
# the closure row is byte-identical to its pre-attempt snapshot
# (status, export_file_id, export_hash, entry_count, version), the
# stored_files FULL set and the physical file set are unchanged,
# and no successful close audit exists.  Attribution: HTTP 500 from
# the named UPDATE trigger + the differential retry below.
same_row = all(cl[k] == cl_before[k] for k in
               ("status", "export_file_id", "export_hash",
                "entry_count", "version", "original_set_hash"))
check("T06 fault injected mid-finalize (at the CLOSED update, after "
      "the export insert) rolls EVERYTHING back: closure row "
      "identical to the pre-attempt snapshot, full stored_files set "
      "and physical set unchanged, no close audit",
      trig6 is not None and s_c == 500 and same_row
      and closure_fileset() == fileset_before
      and closure_physet() == physet_before and close_audits == 0,
      f"close={s_c} state={cl['status']} export={cl['export_file_id']} "
      f"audits={close_audits}")
s_c2, closed2 = close(prep["id"])
cl2 = closure_row(b, 2025)
check("T06 differential: the identical finalize succeeds once the "
      "FI flag is cleared -- the 500 was the injected closure-update "
      "point, not an upstream rejection",
      s_c2 == 200 and cl2["status"] == "CLOSED",
      f"retry={s_c2} state={cl2['status']}")


# ================================================================ T07
# Frozen: two finalize requests at once -> at most one effective
# final closure.  R2 residual: verify exactly ONE export and exactly
# ONE successful close audit effect (not just one closure row).
log("=== T07 two concurrent finalizes: exactly one effect ===")
b, p, c = fixture("PT07")
seed_entry(b, 2025, c, p, f"PT07-SEED-{TAG}")
seed = q1("SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
          "AND source_event_ref=%s", (f"PT07-SEED-{TAG}",))
prep = prepare(b, 2025)
fileset_before = closure_fileset()
physet_before = closure_physet()
ctl = hold_lock("statutory_book_entries", int(seed["id"]))
t1, box1 = spawn(close, prep["id"], guest())
t2, box2 = spawn(close, prep["id"], guest())
held = wait_until(lambda: lock_probe("branches", b),
                  "T07 a finalize holds branches lock")
time.sleep(1.0)
lock_waits_snapshot("T07 both finalizes in flight")
release(ctl)
t1.join(30); t2.join(30)
outs = [box1["result"], box2["result"]]
cl = closure_row(b, 2025)
# R4 / N11 (signoff T07 = PARTIAL, explicit evidence defect): the R3
# leg counted stored_files BY PRIMARY KEY (id = export_file_id),
# which proves only that the bound row exists -- it cannot detect a
# second export generated by the losing finalize.  This leg asserts
# the FULL export set difference: the stored_files closure set and
# the physical file set each gain EXACTLY ONE member, and that
# member is the row bound to closure.export_file_id.
fileset_after = closure_fileset()
physet_after = closure_physet()
new_file_ids = set(fileset_after) - set(fileset_before)
new_phys = physet_after - physet_before
bound_key = (fileset_after.get(cl["export_file_id"]) or {}).get(
    "storage_key") or ""
n_close_audits = int(q1(
    "SELECT COUNT(*) AS n FROM audit_events WHERE "
    "action='g104.book_closures.close' AND object_type="
    "'statutory_book_closures' AND object_id=%s AND result='SUCCEEDED'",
    (prep["id"],))["n"])
check("T07 concurrent finalizes produce exactly one closure effect "
      "over the FULL export set (N11): stored_files closure set and "
      "physical set each gain exactly one member -- the bound "
      "export -- plus one CLOSED row and one successful close audit; "
      "both callers observe the same export_file_id",
      held and all(s == 200 for s, _ in outs)
      and cl["status"] == "CLOSED"
      and new_file_ids == {cl["export_file_id"]}
      and new_phys == {bound_key.split("/")[-1]}
      and n_close_audits == 1
      and all(body.get("export_file_id") == cl["export_file_id"]
              for _, body in outs),
      f"outs={[s for s, _ in outs]} audits={n_close_audits} "
      f"export={cl['export_file_id']} new_ids={new_file_ids} "
      f"new_phys={new_phys}")

# ================================================================ T08
# Frozen: export generation failure -> must NOT enter CLOSED.
# Fault is injected at the export stored_files INSERT inside the
# finalize transaction (the export generation point itself).
# (The independent FI-1..FI-4 harness raw log is delivered
# separately as protocol-fi.log.)
log("=== T08 export generation failure: no CLOSED ===")
exe("DROP TRIGGER IF EXISTS r3b_fi_export_ins")
exe("""CREATE TRIGGER r3b_fi_export_ins BEFORE INSERT ON stored_files
       FOR EACH ROW BEGIN
         IF NEW.storage_key LIKE 'g104/closures/%%'
            AND EXISTS (SELECT 1 FROM r3b_fi_flags WHERE k='export')
         THEN
           SIGNAL SQLSTATE '45000'
             SET MESSAGE_TEXT='R3B FI export generation failure';
         END IF;
       END""")
trig8 = q1("SELECT TRIGGER_NAME AS n FROM information_schema.triggers "
           "WHERE TRIGGER_SCHEMA='sb_g104' AND "
           "TRIGGER_NAME='r3b_fi_export_ins'")
# --- leg A: metadata INSERT fault at the export stored_files row.
b, p, c = fixture("PT08")
seed_entry(b, 2025, c, p, f"PT08-SEED-{TAG}")
prep = prepare(b, 2025)
fileset_before = closure_fileset()
physet_before = closure_physet()
exe("INSERT INTO r3b_fi_flags (k) VALUES ('export')")
s_c, closed = close(prep["id"])
exe("DELETE FROM r3b_fi_flags")
cl = closure_row(b, 2025)
check("T08-A export metadata INSERT fault (named trigger on "
      "stored_files): HTTP 500, closure stays PREPARED, full "
      "stored_files set and physical set unchanged",
      trig8 is not None and s_c == 500 and cl["status"] == "PREPARED"
      and cl["export_file_id"] is None
      and closure_fileset() == fileset_before
      and closure_physet() == physet_before,
      f"close={s_c} state={cl['status']} body={closed}")
s_c2, closed2 = close(prep["id"])
cl = closure_row(b, 2025)
check("T08-A differential: with the trigger still installed but the "
      "flag cleared, the identical finalize succeeds -- the failure "
      "was the injected INSERT point",
      s_c2 == 200 and cl["status"] == "CLOSED",
      f"retry={s_c2} state={cl['status']}")
exe("DROP TRIGGER IF EXISTS r3b_fi_export_ins")
# --- leg B: REAL generation failure, independent of the metadata
# INSERT -- the export payload build / tmp-file write point is
# broken by displacing the closures storage directory with a
# regular file, so generation fails BEFORE any stored_files INSERT
# is attempted (no FI trigger is installed in this leg).  The
# independent FI harness (g104_rw6_fault_injection.py FI-3,
# delivered as protocol-fi.log) proves the same generation point at
# function level: audit fault after generation and publish (link)
# fault both leave no committed export fact.
b, p, c = fixture("PT08B")
seed_entry(b, 2025, c, p, f"PT08B-SEED-{TAG}")
prep = prepare(b, 2025)
fileset_before = closure_fileset()
clos_dir = "/app/attachments/g104/closures"
bak_dir = clos_dir + ".r4b-bak"
displaced = False
if os.path.isdir(clos_dir):
    os.rename(clos_dir, bak_dir)
    displaced = True
with open(clos_dir, "wb") as fh:
    fh.write(b"R4B generation-point displacement")
try:
    s_g, closed_g = close(prep["id"])
finally:
    os.unlink(clos_dir)
    if displaced:
        os.rename(bak_dir, clos_dir)
cl = closure_row(b, 2025)
check("T08-B real export GENERATION failure (storage displaced, no "
      "metadata trigger installed): finalize fails, closure stays "
      "PREPARED, no export fact in the full stored_files set",
      s_g == 500 and cl["status"] == "PREPARED"
      and cl["export_file_id"] is None
      and closure_fileset() == fileset_before,
      f"close={s_g} state={cl['status']} body={closed_g}")
s_g2, closed_g2 = close(prep["id"])
cl = closure_row(b, 2025)
chain_ok, chain_detail = export_hash_chain(cl)
check("T08-B differential: after restoring the storage directory "
      "the identical finalize succeeds and the export hash chain "
      "(physical bytes = stored sha256 = closure export_hash) holds",
      s_g2 == 200 and cl["status"] == "CLOSED" and chain_ok,
      f"retry={s_g2} state={cl['status']} chain={chain_detail}")

# ================================================================ T09
# Frozen: lawful retry after an export failure -> success forms
# exactly ONE valid closure fact.  R2 residual: assert exactly one
# persisted closure effect, export_file_id identity, no duplicates.
log("=== T09 retry after failure: exactly one persisted effect ===")
b, p, c = fixture("PT09")
seed_entry(b, 2025, c, p, f"PT09-SEED-{TAG}")
prep = prepare(b, 2025)
exe("DROP TRIGGER IF EXISTS r3b_fi_export_ins")
exe("""CREATE TRIGGER r3b_fi_export_ins BEFORE INSERT ON stored_files
       FOR EACH ROW BEGIN
         IF NEW.storage_key LIKE 'g104/closures/%%'
            AND EXISTS (SELECT 1 FROM r3b_fi_flags WHERE k='export')
         THEN
           SIGNAL SQLSTATE '45000'
             SET MESSAGE_TEXT='R3B FI export generation failure';
         END IF;
       END""")
fileset_t09 = closure_fileset()
physet_t09 = closure_physet()
exe("INSERT INTO r3b_fi_flags (k) VALUES ('export')")
s_c1, _ = close(prep["id"])
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_export_ins")
# R4 STRENGTHENING (signoff T09 = PARTIAL): the FAILED attempt is
# asserted side-effect-free over the full sets BEFORE the retry, and
# the successful retry is verified by the complete hash chain
# (physical bytes = stored sha256 = closure export_hash = size).
mid_clean = (closure_fileset() == fileset_t09
             and closure_physet() == physet_t09
             and closure_row(b, 2025)["status"] == "PREPARED")
s_c2, closed = close(prep["id"])
cl = closure_row(b, 2025)
n_export_rows = int(q1(
    "SELECT COUNT(*) AS n FROM stored_files WHERE tenant_id=1 AND "
    "storage_key LIKE %s", (f"g104/closures/{prep['id']}-%",))["n"])
n_close_audits = int(q1(
    "SELECT COUNT(*) AS n FROM audit_events WHERE "
    "action='g104.book_closures.close' AND object_type="
    "'statutory_book_closures' AND object_id=%s AND result='SUCCEEDED'",
    (prep["id"],))["n"])
new_ids = set(closure_fileset()) - set(fileset_t09)
new_phys = closure_physet() - physet_t09
chain_ok, chain_detail = export_hash_chain(cl)
check("T09 failed finalize then lawful retry: failed attempt left "
      "no side effect in the full stored/physical sets; retry forms "
      "exactly one persisted closure effect (one export row bound "
      "to export_file_id, one close audit, entry_count equals the "
      "recorded set, full physical content hash chain holds)",
      s_c1 == 500 and mid_clean and s_c2 == 200
      and cl["status"] == "CLOSED"
      and n_export_rows == 1 and n_close_audits == 1
      and new_ids == {cl["export_file_id"]} and len(new_phys) == 1
      and closed.get("export_file_id") == cl["export_file_id"]
      and int(cl["entry_count"]) == recorded_count(b, 2025)
      and chain_ok,
      f"first={s_c1} retry={s_c2} exports={n_export_rows} "
      f"audits={n_close_audits} export_id={cl['export_file_id']} "
      f"chain={chain_detail}")

# ================================================================ T10
# Frozen: retry after CLOSED -> idempotent return or explicit
# refusal, never a second closure.  R2 residual: export_file_id
# identity and absence of duplicate side effects are asserted.
log("=== T10 re-close after CLOSED: idempotent, no side effects ===")
b, p, c = fixture("PT10")
seed_entry(b, 2025, c, p, f"PT10-SEED-{TAG}")
prep = prepare(b, 2025)
s1, cl1 = close(prep["id"])
hash1 = closure_row(b, 2025)["original_set_hash"]
fileset_t10 = closure_fileset()
physet_t10 = closure_physet()
s2, cl2 = close(prep["id"])
cl = closure_row(b, 2025)
n_export_rows = int(q1(
    "SELECT COUNT(*) AS n FROM stored_files WHERE tenant_id=1 AND "
    "storage_key LIKE %s", (f"g104/closures/{prep['id']}-%",))["n"])
n_close_audits = int(q1(
    "SELECT COUNT(*) AS n FROM audit_events WHERE "
    "action='g104.book_closures.close' AND object_type="
    "'statutory_book_closures' AND object_id=%s AND result='SUCCEEDED'",
    (prep["id"],))["n"])
chain_ok, chain_detail = export_hash_chain(cl)
check("T10 second close of a CLOSED closure returns the same "
      "export_file_id and original_set_hash, with no new export row "
      "and no new close audit; the FULL stored_files and physical "
      "export sets are byte-identical before/after the re-close and "
      "the physical content hash chain holds",
      s1 == 200 and s2 == 200
      and cl1["export_file_id"] == cl2["export_file_id"]
      == cl["export_file_id"]
      and cl2["export_hash"] == cl["export_hash"]
      and cl["original_set_hash"] == hash1
      and n_export_rows == 1 and n_close_audits == 1
      and closure_fileset() == fileset_t10
      and closure_physet() == physet_t10
      and chain_ok,
      f"s1={s1} s2={s2} exports={n_export_rows} audits={n_close_audits} "
      f"chain={chain_detail}")

# ================================================================ T11
# Frozen: parallel operations on different branch/year must not
# cross-contaminate closure sets nor wrongly block lawful work.
# R2 residual: REAL parallelism -- branch A finalize is held
# in-flight (barrier on its branch row) while branch B registration
# AND branch B finalize both complete.
log("=== T11 different branch/year truly in parallel ===")
ba, pa, ca = fixture("PT11A")
seed_entry(ba, 2025, ca, pa, f"PT11A-SEED-{TAG}")
prepa = prepare(ba, 2025)
bb, pb, cb = fixture("PT11B")
seed_entry(bb, 2025, cb, pb, f"PT11B-SEED-{TAG}")
ctl = hold_lock("branches", ba)
t_a, abox = spawn(close, prepa["id"])
# R4 STRENGTHENING (signoff T11 = PARTIAL): A's specific waiting
# point is proven by LOCK-WAIT OBSERVATION, not by "not returned
# after a fixed sleep": poll data_lock_waits/data_locks until a
# thread is SEEN waiting on the branches row of branch A, blocked
# by the ctl thread; capture that thread id and re-verify the SAME
# thread is still waiting after branch B's work has completed.
ctl_tid = ps_thread_id(ctl)
a_wait = {}


def _a_waiting():
    for rtid, info in waits_by_thread().items():
        if ("branches" in info["objects"]
                and ctl_tid in info["blocking"]):
            a_wait["tid"] = rtid
            return True
    return False


a_blocked = wait_until(_a_waiting,
                       "T11 A finalize seen waiting on branches(A)")
s_eb, eb = FIN.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": bb, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": cb,
    "owner_party_id": pb, "statutory_items": dict(FULL),
    "terms_version_id": terms_for(cb, pb),
    "source_event_ref": f"PT11B-E-{TAG}"})
prepb = prepare(bb, 2025)
s_cb, closedb = close(prepb["id"])
a_still_waiting = ("tid" in a_wait and any(
    rtid == a_wait["tid"] and "branches" in info["objects"]
    for rtid, info in waits_by_thread().items()))
b_done_while_a_blocked = "result" not in abox and a_still_waiting
log(f"T11 A waiting thread={a_wait.get('tid')} ctl={ctl_tid} "
    f"still_waiting_after_B={a_still_waiting}")
release(ctl)
t_a.join(30)
s_ca, closeda = abox["result"]
cla = closure_row(ba, 2025)
clb = closure_row(bb, 2025)
check("T11 while branch A's finalize is blocked on its own branch "
      "lock, branch B registration and finalize complete; closure "
      "sets stay branch-pure (A count=its 1 row, B count=its 1 "
      "recorded-2025 row)",
      a_blocked and b_done_while_a_blocked and s_eb == 201
      and s_cb == 200 and s_ca == 200
      and int(cla["entry_count"]) == recorded_count(ba, 2025) == 1
      and int(clb["entry_count"]) == recorded_count(bb, 2025) == 1,
      f"A close={s_ca} B entry={s_eb} B close={s_cb} "
      f"Acount={cla and cla['entry_count']} Bcount={clb and clb['entry_count']}")

# ================================================================ T12
# Frozen: integrity revalidation inside the final closure
# transaction -- an undisposed gap forbids CLOSED.
# DEPENDENCY NOTE (disclosed): this leg runs under the CURRENT M21
# source predicate.  The M21 predicate itself is being reworked in
# parallel by the A cluster (S3-R2-03); T12 here proves the closure
# transaction consumes the predicate + gap set atomically, under
# whatever predicate version is deployed.
log("=== T12 closure integrity revalidation (M21 predicate: current) ===")
b, p, c = fixture("PT12")
cm = clone_row("management_contracts", 2,
               {"contract_code": f"'G104-MC-PT12M-{TAG}'",
                "status": "'ACTIVE'", "owner_party_id": str(p),
                "principal_party_id": str(p), "payee_party_id": str(p)},
               "contract_code", f"G104-MC-PT12M-{TAG}")
exe("UPDATE management_contracts SET branch_id=%s, "
    "start_date='2025-06-01', end_date=NULL WHERE id=%s", (b, cm))
prep = prepare(b, 2025)
fileset_t12 = closure_fileset()
s_c, closed = close(prep["id"])
cl = closure_row(b, 2025)
check("T12 undisposed missing fact blocks the finalize inside the "
      "closure transaction (closure stays PREPARED, no export side "
      "effect) [M21 predicate dependency: A cluster S3-R3-03 is "
      "reworking the predicate in parallel; this leg runs the "
      "CURRENT tree predicate and must be re-run on the merged tree]",
      s_c >= 400 and cl["status"] == "PREPARED"
      and cl["export_file_id"] is None
      and closure_fileset() == fileset_t12
      and f"CONTRACT:{cm}" in detail_text(closed),
      f"close={s_c} state={cl['status']} body={closed}")

# ----------------------------------------------------------------
# T12-W (R5 strengthening, S3-R4-05 / R5-N12): the original T12 leg
# above proves only that a MISSING contract fact blocks the
# finalize.  R5-N12 additionally requires proof that a row whose
# recorded values are complete in shape but WRONG against their
# actual authoritative source is blocked inside the closure
# transaction.  Construction (dedicated to this leg): the row is
# bound to the SAME real terms document as every other fixture
# (terms_for states 受託業務内容 = "維持管理・清掃" verbatim), but
# the row itself records the business as the list
# ["維持管理・清掃", "未約定の追加業務"] -- the authoritative
# business PLUS an extra item no source states.  This is exactly
# the R4-M21-05 / R5-N10 shape: the R4 predicate accepted
# containment (source_business in meaningful); the R5 A-cluster
# predicate (S3-R4-03-05) requires exact set equality, so this leg
# is the protocol-level differential evidence for that fix.
#   W1: the wrong-source row is blocked INSIDE the closure
#       transaction -- close fails, the closure stays PREPARED,
#       no export/file side effect, the recorded row set and the
#       row's stored items are untouched, and the rejection names
#       the offending row (ENTRY:<id>).
#   W2: item attribution -- the identical statutory predicate,
#       exercised through the actual registration surface on a
#       fresh unprepared branch (recorded in the current open
#       year 2026, so no ended-year or freeze category can mask
#       the items verdict), names 受託業務内容 as the ONLY
#       unproven item of the wrong payload (the other five items
#       are proven by the same bound sources), and the
#       source-corrected payload registers successfully (201).
#   W3: differential -- correcting ONLY the business item of the
#       stored row to the authoritative value lets the SAME
#       closure close successfully.
log("=== T12-W wrong-source row blocked at closure (R5-N12) ===")
bw, pw, cw = fixture("PT12W")
WRONG = dict(FULL)
WRONG["受託業務内容"] = ["維持管理・清掃", "未約定の追加業務"]
seed_entry(bw, 2025, cw, pw, f"PT12W-SEED-{TAG}", items=WRONG)
wid = int(q1("SELECT id FROM statutory_book_entries WHERE "
             "tenant_id=1 AND source_event_ref=%s",
             (f"PT12W-SEED-{TAG}",))["id"])
prep_w = prepare(bw, 2025)
fileset_w = closure_fileset()
s_w, closed_w = close(prep_w["id"])
clw = closure_row(bw, 2025)
wrow_after = q1("SELECT statutory_items FROM statutory_book_entries "
                "WHERE tenant_id=1 AND id=%s", (wid,))
check("T12-W1 complete-shaped but source-wrong book row (entrusted "
      "business carries an extra item the bound terms document "
      "does not state) is blocked inside the closure transaction: "
      "close fails, closure stays PREPARED, no export side effect, "
      "recorded row set and stored items untouched, rejection "
      "names the offending row ENTRY:<id> [R5-N12 / R4-M21-05]",
      s_w >= 400 and clw["status"] == "PREPARED"
      and clw["export_file_id"] is None
      and closure_fileset() == fileset_w
      and recorded_count(bw, 2025) == 1
      and "未約定の追加業務" in (wrow_after["statutory_items"] or "")
      and f"ENTRY:{wid}" in detail_text(closed_w),
      f"close={s_w} state={clw['status']} body={closed_w}")
ba2, pa2, ca2 = fixture("PT12A")
wrong_payload = {
    "recorded_branch_id": ba2, "recorded_fiscal_year": 2026,
    "origin_branch_id": ba2, "origin_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": ca2,
    "owner_party_id": pa2, "statutory_items": dict(WRONG),
    "terms_version_id": terms_for(ca2, pa2),
    "source_event_ref": f"PT12A-WRONG-{TAG}"}
s_aw, body_aw = FIN.call("POST", f"{G}/book-entries", wrong_payload)
right_payload = dict(wrong_payload)
right_payload["statutory_items"] = dict(FULL)
right_payload["source_event_ref"] = f"PT12A-RIGHT-{TAG}"
s_ar, body_ar = FIN.call("POST", f"{G}/book-entries", right_payload)
aw_text = detail_text(body_aw)
check("T12-W2 item attribution: the statutory predicate names "
      "受託業務内容 as the ONLY unproven item of the wrong-source "
      "payload (the other five items are proven by the same bound "
      "sources) and the source-corrected payload registers (201)",
      s_aw == 422 and "受託業務内容" in aw_text
      and "締結年月日" not in aw_text
      and "対象住宅" not in aw_text
      and "報酬の額" not in aw_text
      and "特約・参考事項" not in aw_text
      and "委託者名" not in aw_text
      and s_ar == 201,
      f"wrong_register={s_aw} body={body_aw} "
      f"right_register={s_ar} body={body_ar}")
exe("UPDATE statutory_book_entries SET statutory_items=%s "
    "WHERE tenant_id=1 AND id=%s",
    (json.dumps(FULL, ensure_ascii=False), wid))
s_w3, closed_w3 = close(prep_w["id"])
clw3 = closure_row(bw, 2025)
check("T12-W3 differential: after ONLY the source-wrong business "
      "item of the stored row is corrected to the authoritative "
      "value, the SAME closure closes successfully (CLOSED, "
      "export issued, entry_count=1)",
      s_w3 == 200 and clw3["status"] == "CLOSED"
      and clw3["export_file_id"] is not None
      and int(clw3["entry_count"]) == 1,
      f"close={s_w3} state={clw3['status']} body={closed_w3}")

# ================================================================ DL
# The signoff's static deadlock scenario, established
# DETERMINISTICALLY in both directions:
#  DL-1: correction txn (new order: branches -> contract -> target)
#        vs closure txn (branches -> entries).  The correction is
#        held mid-transaction on the target row; the closure waits
#        on the branch lock; releasing the barrier lets BOTH finish
#        with no 1213 deadlock / concurrency-conflict.
#  DL-2: discriminating direction -- while an external session holds
#        the branch lock, an in-flight correction must hold NO
#        target-row lock yet (probe succeeds).  Under the OLD order
#        (target before branches) the probe would fail.
log("=== DL-1 correction vs closure deterministic interleaving ===")
b, p, c = fixture("PDL1")
seed_entry(b, 2025, c, p, f"PDL1-SEED-{TAG}")
seed = q1("SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
          "AND source_event_ref=%s", (f"PDL1-SEED-{TAG}",))
prep = prepare(b, 2025)
# R4 fixture alignment (disclosed, single-point fix 3, second
# layer): the correction is recorded in the CURRENT open fiscal
# year (2026), not in the ended origin year 2025.  Under the frozen
# S3-R3-01 rule (N02) an ended year under PREPARED accepts a
# correction only when it binds to an ACTUAL gap disposition for
# the target entry, and a disposition for a complete entry cannot
# be created (its creation refuses complete rows) -- the lawful
# construction is the S3-R2-01 residual-2 discipline: the recorded
# year of a correction is the year the correcting act occurs.
# The lock-order experiment itself is unchanged.
corr_payload = {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "origin_branch_id": b, "origin_fiscal_year": 2025,
    "entry_kind": "CORRECTION", "corrects_entry_id": int(seed["id"]),
    "management_contract_id": c, "owner_party_id": p,
    "statutory_items": dict(FULL),
    "terms_version_id": terms_for(c, p),
    "source_event_ref": f"PDL1-SEED-{TAG}",
    "correction_reason": "死锁交错検証用訂正",
    "correction_event_ref": f"PDL1-CE-{TAG}"}
s_cf, cf_body = EXEC.call("POST", f"{G}/book-entries/confirm", corr_payload)
assert s_cf == 200, (s_cf, cf_body)
ctl = hold_lock("statutory_book_entries", int(seed["id"]))
t_a, abox = spawn(lambda: FIN.call("POST", f"{G}/book-entries", corr_payload))
corr_holds_branch = wait_until(
    lambda: lock_probe("branches", b),
    "DL-1 correction holds branches lock while waiting for target row")
lock_waits_snapshot("DL-1 correction in flight")
t_b, bbox = spawn(lambda: close(prep["id"], guest()))
time.sleep(1.0)
close_blocked = "result" not in bbox
lock_waits_snapshot("DL-1 correction + closure in flight")
release(ctl)
t_a.join(30); t_b.join(30)
s_a, body_a = abox["result"]
s_b, body_b = bbox["result"]
conflict_marker = "同時に変更されています"
check("DL-1 signoff interleaving (correction holds target-wait with "
      "branch lock held; closure waits on branch lock): after the "
      "barrier both transactions finish, correction committed, no "
      "1213 deadlock / concurrency conflict on either side",
      corr_holds_branch and close_blocked and s_a == 201
      and conflict_marker not in detail_text(body_a)
      and conflict_marker not in detail_text(body_b)
      and s_b in (200, 400, 409, 422),
      f"corr={s_a} close={s_b} closebody={detail_text(body_b)[:160]}")

log("=== DL-2 branch held externally: correction holds no target lock ===")
b, p, c = fixture("PDL2")
seed_entry(b, 2025, c, p, f"PDL2-SEED-{TAG}")
seed = q1("SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
          "AND source_event_ref=%s", (f"PDL2-SEED-{TAG}",))
# FIXTURE ALIGNMENT (R3 cross-cluster fix, disclosed): the correction
# below specifies recorded_fiscal_year=2025 explicitly.  Under the
# frozen S3-R2-01 residual-2 rule an ended year accepts a directly
# specified CORRECTION/SUPPLEMENT only inside its PREPARED
# gap-discharge window; the original DL-2 construction had no closure
# at all, so on the merged tree the correction was lawfully refused
# (422) for a reason unrelated to the lock order under test.  DL-1
# already constructs its correction inside a PREPARED window; DL-2
# now does the same.  The lock-order experiment itself (branch lock
# held externally, correction must hold neither target nor contract
# lock) is unchanged.
prepare(b, 2025)
corr_payload = {
    # R4 fixture alignment (disclosed, single-point fix 3, second
    # layer): recorded in the CURRENT open fiscal year (2026) for
    # the same N02 / S3-R2-01 residual-2 reason as DL-1 above; the
    # PREPARED window constructed above remains in place and the
    # lock-order experiment is unchanged.
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "origin_branch_id": b, "origin_fiscal_year": 2025,
    "entry_kind": "CORRECTION", "corrects_entry_id": int(seed["id"]),
    "management_contract_id": c, "owner_party_id": p,
    "statutory_items": dict(FULL),
    "terms_version_id": terms_for(c, p),
    "source_event_ref": f"PDL2-SEED-{TAG}",
    "correction_reason": "死锁交错検証用訂正2",
    "correction_event_ref": f"PDL2-CE-{TAG}"}
s_cf, cf_body = EXEC.call("POST", f"{G}/book-entries/confirm", corr_payload)
assert s_cf == 200, (s_cf, cf_body)
ctl = hold_lock("branches", b)
t_a, abox = spawn(lambda: FIN.call("POST", f"{G}/book-entries", corr_payload))
# Deterministic observation point (not a fixed sleep): poll until
# the correction transaction is SEEN waiting on the branches lock
# (its first lock under the unified order; its last lock under the
# old order) or the target row becomes locked (old-order evidence).
branch_wait_seen = False
for _i in range(100):
    waits = q("SELECT OBJECT_NAME FROM "
              "performance_schema.data_locks "
              "WHERE LOCK_STATUS='WAITING'")
    if any(w["OBJECT_NAME"] == "branches" for w in waits):
        branch_wait_seen = True
        break
    if "result" in abox:
        break
    time.sleep(0.2)
log(f"DL-2 correction observed waiting on branches lock: "
    f"{branch_wait_seen}")
corr_in_flight = "result" not in abox
target_free = not lock_probe("statutory_book_entries", int(seed["id"]))
contract_free = not lock_probe("management_contracts", c)
lock_waits_snapshot("DL-2 correction blocked at branches (first lock)")
release(ctl)
t_a.join(30)
s_a, body_a = abox["result"]
check("DL-2 unified order proven: with the branches lock held "
      "externally, the in-flight correction holds NEITHER the target "
      "entry lock NOR the contract lock (both probes succeed) -- "
      "under the old order the target probe would fail; after "
      "release the correction commits cleanly",
      branch_wait_seen and corr_in_flight and target_free
      and contract_free and s_a == 201,
      f"corr={s_a} target_free={target_free} contract_free={contract_free}")

# ================================================================ REOPEN
# S3-R2-04 product leg: lawful reopen conditions (see verify-r3b.md
# for the disclosed construction rule).
log("=== REOPEN lawful-reopen confirmation discipline ===")
b, p, c = fixture("PRPN")
exe("UPDATE management_contracts SET branch_id=%s, "
    "start_date='2025-06-01', end_date=NULL WHERE id=%s", (b, c))
s_d, disp = FIN.call("POST", f"{G}/gap-dispositions", {
    "branch_id": b, "fiscal_year": 2025, "fact_ref": f"CONTRACT:{c}",
    "gap_reason": "再開検証用", "supplement_plan": "補記予定"})
assert s_d == 201, (s_d, disp)
s_f, fin = FIN.call("POST", f"{G}/gap-dispositions/{disp['id']}/final",
                    {"final_disposition_basis": "当初最終処置根拠R3B"})
assert s_f == 200, (s_f, fin)
# evidence file: real stored_files row + physical bytes in the app
# container attachment storage.
import hashlib as _hl
content = b"R3B reopen evidence\n"
digest = _hl.sha256(content).hexdigest()
key = f"g104/test/reopen-ev-{TAG}.pdf"
exe("INSERT INTO stored_files (tenant_id, storage_key, original_name, "
    "mime_type, size_bytes, sha256, uploaded_by, status, created_by, "
    "updated_by) VALUES (1, %s, 'reopen-ev.pdf', 'application/pdf', %s, "
    "%s, 4, 'ACTIVE', 4, 4)", (key, len(content), digest))
ev_id = int(q1("SELECT id FROM stored_files WHERE storage_key=%s",
               (key,))["id"])
path = os.path.join("/app/attachments", key)
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "wb") as fh:
    fh.write(content)
basis = "新たな補記事実が判明したため再開"
s1, e1 = FIN.call("POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
                  {"reopen_basis": basis})
s2, e2 = FIN.call("POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
                  {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
s3, e3 = EXEC.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen-confirm",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
s4, e4 = EXEC.call("POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
                   {"reopen_basis": basis,
                    "reopen_evidence_file_id": ev_id})
s5, e5 = FIN.call("POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
                  {"reopen_basis": basis,
                   "reopen_evidence_file_id": ev_id})
audit_row = q1("SELECT reason FROM audit_events WHERE action="
               "'g104.gap_dispositions.reopen' AND object_type="
               "'closure_gap_dispositions' AND object_id=%s "
               "ORDER BY id DESC LIMIT 1", (disp["id"],))
disp_now = q1("SELECT disposition_status FROM closure_gap_dispositions "
              "WHERE id=%s", (disp["id"],))
check("REOPEN basis-only refused; evidence without confirmation "
      "refused; same-person (executive) confirm+reopen refused; "
      "different-person lawful reopen succeeds and the audit "
      "preserves the previous final disposition basis snapshot",
      s1 >= 400 and s2 >= 400 and s3 == 200 and s4 >= 400
      and s5 == 200
      and disp_now["disposition_status"] == "PENDING_SUPPLEMENT"
      and audit_row is not None
      and "当初最終処置根拠R3B" in (audit_row["reason"] or "")
      and "previous_final_disposition" in (audit_row["reason"] or ""),
      f"s1={s1} s2={s2} confirm={s3} sameperson={s4} lawful={s5} "
      f"audit={audit_row}")

# ================================================================ REOPEN-GEN
# S3-R3-04 / N10: a confirmation recorded against the FIRST final
# disposition generation must NOT authorize a reopen after the gap
# reaches FINAL_DISPOSITION a second time -- even with the identical
# basis text, the identical evidence file and the same disposer.
# (disp is PENDING_SUPPLEMENT here, lawfully reopened above; the
# first generation's confirmation hash was returned in e3.)
log("=== REOPEN-GEN generation binding (N10) ===")
gen1_hash = (e3 or {}).get("confirmation_hash")
s_f2, fin2 = FIN.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/final",
    {"final_disposition_basis": "当初最終処置根拠R3B"})
assert s_f2 == 200, (s_f2, fin2)
s_rp, rp_body = FIN.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
disp_mid = q1("SELECT disposition_status FROM closure_gap_dispositions "
              "WHERE id=%s", (disp["id"],))
s_c2, e_c2 = EXEC.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen-confirm",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
gen2_hash = (e_c2 or {}).get("confirmation_hash")
s_r2, r2_body = FIN.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
disp_end = q1("SELECT disposition_status FROM closure_gap_dispositions "
              "WHERE id=%s", (disp["id"],))
check("REOPEN-GEN (N10): replaying the FIRST generation's "
      "confirmation (same basis, same evidence file, same disposer) "
      "against the SECOND final disposition is refused and the "
      "disposition stays FINAL_DISPOSITION; a fresh confirmation "
      "carries a different confirmation hash and only then does the "
      "reopen succeed",
      s_rp >= 400
      and disp_mid["disposition_status"] == "FINAL_DISPOSITION"
      and s_c2 == 200 and gen1_hash and gen2_hash
      and gen1_hash != gen2_hash
      and s_r2 == 200
      and disp_end["disposition_status"] == "PENDING_SUPPLEMENT",
      f"replay={s_rp} confirm2={s_c2} reopen2={s_r2} "
      f"gen1={gen1_hash} gen2={gen2_hash} mid={disp_mid} "
      f"end={disp_end}")

# ================================================================ REOPEN-FILEBIND
# S3-R3-04: the confirmation binds the evidence file's CONTENT HASH
# AT CONFIRMATION TIME.  After confirming, the file's bytes are
# replaced AND the stored_files metadata (sha256, size_bytes) is
# moved along, so the physical-vs-registered verification still
# passes -- the reopen must nevertheless be refused, because what
# the executive confirmed is no longer what is on disk.
log("=== REOPEN-FILEBIND confirmation-time content hash ===")
s_f3, fin3 = FIN.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/final",
    {"final_disposition_basis": "当初最終処置根拠R3B"})
assert s_f3 == 200, (s_f3, fin3)
s_c3, e_c3 = EXEC.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen-confirm",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
assert s_c3 == 200, (s_c3, e_c3)
tampered = b"R3B reopen evidence TAMPERED\n"
t_digest = _hl.sha256(tampered).hexdigest()
exe("UPDATE stored_files SET sha256=%s, size_bytes=%s WHERE id=%s",
    (t_digest, len(tampered), ev_id))
with open(path, "wb") as fh:
    fh.write(tampered)
s_t, t_body = FIN.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
disp_t = q1("SELECT disposition_status FROM closure_gap_dispositions "
            "WHERE id=%s", (disp["id"],))
exe("UPDATE stored_files SET sha256=%s, size_bytes=%s WHERE id=%s",
    (digest, len(content), ev_id))
with open(path, "wb") as fh:
    fh.write(content)
s_ok2, ok2_body = FIN.call(
    "POST", f"{G}/gap-dispositions/{disp['id']}/reopen",
    {"reopen_basis": basis, "reopen_evidence_file_id": ev_id})
disp_ok = q1("SELECT disposition_status FROM closure_gap_dispositions "
             "WHERE id=%s", (disp["id"],))
check("REOPEN-FILEBIND: after the evidence file's bytes are changed "
      "post-confirmation (with the registered sha256/size updated to "
      "match the new bytes, so metadata self-consistency still "
      "holds), the reopen is refused; restoring the confirmed bytes "
      "makes the same confirmation valid again",
      s_t >= 400
      and disp_t["disposition_status"] == "FINAL_DISPOSITION"
      and s_ok2 == 200
      and disp_ok["disposition_status"] == "PENDING_SUPPLEMENT",
      f"tampered={s_t} restored={s_ok2} body={t_body}")

print(f"PROTOCOL SUMMARY: PASS={sum(1 for _, ok in RESULTS if ok)} "
      f"FAIL={len(FAILURES)} {FAILURES}")
sys.exit(1 if FAILURES else 0)
