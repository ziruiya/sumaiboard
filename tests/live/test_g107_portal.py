"""G1-07 C-07-2 PORTAL open-form suite (G107P-).

Verifies the portal download open form: when the g104 provision gate
evaluates PASSED for PORTAL_VIEW (portal_evaluation), the portal
download binds the consent, registers qualification_check=PASSED,
issues an internal execution receipt (executor_id="portal-view"),
records RECORD_COMPLETED and returns the actual file bytes; the
04-side completion evaluation then reads the delivery as completed.
Every failure shape stays fail-closed: FAILED registration, no bytes,
never completed; file-integrity failure is 422 with no attempt.
"""
import hashlib
import http.cookiejar
import json
import sys
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, ".")
import g104harness as h

G106 = "/api/rental/g106"
G104 = "/api/rental/g104"
PORTAL = f"{G106}/portal"

_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once


class _B(dict):
    def __missing__(self, key):
        return None


_orig_client_call = h.Client.call


def _wrapped_call(self, method, path, payload=None):
    status, body = _orig_client_call(self, method, path, payload)
    if isinstance(body, dict) and not isinstance(body, _B):
        body = _B(body)
    return status, body


h.Client.call = _wrapped_call

h.guard_environment()
manager = h.demo(2)          # user 2, manager
exec_c = h.guest()           # user 4, executive

TAG = uuid.uuid4().hex[:8]


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience
        return ""


def esc(text):
    return h.sql_escape(str(text))


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def detail_of(body):
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("error") or "")
    return str(body)


def ins(statement):
    sql1("SET FOREIGN_KEY_CHECKS=0; " + statement
         + "; SET FOREIGN_KEY_CHECKS=1")


def raw_get(client, path):
    """Raw byte fetch through the client's own session jar."""
    req = urllib.request.Request(h.BASE + path, method="GET")
    req.add_header("X-Requested-With", "XMLHttpRequest")
    req.add_header("Origin", h.BASE)
    try:
        with client.opener.open(req, timeout=60) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def user_client(code):
    existing = sql1(
        f"SELECT id FROM users WHERE employee_code='{code}' LIMIT 1")
    if not existing:
        sql1(f"""INSERT INTO users (name, role, store_id, employee_code,
               display_name, password_hash, account_status,
               must_change_password)
               SELECT name, role, store_id, '{code}', display_name,
                      password_hash, 'ACTIVE', 0 FROM users
               WHERE id=4""")
    user_id = _int(sql1(
        f"SELECT id FROM users WHERE employee_code='{code}' LIMIT 1"))
    client = h.Client()

    def _issue():
        token = "tok-" + uuid.uuid4().hex + uuid.uuid4().hex
        digest = hashlib.sha256(token.encode()).hexdigest()
        sql1(f"""INSERT INTO auth_sessions (id, user_id, token_hash,
               created_at, last_seen_at, expires_at, auth_stage,
               auth_epoch, policy_epoch)
               VALUES (UUID(), {user_id}, '{digest}',
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR),
                       DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR),
                       'FULL', 1, 2)""")
        client.jar.clear()
        cookie = http.cookiejar.Cookie(
            version=0, name="mallboard_session", value=token, port=None,
            port_specified=False, domain="127.0.0.1",
            domain_specified=False, domain_initial_dot=False, path="/",
            path_specified=True, secure=False, expires=None, discard=True,
            comment=None, comment_url=None, rest={})
        client.jar.set_cookie(cookie)

    _issue()
    client._reauth = _issue
    return client, user_id


# ---------------------------------------------------------------------
# Fixtures: three fictional landlords, one contract + one PERIODIC_REPORT
# instance + one OWNER_VISIBLE link each.
# ---------------------------------------------------------------------
CONTENT = b"G107P-PORTAL-REPORT-BYTES-" + TAG.encode() + b"\n"
EVID, _ = h.make_stored_file(f"g107p-evid-{TAG}")


