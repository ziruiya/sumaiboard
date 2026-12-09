"""Shared harness for G1-04 live suites (adapted from b4harness.py)."""
import hashlib
import re
import http.cookiejar
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

import os

# S5-H1 (COV08-M01): stack bindings are parameterised via env so a suite
# can be rebound to an isolated stack; guard_environment() then proves
# that the HTTP target, the app container and the SQL fixture target all
# belong to that one stack. Defaults are the canonical g104test stack.
BASE = os.environ.get("G104_BASE", "http://127.0.0.1:18299")
G104 = "/api/rental/g104"
APP_CONTAINER = os.environ.get("G104_APP_CONTAINER", "g104test-app")
MYSQL_CONTAINER = os.environ.get("G104_MYSQL_CONTAINER", "g104test-mysql")
DB_NAME = os.environ.get("G104_DB_NAME", "sb_g104")
DB_USER = os.environ.get("G104_DB_USER", "sb_g104")
DB_PASS = os.environ.get("G104_DB_PASS", "g104test-password")
EXPECTED_DEPLOYMENT_ID = os.environ.get(
    "G104_DEPLOYMENT_ID", "sumaiboard-g104test")

# S5-H1 (COV08-M04): explicit timeouts. A call that does not finish in
# time raises and the suite exits non-zero; it is never counted PASS.
HTTP_TIMEOUT = 30
SQL_TIMEOUT = 120
DOCKER_TIMEOUT = 120
THREAD_JOIN_TIMEOUT = 180

FAILURES = []
PASS_COUNT = 0


def check(name, condition, detail=""):
    global PASS_COUNT
    if condition:
        PASS_COUNT += 1
        print("PASS " + name)
    else:
        print("FAIL " + name + (f" :: {detail}" if detail else ""))
        FAILURES.append(name)


def sql(statement, db=DB_NAME):
    try:
        out = subprocess.run(
            ["docker", "exec", MYSQL_CONTAINER, "mysql",
             "--default-character-set=utf8mb4", f"-u{DB_USER}",
             f"-p{DB_PASS}", db, "-N", "-e", statement],
            capture_output=True, text=True, timeout=SQL_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"sql timeout after {SQL_TIMEOUT}s :: {statement[:160]}")
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:160]}")
    return out.stdout.strip()


def sql_escape(text):
    return str(text).replace("\\", "\\\\").replace("'", "\\'")


def _run_timed(argv, timeout):
    try:
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"command timed out after {timeout}s: {argv[:3]}")


def _base_port():
    m = re.search(r":(\d+)(?:/|$)", BASE)
    assert m, f"cannot parse port from BASE={BASE!r}"
    return int(m.group(1))


def _container_http_binding(container, port):
    """Evidence that `container` is the process serving HTTP on `port`:
    a published port mapping, a --port in its command (host networking),
    or its PUBLIC_ORIGIN pointing at that port."""
    insp = _run_timed(["docker", "inspect", container], DOCKER_TIMEOUT)
    assert insp.returncode == 0, f"docker inspect {container}: {insp.stderr[:200]}"
    info = json.loads(insp.stdout)[0]
    ports = (info.get("NetworkSettings") or {}).get("Ports") or {}
    for _cport, bindings in ports.items():
        for b in bindings or []:
            if str(b.get("HostPort")) == str(port):
                return f"published port {_cport} -> {port}"
    cmd = info.get("Config") or {}
    cmdline = " ".join(cmd.get("Cmd") or [])
    args = info.get("Args")
    if isinstance(args, list):
        cmdline += " " + " ".join(str(a) for a in args)
    elif isinstance(args, str):
        cmdline += " " + args
    if re.search(r"--port[= ]%d(\D|$)" % port, cmdline):
        return "container command --port %d" % port
    for e in cmd.get("Env") or []:
        if e.startswith("PUBLIC_ORIGIN=") and e.split("=", 1)[1].rstrip("/").rsplit(":", 1)[-1] == str(port):
            return "container PUBLIC_ORIGIN port %d" % port
    return None


