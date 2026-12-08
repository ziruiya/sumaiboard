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
        "source_event_ref, recorded_by) VALUES (1, %s, %s, %s, %s, "
        "'ORIGINAL', %s, %s, %s, %s, 3)",
        (branch, fy, branch, fy, contract, party,
         json.dumps(items or FULL, ensure_ascii=False), ref))


def supplement(branch, contract, party, ref, fact_date="2025-08-01",
               client=None):
    payload = {"recorded_branch_id": branch, "recorded_fiscal_year": 2025,
               "origin_branch_id": branch, "origin_fiscal_year": 2025,
               "entry_kind": "SUPPLEMENT", "supplement_kind": "OMISSION",
               "corrects_entry_id": None, "management_contract_id": contract,
               "owner_party_id": party, "statutory_items": dict(FULL),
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
log("=== T01 registration-first vs prepare (barrier: contract row) ===")
b, p, c = fixture("PT01")
seed_entry(b, 2025, c, p, f"PT01-SEED-{TAG}")
ctl = hold_lock("management_contracts", c)
t_reg, reg = spawn(supplement, b, c, p, f"PT01-S-{TAG}")
ok_wait = wait_until(lambda: lock_probe("branches", b),
                     "T01 registration holds the branches common lock "
                     "while blocked on the contract row")
waits = lock_waits_snapshot("T01 registration in flight")
t_prep, prepbox = spawn(prepare, b, 2025)
time.sleep(1.0)
prep_blocked = "result" not in prepbox and lock_probe("branches", b)
lock_waits_snapshot("T01 registration + prepare in flight")
release(ctl)
t_reg.join(30); t_prep.join(30)
s_reg, reg_body = reg["result"]
prep_id = prepbox["result"]["id"]
s_cl, closed = close(prep_id)
cl = closure_row(b, 2025)
check("T01 actual registration transaction competed with prepare for "
      "the common lock (registration held branches first, prepare "
      "waited), committed registration is inside the closed set",
      ok_wait and prep_blocked and s_reg == 201 and s_cl == 200
      and cl["status"] == "CLOSED"
      and int(cl["entry_count"]) == recorded_count(b, 2025) == 2,
      f"reg={s_reg} close={s_cl} state={cl and cl['status']} "
      f"count={cl and cl['entry_count']} recorded={recorded_count(b, 2025)}")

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
                "statutory_items": dict(FULL, **{"報酬の額": 51000}),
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
                "source_event_ref": f"{label}-{kind}-{TAG}"})
    t_rg, rgbox = spawn(fn)
    time.sleep(1.0)
    rg_blocked = "result" not in rgbox
    waits = lock_waits_snapshot(f"T03-{kind}")
    release(ctl)
    t_cl.join(30); t_rg.join(30)
    s_close, _ = clbox["result"]
    s_rg, rg_body = rgbox["result"]
    cl = closure_row(b, 2025)
    rows = recorded_count(b, 2025)
    if kind in ("ORIGINAL", "CHANGE"):
        ok = (held and rg_blocked and s_close == 200 and s_rg >= 400
              and cl["status"] == "CLOSED" and rows == 1)
        why = "ordinary registration must not succeed"
    else:
        inside = (s_rg == 201 and int(cl["entry_count"]) == rows)
        rejected = s_rg >= 400 and "確定" in detail_text(rg_body)
        ok = (held and rg_blocked and s_close == 200
              and cl["status"] == "CLOSED" and (inside or rejected))
        why = "protected registration inside the closed set or " \
              "CLOSED-rejected, never lost"
    check(f"T03-{kind} PREPARED + finalize race: {why}",
          ok, f"close={s_close} reg={s_rg} state={cl['status']} "
              f"count={cl['entry_count']} recorded={rows} body={rg_body}")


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
for _i in range(100):
    waits = lock_waits_snapshot(f"T04 contention poll {_i}")
    if any(r["OBJECT_NAME"] == "branches" for r in waits):
        wait_on_branch = True
        break
    if _i in (10, 50, 99):
        for tr in q("SELECT trx_state, LEFT(trx_query, 90) AS qq "
                    "FROM information_schema.innodb_trx "
                    "WHERE trx_state='LOCK WAIT'"):
            log(f"  TRX-WAIT {tr}")
    if "result" in s1box and "result" in s2box:
        break
    time.sleep(0.2)
