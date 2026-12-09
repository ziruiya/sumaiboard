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

BASE = "http://127.0.0.1:18299"
G104 = "/api/rental/g104"
APP_CONTAINER = "g104test-app"
MYSQL_CONTAINER = "g104test-mysql"
DB_NAME = "sb_g104"
DB_USER = "sb_g104"
DB_PASS = "g104test-password"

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
    out = subprocess.run(
        ["docker", "exec", MYSQL_CONTAINER, "mysql",
         "--default-character-set=utf8mb4", f"-u{DB_USER}",
         f"-p{DB_PASS}", db, "-N", "-e", statement],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"sql failed: {out.stderr[:300]} :: {statement[:160]}")
    return out.stdout.strip()


def sql_escape(text):
    return str(text).replace("\\", "\\\\").replace("'", "\\'")


def guard_environment():
    out = subprocess.run(["docker", "exec", APP_CONTAINER, "printenv",
                          "DEPLOYMENT_ID"], capture_output=True, text=True)
    assert out.stdout.strip() == "sumaiboard-g104test", out.stdout
    assert sql("SELECT DATABASE()") == DB_NAME
    fake_env = subprocess.run(
        ["docker", "exec", APP_CONTAINER, "printenv", "FAKETIME"],
        capture_output=True, text=True).stdout.strip()
    app_date = subprocess.run(
        ["docker", "exec", APP_CONTAINER, "date", "-u", "+%Y-%m-%d"],
        capture_output=True, text=True).stdout.strip()
    assert fake_env and fake_env.startswith(app_date), (
        f"faketime NOT in effect: FAKETIME={fake_env!r} "
        f"app date={app_date!r}")
    print(f"environment guard OK (DEPLOYMENT_ID=sumaiboard-g104test, faketime={fake_env})")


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
            with self.opener.open(req) as resp:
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
                         capture_output=True, text=True)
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
    if bases:
        base_id = sorted(bases, key=lambda r: (r["version"], r["id"]))[-1]["id"]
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
            if sv == 200 and vrow["status"] == "ACTIVE":
                lrefs = vrow.get("legal_source_refs") or {}
                bid = lrefs.get("baseline_id") if isinstance(lrefs, dict) else None
                if bid is None or int(bid) == int(base_id):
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