def _compose_project(container):
    insp = _run_timed(["docker", "inspect", container], DOCKER_TIMEOUT)
    if insp.returncode != 0:
        return None
    labels = (json.loads(insp.stdout)[0].get("Config") or {}).get("Labels") or {}
    return labels.get("com.docker.compose.project")


def guard_environment():
    # S5-H1 (COV08-M01): the guard must prove that the HTTP target (BASE),
    # the application container and the SQL fixture target are ONE stack.
    # Any mismatch aborts the suite before a single check runs.
    out = _run_timed(["docker", "exec", APP_CONTAINER, "printenv",
                      "DEPLOYMENT_ID"], DOCKER_TIMEOUT)
    assert out.stdout.strip() == EXPECTED_DEPLOYMENT_ID, (
        f"app container DEPLOYMENT_ID={out.stdout.strip()!r} "
        f"!= expected {EXPECTED_DEPLOYMENT_ID!r}")
    assert sql("SELECT DATABASE()") == DB_NAME
    port = _base_port()
    binding = _container_http_binding(APP_CONTAINER, port)
    assert binding, (
        f"HTTP target {BASE} is not bound to app container "
        f"{APP_CONTAINER}: no published port, --port command or "
        f"PUBLIC_ORIGIN evidence for port {port}")
    proj_app = _compose_project(APP_CONTAINER)
    proj_sql = _compose_project(MYSQL_CONTAINER)
    assert not (proj_app and proj_sql and proj_app != proj_sql), (
        f"app container project {proj_app!r} != mysql container "
        f"project {proj_sql!r}: HTTP and SQL targets are different stacks")
    try:
        with urllib.request.urlopen(BASE + "/api/health",
                                    timeout=HTTP_TIMEOUT) as resp:
            health = json.loads(resp.read().decode() or "{}")
    except Exception as exc:
        raise AssertionError(f"HTTP target {BASE} health check failed: {exc}")
    assert health.get("db") == "ok", f"HTTP target {BASE} health: {health}"
    fake_env = _run_timed(
        ["docker", "exec", APP_CONTAINER, "printenv", "FAKETIME"],
        DOCKER_TIMEOUT).stdout.strip()
    app_date = _run_timed(
        ["docker", "exec", APP_CONTAINER, "date", "-u", "+%Y-%m-%d"],
        DOCKER_TIMEOUT).stdout.strip()
    assert fake_env and fake_env.startswith(app_date), (
        f"faketime NOT in effect: FAKETIME={fake_env!r} "
        f"app date={app_date!r}")
    print(f"environment guard OK (DEPLOYMENT_ID={EXPECTED_DEPLOYMENT_ID}, "
          f"http binding: {binding}, faketime={fake_env})")


def wait_health(port=18299, seconds=180):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as resp:
                data = json.loads(resp.read().decode() or "{}")
                if data.get("db") == "ok":
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