both_blocked = both_blocked and "result" not in s1box
release(ctl)
t_cl.join(30); t_s1.join(30); t_s2.join(30)
s_close, _ = clbox["result"]
cl = closure_row(b, 2025)
res = [s1box["result"], s2box["result"]]
check("T04/DC-30 contention point is the branches common lock and "
      "every racing supplement is rejected with the CLOSED reason; "
      "no post-close stray rows",
      held and both_blocked and wait_on_branch and s_close == 200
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
b, p, c = fixture("PT05")
exe("INSERT INTO r3b_fi_flags (k) VALUES ('book')")
s, e = FIN.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": b, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": c,
    "owner_party_id": p, "statutory_items": dict(FULL),
    "source_event_ref": f"PT05-{TAG}"})
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_book_audit")
ghost = int(q1("SELECT COUNT(*) AS n FROM statutory_book_entries "
               "WHERE tenant_id=1 AND source_event_ref=%s",
               (f"PT05-{TAG}",))["n"])
audits = int(q1("SELECT COUNT(*) AS n FROM audit_events WHERE "
                "action='g104.book_entries.create' AND reason LIKE %s",
                (f"%PT05-{TAG}%",))["n"])
check("T05 fault injected mid-write (after entry INSERT, at audit "
      "write) rolls the whole registration transaction back: no ghost "
      "row, no audit fact",
      s >= 400 and ghost == 0 and audits == 0,
      f"status={s} ghost={ghost} audits={audits} body={e}")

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
b, p, c = fixture("PT06")
seed_entry(b, 2025, c, p, f"PT06-SEED-{TAG}")
prep = prepare(b, 2025)
exports_before = int(q1(
    "SELECT COUNT(*) AS n FROM stored_files WHERE tenant_id=1 AND "
    "storage_key LIKE %s", (f"g104/closures/{prep['id']}-%",))["n"])
exe("INSERT INTO r3b_fi_flags (k) VALUES ('closure')")
s_c, closed = close(prep["id"])
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_closure_upd")
cl = closure_row(b, 2025)
exports_after = int(q1(
    "SELECT COUNT(*) AS n FROM stored_files WHERE tenant_id=1 AND "
    "storage_key LIKE %s", (f"g104/closures/{prep['id']}-%",))["n"])
check("T06 fault injected mid-finalize (at the CLOSED update, after "
      "the export insert) rolls everything back: still PREPARED, no "
      "export fact, no incomplete closure fact",
      s_c >= 400 and cl["status"] == "PREPARED"
      and cl["export_file_id"] is None
      and exports_before == exports_after == 0,
      f"close={s_c} state={cl['status']} export={cl['export_file_id']} "
      f"exports {exports_before}->{exports_after}")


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
n_exports = int(q1("SELECT COUNT(*) AS n FROM stored_files WHERE "
                   "tenant_id=1 AND id=%s", (cl["export_file_id"],))["n"])
n_close_audits = int(q1(
    "SELECT COUNT(*) AS n FROM audit_events WHERE "
    "action='g104.book_closures.close' AND object_type="
    "'statutory_book_closures' AND object_id=%s AND result='SUCCEEDED'",
    (prep["id"],))["n"])
