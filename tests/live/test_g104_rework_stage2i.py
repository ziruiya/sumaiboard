"""RW-6 Stage 2 R3 sub-batch E1: R2-03 / R2-04 provenance binding.

Frozen rules (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R2-20261207 s3):
 R2-03: the G1-03 generation provenance must bind the ACTUAL rendered
   content snapshot hash, the FULL financial source-reference set and the
   statistics cutoff; register-03 must verify the complete binding
   (a caller-submitted snapshot that differs from what 03 generated is
   rejected even on FIRST registration), must verify the physical stored
   file bytes (not only stored_files metadata), and register-03 /
   its idempotent retry are restricted to the 03 service identity --
   an ordinary manager session must not act as the 03 service.
 R2-04: a template version id alone does not prove participation. If 03
   uses its fixed renderer style, the fixed style is registered as such;
   if a G1-04 template version is claimed, the generation must bind that
   version content hash + the title actually rendered from it, and the
   generation fact date must lie inside the version actual interval
   [actual_from, actual_to] (same inclusive reading as the issue gate DC-14).
"""
import base64
import hashlib
import json
import subprocess
import urllib.error
import urllib.request
import uuid

import g104harness as h

SERVICE_TOKEN = "g103-service-token-for-tests"
REG = "/instances/register-03"


def tag():
    return uuid.uuid4().hex[:10]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def canonical_sha(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


class ServiceClient(h.Client):
    """03 service identity: header token only, no user session."""

    def _call_once(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(h.BASE + path, data=data, method=method)
        req.add_header("X-Requested-With", "XMLHttpRequest")
        req.add_header("Origin", h.BASE)
        req.add_header("X-G103-Service-Token", SERVICE_TOKEN)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw or "null")
            except json.JSONDecodeError:
                return error.code, {"raw": raw}


def write_physical(storage_key, content: bytes):
    b64 = base64.b64encode(content).decode()
    script = ("import base64,os;"
              "p=os.path.join('/app/attachments', %r);"
              "os.makedirs(os.path.dirname(p),exist_ok=True);"
              "open(p,'wb').write(base64.b64decode(%r))") % (storage_key, b64)
    out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "python3", "-c", script],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[:300]


def make_file_with_fact(tag_, content, fact):
    file_id, sha = h.make_stored_file(tag_, content=content)
    key = h.sql(f"SELECT storage_key FROM stored_files WHERE id={file_id}")
    write_physical(key, content)
    fact = dict(fact, event_id=f"g103:{file_id}", file_id=file_id, file_sha256=sha)
    h.sql("UPDATE stored_files SET g104_generation_fact="
          f"'{h.sql_escape(json.dumps(fact))}' WHERE id={file_id}")
    return file_id, sha, fact


def v2_fact(snapshot, **over):
    fact = dict(document_type="SETTLEMENT_STATEMENT", source_fact_type="確定",
                template_version_id=None, style_version_id="g103:settlement_statement:v1",
                management_contract_id=contract, recipient_party_id=party,
                content_snapshot=snapshot, rendered_content_hash=canonical_sha(snapshot),
                source_refs={"source_settlement_ids": [1], "entity_type": "SETTLEMENT",
                             "entity_id": 1},
                statistics_as_of="2026-01-31T00:00:00Z", fact_date="2026-01-01",
                render_mode="FIXED_STYLE", template_content_hash=None,
                template_title=None,
                rendered_scope={"title": "caller", "headers": "fixed_renderer",
                                "rows": "fixed_renderer"})
    fact.update(over)
    return fact


def payload_for(fact, **over):
    p = dict(source_event_id=fact["event_id"], document_type=fact["document_type"],
             source_fact_type=fact["source_fact_type"],
             template_version_id=fact.get("template_version_id"),
             style_version_id=fact.get("style_version_id"),
             file_id=fact["file_id"], file_sha256=fact["file_sha256"],
             management_contract_id=fact["management_contract_id"],
             recipient_party_id=fact["recipient_party_id"],
             content_snapshot=fact.get("content_snapshot"),
             applicability_mode="FULL")
    p.update(over)
    return p


def expect_reject(name, client, payload):
    s, b = client.call("POST", h.G104 + REG, payload)
    h.check(name, 400 <= s < 500, f"{s} {b}")
    return s, b


def template_chain(activation_date):
    """Create + approve + activate a SETTLEMENT_STATEMENT template version."""
    h.ensure_doc_type(manager, "SETTLEMENT_STATEMENT")
    s, tmpl = manager.call("POST", f"{h.G104}/templates", {
        "document_type": "SETTLEMENT_STATEMENT",
        "template_name": f"E1-{tag()}", "description": "E1"})
    assert s == 201, (s, tmpl)
    s, ver = manager.call("POST", f"{h.G104}/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": "E1精算書", "items": [], "checklist": []},
        "legal_source_refs": {}, "planned_from": "2025-01-01"})
    assert s == 201, (s, ver)
    s, b = executive.call("POST", f"{h.G104}/template-versions/{ver['id']}/approve", {})
    assert s == 200, (s, b)
    s, b = manager.call("POST", f"{h.G104}/template-versions/{ver['id']}/activate",
                        {"activation_date": activation_date})
    assert s == 200, (s, b)
    s, vrow = manager.call("GET", f"{h.G104}/template-versions/{ver['id']}")
    assert s == 200
    return ver["id"], vrow["content_hash"]