class Client:
    def __init__(self):
        self._login = None
        self._reauth = None
        self.extra_headers = {}
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, payload=None):
        status, body = self._call_once(method, path, payload)
        attempts = 0
        while status == 429 and isinstance(body, dict) and \
                "書き込み回数" in str(body.get("detail", "")) and attempts < 8:
            if self._login is not None:
                self._call_once(*self._login)
            elif self._reauth is not None:
                self._reauth()
            status, body = self._call_once(method, path, payload)
            attempts += 1
        return status, body

    def _call_once(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        for _k, _v in (self.extra_headers or {}).items():
            req.add_header(_k, _v)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", BASE)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(req, timeout=HTTP_TIMEOUT) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return error.code, {"raw": raw}


def guest():
    client = Client()
    client._login = ("POST", "/api/auth/guest-login", {})
    status, body = client.call("POST", "/api/auth/guest-login", {})
    assert status == 200, (status, body)
    return client


def demo(account_id):
    client = Client()
    client._login = ("POST", "/api/auth/demo-login", {"account_id": account_id})
    status, body = client.call("POST", "/api/auth/demo-login",
                               {"account_id": account_id})
    assert status == 200, (status, body)
    return client


def ex02_client():
    existing = sql("SELECT id FROM users WHERE employee_code='EX-02' LIMIT 1")
    if not existing:
        sql("""INSERT INTO users (name, role, store_id, employee_code,
               display_name, password_hash, account_status, must_change_password)
               SELECT name, role, store_id, 'EX-02', display_name, password_hash,
                      'ACTIVE', 0 FROM users WHERE id=4""")
    user_id = int(sql("SELECT id FROM users WHERE employee_code='EX-02' LIMIT 1"))
    client = Client()

    def _issue_session():
        token = f"g104-ex02-{uuid.uuid4().hex}"
        digest = hashlib.sha256(token.encode()).hexdigest()
        sql(f"""INSERT INTO auth_sessions (id, user_id, token_hash, created_at,
               last_seen_at, expires_at, auth_stage, auth_epoch, policy_epoch)
               VALUES (UUID(), {user_id}, '{digest}',
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR),
                       'FULL', 1, 2)""")
        client.jar.clear()
        cookie = http.cookiejar.Cookie(
            version=0, name="mallboard_session", value=token, port=None,
            port_specified=False, domain="127.0.0.1", domain_specified=False,
            domain_initial_dot=False, path="/", path_specified=True,
            secure=False, expires=None, discard=True, comment=None,
            comment_url=None, rest={})
        client.jar.set_cookie(cookie)

    _issue_session()
    client._reauth = _issue_session
    return client, user_id


def require(name, condition, detail=""):
    """COV09-M15: a failed fixture prerequisite is recorded as an
    explicit FAIL (via check) and terminates the suite through
    finish(), so the remaining checklist is never silently skipped
    behind a bare assert traceback."""
    if not condition:
        check(name, False, detail)
        finish()
    return condition


def blockers_of(body):
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        return detail.get("blockers", [])
    return []


def finish():
    total = PASS_COUNT + len(FAILURES)
    print(f"\nSUMMARY: {PASS_COUNT} PASS, {len(FAILURES)} FAIL (total {total})")
    sys.exit(len(FAILURES))


def service03_client():
    """E1 (R2-03): the 03 service identity client -- header token only,
    no user session. register-03 accepts only this identity."""
    import os as _os
    client = Client()
    client.extra_headers = {
        "X-G103-Service-Token": _os.environ.get(
            "G103_SERVICE_TOKEN", "g103-service-token-for-tests")}
    return client


def write_stored_file_physical(storage_key, content):
    """E1 (R2-03): register-03 verifies the physical file bytes, so test
    stored files must exist in the app container attachment storage."""
    import base64 as _b64
    b64 = _b64.b64encode(content).decode()
    script = ("import base64,os;"
              "p=os.path.join('/app/attachments', %r);"
              "os.makedirs(os.path.dirname(p),exist_ok=True);"
              "open(p,'wb').write(base64.b64decode(%r))") % (storage_key, b64)
    out = subprocess.run(["docker", "exec", APP_CONTAINER, "python3", "-c", script],
                         capture_output=True, text=True, timeout=DOCKER_TIMEOUT)
    assert out.returncode == 0, out.stderr[:300]


def make_stored_file(tag="file", content=b"%PDF-1.4 dummy\n", mime="application/pdf"):
    """Insert a stored_files row (matching real sha256 & size) for tests needing file_id."""
    digest = hashlib.sha256(content).hexdigest()
    key = f"g104/test/{tag}-{uuid.uuid4().hex[:10]}.pdf"
    sql(f"""INSERT INTO stored_files (tenant_id, storage_key, original_name,
            mime_type, size_bytes, sha256, uploaded_by, status,
            created_by, updated_by)
            VALUES (1, '{sql_escape(key)}', '{sql_escape(tag)}.pdf',
                    '{sql_escape(mime)}', {len(content)}, '{digest}',
                    4, 'ACTIVE', 4, 4)""")
    write_stored_file_physical(key, content)
    return int(sql(f"SELECT id FROM stored_files WHERE storage_key='{sql_escape(key)}' LIMIT 1")), digest


def read_stored_file_bytes(file_id):
    """S5-H1 (COV08-M03): read back the ACTUAL physical bytes of a stored
    file from the app container attachment storage. Returns
    (storage_key, content_bytes) or (storage_key, None) when the physical
    file is missing. This is deliberately distinct from metadata-only
    fixtures (a stored_files row inserted by SQL without physical bytes):
    those fail verification here, they do not pass it."""
    import base64 as _b64
    row = sql(f"SELECT storage_key FROM stored_files WHERE id={int(file_id)}")
    assert row, f"stored_files row {file_id} not found"
    key = row.split("\t")[0]
    script = ("import base64,os,sys;"
              "p=os.path.join('/app/attachments', %r);"
              "sys.stdout.write(base64.b64encode(open(p,'rb').read()).decode())"
              " if os.path.exists(p) else sys.exit(3)") % (key,)
    out = subprocess.run(["docker", "exec", APP_CONTAINER, "python3", "-c", script],
                         capture_output=True, text=True, timeout=DOCKER_TIMEOUT)
    if out.returncode == 3:
        return key, None
    assert out.returncode == 0, out.stderr[:300]
    return key, _b64.b64decode(out.stdout.strip())


def verify_stored_file_bytes(file_id, expected_content=None):
    """S5-H1 (COV08-M03): verify physical bytes against the stored_files
    row (sha256 + size) and, when given, against expected content.
    Returns (ok, detail). Deleted or tampered physical bytes -> ok=False."""
    row = sql("SELECT sha256, size_bytes FROM stored_files "
              f"WHERE id={int(file_id)}")
    if not row:
        return False, f"stored_files row {file_id} not found"
    parts = row.split("\t")
    want_sha, want_size = parts[0], int(parts[1])
    _key, content = read_stored_file_bytes(file_id)
    if content is None:
        return False, f"file {file_id}: physical bytes missing in container storage"
    got_sha = hashlib.sha256(content).hexdigest()
    if got_sha != want_sha or len(content) != want_size:
        return False, (f"file {file_id}: physical sha256={got_sha} size={len(content)} "
                       f"!= stored row sha256={want_sha} size={want_size}")
    if expected_content is not None and content != expected_content:
        return False, f"file {file_id}: physical bytes differ from expected content"
    return True, f"file {file_id}: physical bytes match stored sha256/size"


def delete_stored_file_physical(storage_key):
    """Test helper (COV08-M03 counter-example): remove the physical bytes
    of a stored file inside the app container, leaving the DB row."""
    script = ("import os;p=os.path.join('/app/attachments', %r);"
              "os.path.exists(p) and os.remove(p)") % (storage_key,)
    out = subprocess.run(["docker", "exec", APP_CONTAINER, "python3", "-c", script],
                         capture_output=True, text=True, timeout=DOCKER_TIMEOUT)
    assert out.returncode == 0, out.stderr[:300]


def clone_row(table, template_id, overrides, where_clause):
    cols = sql(f"""SET SESSION group_concat_max_len=100000;
              SELECT GROUP_CONCAT(column_name) FROM information_schema.columns
                  WHERE table_schema='{DB_NAME}' AND table_name='{table}'
                    AND extra NOT LIKE '%GENERATED%' AND column_name<>'id'
                    AND column_name NOT IN ('created_at','updated_at')""")
    col_list = [c for c in cols.split(",") if c]
    exprs = ", ".join(overrides.get(c, c) for c in col_list)
    sql(f"INSERT INTO {table} ({', '.join(col_list)}) SELECT {exprs} "
        f"FROM {table} WHERE id={template_id}")
    return int(sql(f"SELECT id FROM {table} WHERE {where_clause} ORDER BY id DESC LIMIT 1"))


def clone_party(tag, template_party_id=2):
    code = f"G104-P-{tag}-{uuid.uuid4().hex[:6]}"
    return clone_row("parties", template_party_id, {
        "party_code": f"'{sql_escape(code)}'",
        # R2 (S3-R1-11) fixture alignment: cloned parties are the
        # verification entrustor; their display_name is the entrustor
        # name the statutory-book fixtures record, so the M21
        # source-consistency predicate binds to a real fact.
        "display_name": "'帳簿検証委託者'",
    }, f"party_code='{sql_escape(code)}'")


def clone_contract(tag, template_contract_id=2, owner_party_id=None, extra_overrides=None):
    code = f"G104-MC-{tag}-{uuid.uuid4().hex[:6]}"
    overrides = {"contract_code": f"'{sql_escape(code)}'", "status": "'ACTIVE'"}
    if owner_party_id is not None:
        overrides["owner_party_id"] = str(owner_party_id)
        overrides["principal_party_id"] = str(owner_party_id)
        overrides["payee_party_id"] = str(owner_party_id)
    if extra_overrides:
        overrides.update(extra_overrides)
    return clone_row("management_contracts", template_contract_id, overrides,
                     f"contract_code='{sql_escape(code)}'")


LEGAL_CLASS_BY_DOC_TYPE = {
    "EXPLANATION_INITIAL": "STATUTORY_EXPLANATION",
    "EXPLANATION_CHANGE": "STATUTORY_EXPLANATION",
    "CONCLUSION_INITIAL": "STATUTORY_CONCLUSION",
    "CONCLUSION_CHANGE": "STATUTORY_CONCLUSION",
    "PERIODIC_REPORT": "STATUTORY_REPORT",
    "FINAL_REPORT": "STATUTORY_REPORT",
    "SETTLEMENT_STATEMENT": "FINANCIAL_STATEMENT",
    "REMITTANCE_DETAIL": "FINANCIAL_STATEMENT",
    "ANNUAL_SUMMARY": "FINANCIAL_STATEMENT",
    "OPERATIONAL": "OPERATIONAL",
}


def ensure_doc_type(manager, doc_type):
    legal_class = LEGAL_CLASS_BY_DOC_TYPE[doc_type]
    s, rows = manager.call("GET", f"{G104}/document-types")
    assert s == 200, (s, rows)
    for r in rows:
        if r["document_type"] == doc_type:
            return r
    s2, b2 = manager.call("POST", f"{G104}/document-types", {
        "document_type": doc_type, "legal_class": legal_class,
    })
    assert s2 == 201, (s2, b2)
    return b2


def next_baseline_version(legal_class):
    v = sql(f"SELECT COALESCE(MAX(version), 0) FROM statutory_baselines WHERE tenant_id=1 AND legal_class='{sql_escape(legal_class)}'")
    return int(v) + 1


def _items_signature(items):
    sig = []
    for it in items or []:
        if isinstance(it, dict):
            sig.append((str(it.get("item_key")),
                        str(it.get("label")),
                        str(it.get("item_kind") or "")))
    return sorted(sig)


def _baseline_equivalent(base_row, items, planned_from):
    """COV08-M02 baseline equivalence: items, validity period."""
    if _items_signature(base_row.get("items")) != _items_signature(items):
        return False
    if str(base_row.get("effective_from") or "")[:10] != str(planned_from)[:10]:
        return False
    eto = base_row.get("effective_to")
    if eto and str(eto)[:10] < str(planned_from)[:10]:
        return False
    return True


def _template_version_equivalent(vrow, base_id, items, planned_from):
    """COV08-M02 template-binding equivalence: baseline binding, body
    items and planned validity must all match the caller's request."""
    lrefs = vrow.get("legal_source_refs") or {}
    bid = lrefs.get("baseline_id") if isinstance(lrefs, dict) else None
    if bid is None or int(bid) != int(base_id):
        return False
    body = vrow.get("body_definition") or {}
    if _items_signature(body.get("items")) != _items_signature(items):
        return False
    if str(vrow.get("planned_from") or "")[:10] != str(planned_from)[:10]:
        return False
    pto = vrow.get("planned_to")
    if pto and str(pto)[:10] < str(planned_from)[:10]:
        return False
    return True


def ensure_active_template(manager, exec_c, doc_type, items=None, planned_from="2026-01-01"):
    """Ensure an active baseline + template + active template version for doc_type."""
    legal_class = LEGAL_CLASS_BY_DOC_TYPE[doc_type]
    ensure_doc_type(manager, doc_type)
    if items is None:
        # RW-3 fixture alignment: baseline items carry the supplement's
        # item_kind classification. For STATUTORY_REPORT the default
        # items are entrusted-business implementation items (the report
        # required set); for other classes they are document items.
        kind = ("IMPLEMENTATION_ITEM" if legal_class == "STATUTORY_REPORT"
                else "DOCUMENT_ITEM")
        items = [
            {"item_key": "item1", "label": "項目1", "item_kind": kind},
            {"item_key": "item2", "label": "項目2", "item_kind": kind},
            {"item_key": "item3", "label": "項目3", "item_kind": kind},
        ]
    s, bases = manager.call("GET", f"{G104}/baselines?legal_class={legal_class}&status=ACTIVE")
    assert s == 200, (s, bases)
    # S5-H1 (COV08-M02): an ACTIVE baseline may be reused ONLY when it is
    # equivalent to what the caller asked for: same baseline items
    # (key/label/kind), same effective_from (validity start) and not
    # expired at planned_from. A non-equivalent ACTIVE baseline is never
    # silently reused; a fresh baseline is created instead.
    equivalent = [b for b in bases if _baseline_equivalent(b, items, planned_from)]
    if equivalent:
        base_id = sorted(equivalent, key=lambda r: (r["version"], r["id"]))[-1]["id"]
    else:
        ver_num = next_baseline_version(legal_class)
        sb, base = manager.call("POST", f"{G104}/baselines", {
            "legal_class": legal_class,
            "law_source_ref": f"LAW-{legal_class[:12]}-v{ver_num}"[:32],
            "items": items,
            "version": ver_num,
            "effective_from": planned_from,
        })
        assert sb == 201, (sb, base)
        sc, _ = exec_c.call("POST", f"{G104}/baselines/{base['id']}/confirm", {})
        assert sc == 200, sc
        base_id = base["id"]

    s, tpls = manager.call("GET", f"{G104}/templates?document_type={doc_type}")
    assert s == 200, (s, tpls)
    for t in tpls:
        if t.get("default_version_id"):
            sv, vrow = manager.call("GET", f"{G104}/template-versions/{t['default_version_id']}")
            # S5-H1 (COV08-M02): template reuse requires strict equivalence:
            # ACTIVE version, legal_source_refs.baseline_id present AND equal
            # to the (equivalent) baseline, body items equal to the caller's
            # items, and planned validity covering planned_from. A missing
            # baseline binding (None) no longer passes.
            if sv == 200 and vrow["status"] == "ACTIVE" and \
                    _template_version_equivalent(vrow, base_id, items, planned_from):
                return base_id, t["id"], vrow["id"]

    st, tmpl = manager.call("POST", f"{G104}/templates", {
        "document_type": doc_type,
        "template_name": f"TPL-{doc_type}-{uuid.uuid4().hex[:6]}",
        "description": "G1-04 live test template",
    })
    assert st == 201, (st, tmpl)
    sv, ver = manager.call("POST", f"{G104}/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": doc_type, "items": items, "checklist": []},
        "legal_source_refs": {"baseline_id": base_id},
        "planned_from": planned_from,
    })
    assert sv == 201, (sv, ver)
    sa, _ = exec_c.call("POST", f"{G104}/template-versions/{ver['id']}/approve", {})
    assert sa == 200, sa
    sact, _ = manager.call("POST", f"{G104}/template-versions/{ver['id']}/activate", {
        "activation_date": planned_from,
    })
    assert sact == 200, sact
    return base_id, tmpl["id"], ver["id"]