def mk_landlord(tag):
    pcode = f"G107P-{tag}-{TAG}"
    ins(f"""INSERT INTO parties (tenant_id, party_code, party_type,
         display_name, status, created_by, updated_by)
         VALUES (1, '{pcode}', 'INDIVIDUAL', 'G107P Owner {tag}',
                 'ACTIVE', 4, 4)""")
    pid = _int(sql1(f"SELECT id FROM parties WHERE party_code='{pcode}'"))
    ccode = f"G107PC-{tag}-{TAG}"
    ins(f"""INSERT INTO management_contracts (tenant_id, contract_code,
         owner_party_id, principal_party_id, payee_party_id,
         acquisition_channel, accepted_date, start_date,
         assigned_user_id, fee_plan_id, fee_plan_version,
         fee_plan_snapshot, charge_rule_snapshot, settlement_cutoff_day,
         remittance_day, deposit_custodian, status, created_by, updated_by)
         VALUES (1, '{ccode}', {pid}, {pid}, {pid}, 'DIRECT',
                 '2026-01-01', '2026-01-01', 2, 1, 1, '{{}}', '{{}}',
                 25, 10, 'COMPANY', 'ACTIVE', 4, 4)""")
    cid = _int(sql1(
        f"SELECT id FROM management_contracts WHERE contract_code='{ccode}'"))
    fid, _digest = h.make_stored_file(f"g107p-doc-{tag}-{TAG}",
                                      content=CONTENT)
    pkg = hashlib.sha256(f"g107ppkg-{tag}-{TAG}".encode()).hexdigest()
    ins(f"""INSERT INTO document_instances (tenant_id, document_type,
         legal_class, legal_applicability, intake_kind,
         template_version_id, management_contract_id,
         recipient_party_id, subject_refs, business_root_key,
         content_snapshot, content_hash, package_hash, file_id,
         status, created_by, updated_by)
         VALUES (1, 'PERIODIC_REPORT', 'STATUTORY', 'APPLICABLE',
                 'NORMAL', 1, {cid}, {pid}, '{{}}',
                 'G107P-ROOT-{tag}-{TAG}', '{{}}', '{pkg}', '{pkg}',
                 {fid}, 'ISSUED', 4, 4)""")
    inst_id = _int(sql1("SELECT id FROM document_instances "
                        f"WHERE business_root_key='G107P-ROOT-{tag}-{TAG}'"))
    ins(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
         entity_id, link_role, visibility_class, linked_by, created_by,
         updated_by)
         VALUES (1, {fid}, 'MANAGEMENT_CONTRACT', {cid},
                 'REPORT', 'OWNER_VISIBLE', 4, 4, 4)""")
    link_id = _int(sql1(f"SELECT id FROM file_links WHERE file_id={fid} "
                        "AND entity_type='MANAGEMENT_CONTRACT'"))
    return pid, cid, fid, inst_id, link_id


P1, C1, F1, INST1, LINK1 = mk_landlord("P1")
P2, C2, F2, INST2, LINK2 = mk_landlord("P2")
P3, C3, F3, INST3, LINK3 = mk_landlord("P3")

# Tampered-body fixture (integrity case) and the non-OWNER_VISIBLE
# link MUST exist before the enablement decision: the section 14.2
# premise visibility_digest covers every file_links row, so any link
# created after the decision would suspend the scope as a premise
# mismatch instead of exercising the intended refusal.
F4, _ = h.make_stored_file(f"g107p-tampered-{TAG}", content=CONTENT)
key4 = sql1(f"SELECT storage_key FROM stored_files WHERE id={F4}")
h.write_stored_file_physical(key4, b"TAMPERED-BYTES")
pkg4 = hashlib.sha256(f"g107ppkg-tampered-{TAG}".encode()).hexdigest()
ins(f"""INSERT INTO document_instances (tenant_id, document_type,
     legal_class, legal_applicability, intake_kind,
     template_version_id, management_contract_id,
     recipient_party_id, subject_refs, business_root_key,
     content_snapshot, content_hash, package_hash, file_id,
     status, created_by, updated_by)
     VALUES (1, 'PERIODIC_REPORT', 'STATUTORY', 'APPLICABLE',
             'NORMAL', 1, {C1}, {P1}, '{{}}',
             'G107P-ROOT-TAMPER-{TAG}', '{{}}', '{pkg4}', '{pkg4}',
             {F4}, 'ISSUED', 4, 4)""")
INST4 = _int(sql1("SELECT id FROM document_instances "
                  f"WHERE business_root_key='G107P-ROOT-TAMPER-{TAG}'"))
ins(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
     entity_id, link_role, visibility_class, linked_by, created_by,
     updated_by)
     VALUES (1, {F4}, 'MANAGEMENT_CONTRACT', {C1},
             'REPORT', 'OWNER_VISIBLE', 4, 4, 4)""")