def make_settlement(month="2026-01-01"):
    """Fresh contract+party per settlement (uq_os_active_month is per contract)."""
    pty = h.clone_party("E1S")
    ctr = h.clone_contract("E1S", owner_party_id=pty)
    code = f"E1-{tag()}"
    h.sql(f"""INSERT INTO owner_settlements
          (tenant_id, settlement_code, management_contract_id, settlement_month,
           settlement_kind, cutoff_date, opening_available_balance, collected_income,
           management_fee, approved_expenses, adjustment_amount, payable_amount,
           closing_available_balance, outstanding_expense_balance, calculation_snapshot, status)
          VALUES (1, '{code}', {ctr}, '{month}', 'REGULAR', '2026-01-31',
                  0, 0, 0, 0, 0, 0, 0, 0, '{{}}', 'FINALIZED')""")
    sid = int(h.sql(f"SELECT id FROM owner_settlements WHERE settlement_code='{code}'"))
    return sid, ctr, pty


def generate_settlement(settlement_id, template_version_id=None):
    body = {"settlement_id": settlement_id}
    if template_version_id is not None:
        body["template_version_id"] = template_version_id
    s, gen = executive.call("POST", "/api/rental/g103/reports/settlement-statement/generate", body)
    assert s == 201, (s, gen)
    fact = json.loads(h.sql(
        f"SELECT g104_generation_fact FROM stored_files WHERE id={gen['file_id']}"))
    return gen, fact


def real_payload(gen, fact, ctr=None, pty=None, **over):
    p = dict(source_event_id=gen["source_event_id"], document_type="SETTLEMENT_STATEMENT",
             source_fact_type=fact.get("source_fact_type"),
             template_version_id=fact.get("template_version_id"),
             style_version_id=fact.get("style_version_id"),
             file_id=gen["file_id"], file_sha256=gen["sha256"],
             management_contract_id=ctr if ctr is not None else fact.get("management_contract_id"),
             recipient_party_id=pty if pty is not None else fact.get("recipient_party_id"),
             content_snapshot=fact.get("content_snapshot"),
             applicability_mode="FULL")
    p.update(over)
    return p


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive
svc = ServiceClient()
party = h.clone_party("E1")
contract = h.clone_contract("E1", owner_party_id=party)

# --- E1-05a: ordinary manager must NOT act as the 03 service identity ----
snap = {"title": "E1固定", "headers": ["項目", "金額・内容"], "rows": [["対象月", "2026-01-01"]]}
fid, sha, fact = make_file_with_fact("e1-mgr", b"%PDF-1.4 e1-mgr\n", v2_fact(snap))
expect_reject("E1-05a manager session calling register-03 is rejected (not 03 service)",
              manager, payload_for(fact))
s, created = svc.call("POST", h.G104 + REG, payload_for(fact))
h.check("E1-05b 03 service identity registers (201)", s == 201, f"{s} {created}")
s2, replay = svc.call("POST", h.G104 + REG, payload_for(fact))
h.check("E1-05c 03 service identity idempotent retry returns same instance",
        s2 == 201 and replay.get("id") == created.get("id"), f"{s2} {replay}")

# --- E1-01: forged snapshot on FIRST registration (real 03 generation) ---
sid, c1, p1 = make_settlement()
gen, gfact = generate_settlement(sid)
h.check("E1-00 generation binds rendered content hash + source refs + statistics cutoff",
        bool(gfact.get("rendered_content_hash")) and isinstance(gfact.get("content_snapshot"), dict)
        and isinstance(gfact.get("source_refs"), dict) and bool(gfact.get("statistics_as_of")),
        json.dumps(gfact)[:300])
forged = dict(gfact.get("content_snapshot") or {"title": "forged"}, rows=[["収納", 999999999]])
expect_reject("E1-01 first registration with snapshot != generated content is rejected",
              svc, real_payload(gen, gfact, c1, p1, content_snapshot=forged))
expect_reject("E1-01m manager cannot bypass the binding either",
              manager, real_payload(gen, gfact, c1, p1, content_snapshot=forged))
cnt = int(h.sql(f"SELECT COUNT(*) FROM document_instances WHERE source_event_id='{gen['source_event_id']}'"))
h.check("E1-01b forged first registration created no instance", cnt == 0, f"cnt={cnt}")
s, ok = svc.call("POST", h.G104 + REG, real_payload(gen, gfact, c1, p1))
h.check("E1-01c registration with the exact generated snapshot succeeds", s == 201, f"{s} {ok}")