def build_snapshot_for_baseline(manager, legal_class, title="テスト文書", extra=None):
    """Return a FULL content_snapshot dict satisfying all items in the latest ACTIVE baseline."""
    s, bases = manager.call("GET", f"{G104}/baselines?legal_class={legal_class}&status=ACTIVE")
    assert s == 200, (s, bases)
    items_dict = {}
    if bases:
        latest = sorted(bases, key=lambda r: (r["version"], r["id"]))[-1]
        for it in latest.get("items") or []:
            if isinstance(it, dict) and it.get("item_key"):
                k = it["item_key"]
                items_dict[k] = {"value_state": "SET", "value": f"値-{k}"}
    snap = {"title": title, "items": items_dict}
    if extra:
        snap.update(extra)
    return snap


def create_and_issue_doc(manager, exec_c, doc_type, ver_id, contract_id, party_id, *,
                         business_root_key=None, applicability_mode="FULL",
                         content_snapshot=None, subject_refs=None, source_event_id=None,
                         auto_link_evidence=True):
    """Create a DRAFT instance, executive second-confirm, and issue it."""
    if content_snapshot is None:
        content_snapshot = build_snapshot_for_baseline(
            manager, LEGAL_CLASS_BY_DOC_TYPE[doc_type], title=f"{doc_type}テスト",
        )
    rk = business_root_key or f"{doc_type}-{uuid.uuid4().hex[:10]}"
    payload = {
        "document_type": doc_type,
        "template_version_id": ver_id,
        "management_contract_id": contract_id,
        "recipient_party_id": party_id,
        "business_root_key": rk,
        "content_snapshot": content_snapshot,
    }
    if applicability_mode is not None:
        payload["applicability_mode"] = applicability_mode
    if subject_refs is not None:
        payload["subject_refs"] = subject_refs
    if source_event_id is not None:
        payload["source_event_id"] = source_event_id
    s, inst = manager.call("POST", f"{G104}/instances", payload)
    assert s == 201, (s, inst)
    s2, sc = exec_c.call("POST", f"{G104}/instances/{inst['id']}/second-confirm", {})
    assert s2 == 200, (s2, sc)
    s3, iss = manager.call("POST", f"{G104}/instances/{inst['id']}/issue", {})
    assert s3 == 200, (s3, iss)
    if auto_link_evidence:
        # S4R3 fixture supplementation (verdict S4-R2-01): a stored_file
        # cited by an issued instance receives its real, verifiable
        # business association -- a file_links row to THIS document
        # instance, established at the instance's issuance time. The
        # product predicate (positive association + item/proof
        # relevance + cutoff provability) consumes exactly this link.
        items = (content_snapshot or {}).get("implementation_items")
        entries = []
        if isinstance(items, dict):
            entries = list(items.values())
        elif isinstance(items, list):
            entries = [it for it in items if isinstance(it, dict)]
        fids = set()
        for it in entries:
            for fld in ("evidence_ref", "fact_ref", "basis_ref", "evidence",
                        "na_basis", "applicability_basis", "basis"):
                v = it.get(fld)
                if isinstance(v, str):
                    fids.update(int(x) for x in
                                re.findall(r"stored_file:(\d+)", v))
        issued_at = iss.get("issued_at") if isinstance(iss, dict) else None
        for fid in sorted(fids):
            if not sql(f"SELECT id FROM stored_files WHERE id={fid}"):
                continue
            if issued_at:
                sql("INSERT INTO file_links (tenant_id, file_id, entity_type, "
                    "entity_id, link_role, visibility_class, linked_by, "
                    "created_by, updated_by, created_at, updated_at) "
                    f"VALUES (1, {fid}, 'DOCUMENT_INSTANCE', {int(iss['id'])}, "
                    f"'EVIDENCE', 'INTERNAL', 4, 4, 4, '{issued_at}', '{issued_at}') "
                    "ON DUPLICATE KEY UPDATE id=id")
            else:
                sql("INSERT INTO file_links (tenant_id, file_id, entity_type, "
                    "entity_id, link_role, visibility_class, linked_by, "
                    "created_by, updated_by) "
                    f"VALUES (1, {fid}, 'DOCUMENT_INSTANCE', {int(iss['id'])}, "
                    "'EVIDENCE', 'INTERNAL', 4, 4, 4) "
                    "ON DUPLICATE KEY UPDATE id=id")
    return iss


def clone_branch(tag, template_branch_id=2):
    code = f"BR-{tag}-{uuid.uuid4().hex[:6]}"
    return clone_row("branches", template_branch_id, {
        "branch_code": f"'{sql_escape(code)}'",
        "branch_name": f"'{sql_escape(code)}'",
        "status": "'ACTIVE'",
    }, f"branch_code='{sql_escape(code)}'")