LINK4 = _int(sql1(f"SELECT id FROM file_links WHERE file_id={F4} "
                  "AND entity_type='MANAGEMENT_CONTRACT'"))
F5, _ = h.make_stored_file(f"g107p-hidden-{TAG}", content=CONTENT)
pkg5 = hashlib.sha256(f"g107ppkg-hidden-{TAG}".encode()).hexdigest()
ins(f"""INSERT INTO document_instances (tenant_id, document_type,
     legal_class, legal_applicability, intake_kind,
     template_version_id, management_contract_id,
     recipient_party_id, subject_refs, business_root_key,
     content_snapshot, content_hash, package_hash, file_id,
     status, created_by, updated_by)
     VALUES (1, 'PERIODIC_REPORT', 'STATUTORY', 'APPLICABLE',
             'NORMAL', 1, {C1}, {P1}, '{{}}',
             'G107P-ROOT-HIDDEN-{TAG}', '{{}}', '{pkg5}', '{pkg5}',
             {F5}, 'ISSUED', 4, 4)""")
INST5 = _int(sql1("SELECT id FROM document_instances "
                  f"WHERE business_root_key='G107P-ROOT-HIDDEN-{TAG}'"))
ins(f"""INSERT INTO file_links (tenant_id, file_id, entity_type,
     entity_id, link_role, visibility_class, linked_by, created_by,
     updated_by)
     VALUES (1, {F5}, 'MANAGEMENT_CONTRACT', {C1},
             'REPORT', 'INTERNAL', 4, 4, 4)""")
LINK_HIDDEN = _int(sql1(
    f"SELECT id FROM file_links WHERE file_id={F5} "
    "AND visibility_class='INTERNAL' ORDER BY id DESC LIMIT 1"))
check("G107P-FIX: fictional landlords, contracts, PERIODIC_REPORT "
      "instances and OWNER_VISIBLE links exist",
      all(x > 0 for x in (P1, C1, F1, INST1, LINK1,
                          P2, C2, F2, INST2, LINK2,
                          P3, C3, F3, INST3, LINK3,
                          INST4, LINK4, INST5, LINK_HIDDEN)),
      f"{(P1, C1, INST1, LINK1)} {(P2, INST2, LINK2)} {(P3, INST3, LINK3)}")

# One binding per user: each landlord gets its own owner user.
OWNER, OWNER_UID = user_client(f"G107P-OWN1-{TAG}")
OWNER2, OWNER2_UID = user_client(f"G107P-OWN2-{TAG}")
OWNER3, OWNER3_UID = user_client(f"G107P-OWN3-{TAG}")