# --- E1-02/03: source refs + statistics cutoff binding -------------------
_s2, c2, p2 = make_settlement()
gen2, gfact2 = generate_settlement(_s2)
expect_reject("E1-02 submitted source_refs tampered -> rejected",
              svc, real_payload(gen2, gfact2, c2, p2, source_refs={"source_settlement_ids": [999999]}))
expect_reject("E1-02m manager + tampered source_refs -> rejected",
              manager, real_payload(gen2, gfact2, c2, p2, source_refs={"source_settlement_ids": [999999]}))
expect_reject("E1-03 submitted statistics_as_of mismatched -> rejected",
              svc, real_payload(gen2, gfact2, c2, p2, statistics_as_of="1999-01-01T00:00:00Z"))
cnt2 = int(h.sql(f"SELECT COUNT(*) FROM document_instances WHERE source_event_id='{gen2['source_event_id']}'"))
h.check("E1-02c tampered binding attempts created no instance", cnt2 == 0, f"cnt={cnt2}")
snap3 = {"title": "E1欠落", "headers": [], "rows": []}
fact3 = v2_fact(snap3)
del fact3["statistics_as_of"]
fid3, _, fact3 = make_file_with_fact("e1-nostat", b"%PDF-1.4 e1-nostat\n", fact3)
expect_reject("E1-02b generation missing statistics_as_of -> registration rejected",
              svc, payload_for(fact3))
expect_reject("E1-02bm manager + missing statistics_as_of -> rejected",
              manager, payload_for(fact3))

# --- E1-04: physical file replaced, metadata hash unchanged --------------
_s4, c4, p4 = make_settlement()
gen4, gfact4 = generate_settlement(_s4)
key4 = h.sql(f"SELECT storage_key FROM stored_files WHERE id={gen4['file_id']}")
write_physical(key4, b"%PDF-1.4 REPLACED-BYTES\n")
expect_reject("E1-04 physical file bytes replaced (DB sha unchanged) -> rejected",
              svc, real_payload(gen4, gfact4, c4, p4))
expect_reject("E1-04m manager + replaced physical file -> rejected",
              manager, real_payload(gen4, gfact4, c4, p4))
cnt4 = int(h.sql(f"SELECT COUNT(*) FROM document_instances WHERE source_event_id='{gen4['source_event_id']}'"))
h.check("E1-04b replaced-file attempts created no instance", cnt4 == 0, f"cnt={cnt4}")

# --- E1-06: template claim without participation vs honest fixed style --
ver_id, ver_hash = template_chain("2026-01-01")
snap6 = {"title": "E1虚偽", "headers": [], "rows": []}
fact6 = v2_fact(snap6, template_version_id=ver_id)  # render_mode stays FIXED_STYLE, no template hash
fid6, _, fact6 = make_file_with_fact("e1-fake-tpl", b"%PDF-1.4 e1-fake\n", fact6)
expect_reject("E1-06 template id claimed but no rendered participation bound -> rejected",
              svc, payload_for(fact6))
expect_reject("E1-06m manager + unproven template claim -> rejected",
              manager, payload_for(fact6))
snap6b = {"title": "E1正直", "headers": [], "rows": []}
fid6b, _, fact6b = make_file_with_fact("e1-honest", b"%PDF-1.4 e1-honest\n", v2_fact(snap6b))
s, b = svc.call("POST", h.G104 + REG, payload_for(fact6b))
h.check("E1-06b honest fixed-style registration succeeds and records the fixed style",
        s == 201 and (b.get("subject_refs") or {}).get("style_version_id") == fact6b["style_version_id"],
        f"{s} {b}")

# --- E1-07: fact date vs template actual interval -------------------------
ver_out, _ = template_chain("2026-06-01")
_s7, c7, p7 = make_settlement()
gen7, gfact7 = generate_settlement(_s7, template_version_id=ver_out)
expect_reject("E1-07 fact date (2026-01-01) before template actual_from (2026-06-01) -> rejected",
              svc, real_payload(gen7, gfact7, c7, p7))
expect_reject("E1-07m manager + out-of-interval fact date -> rejected",
              manager, real_payload(gen7, gfact7, c7, p7))
cnt7 = int(h.sql(f"SELECT COUNT(*) FROM document_instances WHERE source_event_id='{gen7['source_event_id']}'"))
h.check("E1-07d out-of-interval attempts created no instance", cnt7 == 0, f"cnt={cnt7}")
ver_in, _ = template_chain("2026-01-01")
_s8, c8, p8 = make_settlement()
gen8, gfact8 = generate_settlement(_s8, template_version_id=ver_in)
s, b = svc.call("POST", h.G104 + REG, real_payload(gen8, gfact8, c8, p8))
h.check("E1-07b fact date inside template actual interval registers OK",
        s == 201, f"{s} {b}")
h.check("E1-07c registered instance carries the template version that actually rendered",
        b.get("template_version_id") == ver_in, f"{b}")

h.finish()