check("T07 concurrent finalizes produce exactly one closure effect: "
      "one CLOSED row, one export file, one successful close audit; "
      "both callers observe the same export_file_id",
      held and all(s == 200 for s, _ in outs)
      and cl["status"] == "CLOSED" and n_exports == 1
      and n_close_audits == 1
      and all(body.get("export_file_id") == cl["export_file_id"]
              for _, body in outs),
      f"outs={[s for s, _ in outs]} audits={n_close_audits} "
      f"export={cl['export_file_id']}")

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
b, p, c = fixture("PT08")
seed_entry(b, 2025, c, p, f"PT08-SEED-{TAG}")
prep = prepare(b, 2025)
exe("INSERT INTO r3b_fi_flags (k) VALUES ('export')")
s_c, closed = close(prep["id"])
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_export_ins")
cl = closure_row(b, 2025)
check("T08 export generation failure inside the finalize "
      "transaction: closure stays PREPARED, no export fact",
      s_c >= 400 and cl["status"] == "PREPARED"
      and cl["export_file_id"] is None,
      f"close={s_c} state={cl['status']} body={closed}")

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
exe("INSERT INTO r3b_fi_flags (k) VALUES ('export')")
s_c1, _ = close(prep["id"])
exe("DELETE FROM r3b_fi_flags")
exe("DROP TRIGGER IF EXISTS r3b_fi_export_ins")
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
check("T09 failed finalize then lawful retry: exactly one persisted "
      "closure effect (one export row bound to export_file_id, one "
      "close audit, entry_count equals the recorded set)",
      s_c1 >= 400 and s_c2 == 200 and cl["status"] == "CLOSED"
      and n_export_rows == 1 and n_close_audits == 1
      and closed.get("export_file_id") == cl["export_file_id"]
      and int(cl["entry_count"]) == recorded_count(b, 2025),
      f"first={s_c1} retry={s_c2} exports={n_export_rows} "
      f"audits={n_close_audits} export_id={cl['export_file_id']}")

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
check("T10 second close of a CLOSED closure returns the same "
      "export_file_id and original_set_hash, with no new export row "
      "and no new close audit",
      s1 == 200 and s2 == 200
      and cl1["export_file_id"] == cl2["export_file_id"]
      == cl["export_file_id"]
      and cl["original_set_hash"] == hash1
      and n_export_rows == 1 and n_close_audits == 1,
      f"s1={s1} s2={s2} exports={n_export_rows} audits={n_close_audits}")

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
time.sleep(1.0)
a_blocked = "result" not in abox
s_eb, eb = FIN.call("POST", f"{G}/book-entries", {
    "recorded_branch_id": bb, "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL", "management_contract_id": cb,
    "owner_party_id": pb, "statutory_items": dict(FULL),
    "source_event_ref": f"PT11B-E-{TAG}"})
prepb = prepare(bb, 2025)
s_cb, closedb = close(prepb["id"])
b_done_while_a_blocked = "result" not in abox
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
s_c, closed = close(prep["id"])
cl = closure_row(b, 2025)
check("T12 undisposed missing fact blocks the finalize inside the "
      "closure transaction (closure stays PREPARED) "
      "[M21 predicate dependency: current deployed predicate]",
      s_c >= 400 and cl["status"] == "PREPARED"
      and f"CONTRACT:{cm}" in detail_text(closed),
      f"close={s_c} state={cl['status']} body={closed}")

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
corr_payload = {
    "recorded_branch_id": b, "recorded_fiscal_year": 2025,
    "origin_branch_id": b, "origin_fiscal_year": 2025,
    "entry_kind": "CORRECTION", "corrects_entry_id": int(seed["id"]),
    "management_contract_id": c, "owner_party_id": p,
    "statutory_items": dict(FULL, **{"報酬の額": 52000}),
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
    "recorded_branch_id": b, "recorded_fiscal_year": 2025,
    "origin_branch_id": b, "origin_fiscal_year": 2025,
    "entry_kind": "CORRECTION", "corrects_entry_id": int(seed["id"]),
    "management_contract_id": c, "owner_party_id": p,
    "statutory_items": dict(FULL, **{"報酬の額": 53000}),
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

print(f"PROTOCOL SUMMARY: PASS={sum(1 for _, ok in RESULTS if ok)} "
      f"FAIL={len(FAILURES)} {FAILURES}")
sys.exit(1 if FAILURES else 0)