def checklist():
    return [
        {"key": "auth_config", "evidence_file_id": EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:00:00"},
        {"key": "visibility_classification", "evidence_file_id": EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:05:00"},
        {"key": "delivery_path", "evidence_file_id": EVID,
         "verified_by": 4, "verified_at": "2026-11-30T10:10:00"},
    ]


st, body = exec_c.call("POST", f"{PORTAL}/enablement/decide", {
    "decision": "ENABLED", "checklist": checklist()})
check("G107P-FIX: executive ENABLED decision succeeds",
      st in (200, 201) and body.get("decision") == "ENABLED",
      f"{st} {body}")


def bind(party_id, contract_id, client):
    st_, body_ = manager.call("POST", f"{PORTAL}/invitations", {
        "party_id": party_id, "contract_id": contract_id})
    cred = body_.get("credential") or ""
    st2, body2 = client.call("POST", f"{PORTAL}/invitations/bind", {
        "credential": cred})
    return st2, body2


for _p, _c, _cl, _tag in ((P1, C1, OWNER, "P1"), (P2, C2, OWNER2, "P2"),
                          (P3, C3, OWNER3, "P3")):
    _st, _body = bind(_p, _c, _cl)
    check(f"G107P-FIX: owner binding ACTIVE for {_tag}",
          _st == 201 and _body.get("binding_status") == "ACTIVE",
          f"{_st} {_body}")


def make_consent(party_id):
    st_, c_ = manager.call("POST", f"{G104}/consents", {
        "party_id": party_id,
        "scope_type": "ALL_STATUTORY",
        "method_types": ["PORTAL_VIEW"],
        "record_format": "PDF",
        "presentation_snapshot": {
            "version": "v1", "presented_at": "2026-11-10T01:00:00Z",
            "channel": "WEB"},
        "acquisition_channel": "WEB",
        "confirmer_evidence": "G107P consent fixture",
        "evidence_file_id": EVID,
        "consent_obtained_at": "2026-11-10T02:00:00Z",
    })
    assert st_ == 201, (st_, c_)
    st2, c2 = exec_c.call(
        "POST", f"{G104}/consents/{c_['id']}/activate", {})
    assert st2 == 200 and c2.get("status") == "ACTIVE", (st2, c2)
    return _int(c_["id"])


CONSENT1 = make_consent(P1)
CONSENT3 = make_consent(P3)
grant1 = sql1("SELECT COUNT(*) FROM consent_grants WHERE tenant_id=1 "
              f"AND consent_id={CONSENT1} "
              "AND document_type='PERIODIC_REPORT' "
              "AND method_type='PORTAL_VIEW' AND grant_status='ACTIVE'")
check("G107P-FIX: ACTIVE consent grant exists for "
      "(PERIODIC_REPORT, PORTAL_VIEW)",
      grant1 == "1", f"grant={grant1} consent={CONSENT1}")

# P3 carries a malformed provision-block scope row: the gate must be
# unable to evaluate it (fail-closed), never a 500.
ins(f"""INSERT INTO provision_blocks (tenant_id, party_id, scope,
     received_at, recorded_at, source_note, status, recorded_by,
     created_by, updated_by)
     VALUES (1, {P3}, '{{"document_types": "bogus"}}',
             '2026-11-20 02:00:00', UTC_TIMESTAMP(),
             'G107P malformed scope fixture', 'ACTIVE_BLOCK', 2, 2, 2)""")


def attempt_count(inst_id):
    return _int(sql1("SELECT COUNT(*) FROM document_deliveries "
                     f"WHERE tenant_id=1 AND instance_id={inst_id}"))


def latest_attempt(inst_id):
    raw = sql1("SELECT CONCAT(id, '|', qualification_check, '|', "
               "COALESCE(consent_id, 'NULL'), '|', channel, '|', method) "
               "FROM document_deliveries WHERE tenant_id=1 "
               f"AND instance_id={inst_id} ORDER BY id DESC LIMIT 1")
    parts = (raw or "").split("|")
    return parts if len(parts) == 5 else ["", "", "", "", ""]


def delivery_status(inst_id):
    st_, body_ = manager.call(
        "GET", f"{G104}/instances/{inst_id}/delivery-status")
    return st_, body_


# ---------------------------------------------------------------------
# Positive: consent + gate PASSED -> bytes, PASSED registration with
# consent bound, receipt + RECORD_COMPLETED, completed=True.
# ---------------------------------------------------------------------
before = attempt_count(INST1)
st, data, _hdrs = raw_get(OWNER, f"{PORTAL}/files/{LINK1}/download")
after = attempt_count(INST1)
check("G107P-P01: portal download returns the exact stored bytes when "
      "the provision gate passes", st == 200 and data == CONTENT,
      f"st={st} len={len(data or b'')} expected={len(CONTENT)}")
check("G107P-P02: exactly one delivery attempt is registered",
      after == before + 1, f"{before}->{after}")
att = latest_attempt(INST1)
DELIV1 = _int(att[0])
check("G107P-P03: attempt is PASSED with the consent bound "
      "(SYSTEM_EXECUTED / PORTAL_VIEW)",
      att[1] == "PASSED" and _int(att[2]) == CONSENT1
      and att[3] == "SYSTEM_EXECUTED" and att[4] == "PORTAL_VIEW",
      f"attempt={att} consent={CONSENT1}")
receipt = sql1("SELECT CONCAT(executor_id, '|', result) "
               "FROM delivery_execution_receipts WHERE tenant_id=1 "
               f"AND delivery_id={DELIV1} ORDER BY id DESC LIMIT 1")
event = sql1("SELECT COUNT(*) FROM delivery_events WHERE tenant_id=1 "
             f"AND delivery_id={DELIV1} AND event_type='RECORD_COMPLETED' "
             "AND receipt_id IS NOT NULL AND occurred_at="
             "(SELECT executed_at FROM delivery_execution_receipts "
             f"WHERE id=delivery_events.receipt_id)")
check("G107P-P04: internal receipt (executor_id=portal-view, SUCCESS) "
      "and a RECORD_COMPLETED event bound to it with "
      "occurred_at == executed_at exist",
      receipt == "portal-view|SUCCESS" and event == "1",
      f"receipt={receipt} event={event}")
st, body = delivery_status(INST1)
mine = [a for a in (body.get("attempts") or [])
        if _int(a.get("id")) == DELIV1]
check("G107P-P05: delivery-status reads the portal attempt as "
      "completed and the instance as delivered",
      st == 200 and len(mine) == 1 and mine[0].get("completed") is True
      and body.get("delivered") is True,
      f"{st} {mine} delivered={body.get('delivered')}")

# ---------------------------------------------------------------------
# Negative 1: no consent (P2) -> FAILED registration, no bytes.
# ---------------------------------------------------------------------
before = attempt_count(INST2)
st, data, _hdrs = raw_get(OWNER2, f"{PORTAL}/files/{LINK2}/download")
after = attempt_count(INST2)
is_json_meta = False
try:
    is_json_meta = _int(json.loads(data.decode()).get("delivery_id")) > 0
except Exception:  # noqa: BLE001
    is_json_meta = False
att = latest_attempt(INST2)
check("G107P-N01: without consent the download registers FAILED, "
      "binds no consent and returns no file bytes",
      st == 200 and data != CONTENT and is_json_meta
      and after == before + 1 and att[1] == "FAILED" and att[2] == "NULL",
      f"st={st} json={is_json_meta} {before}->{after} attempt={att}")
st, body = delivery_status(INST2)
check("G107P-N02: the no-consent attempt is not completed",
      st == 200 and body.get("delivered") is False
      and all(a.get("completed") is False
              for a in (body.get("attempts") or [])),
      f"{st} {body.get('attempts')}")

# ---------------------------------------------------------------------
# Negative 2: a provision block beats the consent (P1).
# ---------------------------------------------------------------------
st_blk, blk = manager.call("POST", f"{G104}/provision-blocks", {
    "party_id": P1,
    "scope": {"document_types": [], "method_types": ["PORTAL_VIEW"]},
    "received_at": "2026-11-22T02:00:00Z",
    "source_note": "G107P block-beats-consent fixture",
})
before = attempt_count(INST1)
st, data, _hdrs = raw_get(OWNER, f"{PORTAL}/files/{LINK1}/download")
after = attempt_count(INST1)
att = latest_attempt(INST1)
check("G107P-N03: a provision block beats the consent (FAILED "
      "registration, no bytes)",
      st_blk == 201 and st == 200 and data != CONTENT
      and after == before + 1 and att[1] == "FAILED",
      f"blk={st_blk} st={st} {before}->{after} attempt={att}")
st_rel, _ = manager.call(
    "POST", f"{G104}/provision-blocks/{_int(blk.get('id'))}/release",
    {"confirmed": True})
check("G107P-N04: the fixture block is released afterwards",
      st_rel == 200, f"{st_rel}")

# ---------------------------------------------------------------------
# Negative 3: malformed block scope (P3) -> evaluation impossible,
# fail-closed, never a 500.
# ---------------------------------------------------------------------
before = attempt_count(INST3)
st, data, _hdrs = raw_get(OWNER3, f"{PORTAL}/files/{LINK3}/download")
after = attempt_count(INST3)
att = latest_attempt(INST3)
check("G107P-N05: a malformed provision-block scope makes the gate "
      "unevaluable: fail-closed FAILED registration, no bytes, no 500",
      st == 200 and data != CONTENT and after == before + 1
      and att[1] == "FAILED",
      f"st={st} {before}->{after} attempt={att}")

# ---------------------------------------------------------------------
# Negative 4: file integrity failure -> 422 E-PORTAL-FILE-INTEGRITY,
# no attempt registered. (Fixture created before the enablement
# decision, above, so the premise digests stay matched.)
# ---------------------------------------------------------------------
before = attempt_count(INST4)
st, data, _hdrs = raw_get(OWNER, f"{PORTAL}/files/{LINK4}/download")
after = attempt_count(INST4)
check("G107P-N06: a tampered stored file is refused 422 "
      "E-PORTAL-FILE-INTEGRITY and registers no attempt",
      st == 422 and b"E-PORTAL-FILE-INTEGRITY" in (data or b"")
      and after == before,
      f"st={st} {before}->{after} body={data[:120]!r}")

# ---------------------------------------------------------------------
# Negative 5: generic execute / manual portal rejection is unchanged.
# ---------------------------------------------------------------------
st_ex, b_ex = manager.call("POST", f"{G104}/deliveries/execute", {
    "instance_id": INST1, "method": "PORTAL_VIEW",
    "destination_snapshot": {"party_id": P1},
    "execution_idempotency_key": f"g107p-ex-{uuid.uuid4().hex[:8]}",
})
st_man, b_man = manager.call("POST", f"{G104}/deliveries/register-manual", {
    "instance_id": INST1, "method": "PORTAL_VIEW",
    "destination_snapshot": {"party_id": P1},
})
check("G107P-N07: generic execute and manual registration still "
      "reject PORTAL_VIEW (422)",
      st_ex == 422 and st_man == 422,
      f"execute={st_ex} {b_ex} manual={st_man} {b_man}")

# ---------------------------------------------------------------------
# Negative 6: section 14.2 gate shape unchanged - non-OWNER_VISIBLE
# link and unbound party are 403 and register no attempt.
# ---------------------------------------------------------------------
before = attempt_count(INST5)
st, data, _hdrs = raw_get(OWNER, f"{PORTAL}/files/{LINK_HIDDEN}/download")
after = attempt_count(INST5)
check("G107P-N08: a non-OWNER_VISIBLE link is refused 403 by the "
      "14.2 gate and registers no attempt",
      st == 403 and after == before,
      f"st={st} {before}->{after}")
st_view, _b = manager.call("GET", f"{PORTAL}/parties/{P2}")
check("G107P-N09: portal view for a party the caller is not bound to "
      "is refused 403 (14.2 gate unchanged)",
      st_view == 403, f"{st_view}")

h.finish()
