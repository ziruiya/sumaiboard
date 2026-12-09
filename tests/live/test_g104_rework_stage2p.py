"""RW-6 Stage 2 R4 sub-batch E: R4-06 / R4-07 (R3-R2-03-01, R3-R2-03-02,
R3-R2-04-01).

R4-06: the REAL 03 generation path must be able to pass ISSUE Gate 2
under a NON-EMPTY confirmed FINANCIAL_STATEMENT baseline. The generation
end (domain_g103.store_report_pdf) derives the snapshot `items` map from
the ACTUAL rendered rows: a baseline item is covered only when a rendered
row (or a rendered totals column) carries the baseline item's label (or
item_key) -- the item value is that row's real rendered value. Rows the
document does not render never appear in `items`, so a non-empty baseline
requiring an unrendered item still blocks ISSUE (D-6 two-sided proof is
preserved; the baseline is never emptied to make the chain pass).
Gate 6 at ISSUE must re-verify the COMPLETE v2 generation binding
established at registration (content_snapshot / rendered_content_hash /
source_refs / statistics_as_of / fact_date / render_mode /
template_content_hash / rendered_scope / template_title + the physical
file hash), not only the legacy field subset; a generation fact that was
tampered with after registration, or downgraded to the legacy field set,
must fail ISSUE.

R4-07: (1) audit104 must pass the service actor's role override so a
register-03 audit row is classified actor_role='g103_service', not
'system'. (2) register-03 must verify the template participation
consistency chain: generation template_title == actual snapshot title ==
template body_definition.title, and rendered_scope must equal the honest
scope for the render_mode; a SUPERSEDED template version missing
actual_to is an abnormal state and must be rejected at registration,
consistent with ISSUE Gate 1.
"""
import hashlib
import json
import uuid

import g104harness as h

REG = "/instances/register-03"


def tag():
    return uuid.uuid4().hex[:10]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def canonical_sha(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def post(client, path, payload):
    return client.call("POST", h.G104 + path, payload)


def setup(client, path, payload, status=201):
    actual, body = post(client, path, payload)
    assert actual == status, (path, actual, body)
    return body


def expect_reject(name, client, path, payload):
    s, b = client.call("POST", h.G104 + path, payload)
    h.check(name, 400 <= s < 500, f"{s} {b}")
    return s, b


def make_file_with_fact(tag_, content, fact):
    file_id, sha = h.make_stored_file(tag_, content=content)
    fact = dict(fact, event_id=f"g103:{file_id}", file_id=file_id, file_sha256=sha)
    set_generation_fact(file_id, fact)
    return file_id, sha, fact


def set_generation_fact(file_id, fact):
    h.sql("UPDATE stored_files SET g104_generation_fact="
          f"'{h.sql_escape(json.dumps(fact))}' WHERE id={file_id}")


def get_generation_fact(file_id):
    return json.loads(h.sql(
        f"SELECT g104_generation_fact FROM stored_files WHERE id={file_id}"))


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


def template_chain(activation_date, title="P精算書"):
    """Create + approve + activate a SETTLEMENT_STATEMENT template version."""
    h.ensure_doc_type(manager, "SETTLEMENT_STATEMENT")
    s, tmpl = manager.call("POST", f"{h.G104}/templates", {
        "document_type": "SETTLEMENT_STATEMENT",
        "template_name": f"P-{tag()}", "description": "stage2p"})
    assert s == 201, (s, tmpl)
    s, ver = manager.call("POST", f"{h.G104}/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": title, "items": [], "checklist": []},
        "legal_source_refs": {}, "planned_from": "2025-01-01"})
    assert s == 201, (s, ver)
    s, b = executive.call("POST", f"{h.G104}/template-versions/{ver['id']}/approve", {})
    assert s == 200, (s, b)
    s, b = manager.call("POST", f"{h.G104}/template-versions/{ver['id']}/activate",
                        {"activation_date": activation_date})
    assert s == 200, (s, b)
    s, vrow = manager.call("GET", f"{h.G104}/template-versions/{ver['id']}")
    assert s == 200
    return tmpl["id"], ver["id"], vrow["content_hash"]


def make_settlement(month="2026-01-01"):
    pty = h.clone_party("PS")
    ctr = h.clone_contract("PS", owner_party_id=pty)
    code = f"P-{tag()}"
    snap = json.dumps({"components": {"collected": 120000},
                       "cutoff": "2026-01-31"})
    h.sql(f"""INSERT INTO owner_settlements
          (tenant_id, settlement_code, management_contract_id, settlement_month,
           settlement_kind, cutoff_date, opening_available_balance, collected_income,
           management_fee, approved_expenses, adjustment_amount, payable_amount,
           closing_available_balance, outstanding_expense_balance, calculation_snapshot, status)
          VALUES (1, '{code}', {ctr}, '{month}', 'REGULAR', '2026-01-31',
                  0, 120000, 10000, 5000, 0, 105000, 0, 0,
                  '{h.sql_escape(snap)}', 'FINALIZED')""")
    sid = int(h.sql(f"SELECT id FROM owner_settlements WHERE settlement_code='{code}'"))
    for line_type, amount in (("MANAGEMENT_FEE", 10000), ("EXPENSE", 5000),
                              ("ADJUSTMENT", 0)):
        h.sql(f"""INSERT INTO settlement_lines
              (tenant_id, settlement_id, line_type, source_type, source_id,
               description, amount, tax_amount)
              VALUES (1, {sid}, '{line_type}', 'MANUAL', 0, '', {amount}, 0)""")
    return sid, ctr, pty


def generate_settlement(settlement_id, template_version_id=None):
    body = {"settlement_id": settlement_id}
    if template_version_id is not None:
        body["template_version_id"] = template_version_id
    s, gen = executive.call("POST", "/api/rental/g103/reports/settlement-statement/generate", body)
    assert s == 201, (s, gen)
    return gen, get_generation_fact(gen["file_id"])


def real_payload(gen, fact, ctr, pty, **over):
    p = dict(source_event_id=gen["source_event_id"], document_type="SETTLEMENT_STATEMENT",
             source_fact_type=fact.get("source_fact_type"),
             template_version_id=fact.get("template_version_id"),
             style_version_id=fact.get("style_version_id"),
             file_id=gen["file_id"], file_sha256=gen["sha256"],
             management_contract_id=ctr, recipient_party_id=pty,
             content_snapshot=fact.get("content_snapshot"),
             applicability_mode="FULL")
    p.update(over)
    return p


def register_and_confirm(gen, fact, ctr, pty):
    s, inst = svc.call("POST", h.G104 + REG, real_payload(gen, fact, ctr, pty))
    assert s == 201, (s, inst)
    s2, sc = executive.call("POST", f"{h.G104}/instances/{inst['id']}/second-confirm", {})
    assert s2 == 200, (s2, sc)
    return inst


def issue(inst_id, status, reason=None):
    s, b = manager.call("POST", f"{h.G104}/instances/{inst_id}/issue",
                        {"fact_date": "2026-02-01"})
    ok = s == status and (reason is None or reason in str(b.get("detail")))
    return s, b, ok


def fs_baseline(items):
    ver_num = h.next_baseline_version("FINANCIAL_STATEMENT")
    s, base = manager.call("POST", f"{h.G104}/baselines", {
        "legal_class": "FINANCIAL_STATEMENT",
        "law_source_ref": f"P-BRIDGE-v{ver_num}"[:32],
        "items": items, "version": ver_num, "effective_from": "2025-01-01"})
    assert s == 201, (s, base)
    sc, cb = executive.call("POST", f"{h.G104}/baselines/{base['id']}/confirm", {})
    assert sc == 200, (sc, cb)
    return base["id"]


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive
svc = h.service03_client()
party = h.clone_party("P")
contract = h.clone_contract("P", owner_party_id=party)

# =====================================================================
# R4-06-01: real generation under a NON-EMPTY matching baseline issues.
# The baseline items are labelled with the financial lines the real
# renderer actually renders (収納 / 管理費 / 送金確定額); coverage must
# come from the generation itself, never from the registration caller.
# =====================================================================
_, tpl_ver, tpl_hash = template_chain("2025-01-01", title="P精算書")
fs_baseline([
    {"item_key": "fs.collected", "label": "収納", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.fee", "label": "管理費", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.payable", "label": "送金確定額", "item_kind": "DOCUMENT_ITEM"},
])
sid, c1, p1 = make_settlement()
gen1, fact1 = generate_settlement(sid, tpl_ver)
snap1 = fact1.get("content_snapshot") or {}
items1 = snap1.get("items") or {}
h.check("R4-06-01a real generation snapshot carries items derived from rendered rows",
        isinstance(items1, dict)
        and items1.get("fs.collected", {}).get("value_state") == "SET"
        and items1.get("fs.fee", {}).get("value_state") == "SET"
        and items1.get("fs.payable", {}).get("value_state") == "SET",
        json.dumps(snap1, ensure_ascii=False)[:400])
_rowvals = {r[0]: r[1] for r in (snap1.get("rows") or [])
            if isinstance(r, list) and len(r) >= 2}
h.check("R4-06-01b generated item values are the real rendered row values",
        items1.get("fs.collected", {}).get("value") == _rowvals.get("収納")
        and items1.get("fs.payable", {}).get("value") == _rowvals.get("送金確定額")
        and items1.get("fs.collected", {}).get("source_row_label") == "収納",
        json.dumps(items1, ensure_ascii=False)[:300])
inst1 = register_and_confirm(gen1, fact1, c1, p1)
s, b, ok = issue(inst1["id"], 200)
h.check("R4-06-01c real generated document ISSUES under the non-empty baseline",
        ok, f"{s} {b}")

# --- R4-07-03: the register-03 audit row is classified g103_service ---
role = h.sql("SELECT actor_role FROM audit_events "
             "WHERE action='g104.instances.register_03' "
             f"AND object_id={inst1['id']} ORDER BY id DESC LIMIT 1")
h.check("R4-07-03 register-03 audit actor_role is g103_service (not system)",
        role == "g103_service", f"actor_role={role!r}")

# =====================================================================
# R4-06-02: Gate 6 re-verifies the COMPLETE v2 binding at ISSUE.
# Fixture pattern follows stage2i: a complete crafted v2 generation fact
# (its snapshot carries the B_match coverage items, so Gate 2 passes and
# the case isolates Gate 6). Registration + second-confirm succeed, then
# the generation fact is tampered with in storage; ISSUE must refuse
# with the generation-binding reason. A legacy-subset generation fact
# must also refuse (downgrade), even though every legacy field matches.
# =====================================================================
def gate6_instance():
    snap = {"title": "P精算書", "headers": ["項目", "金額・内容"],
            "rows": [["収納", 120000], ["管理費", 10000], ["送金確定額", 105000]],
            "items": {
                "fs.collected": {"value_state": "SET", "value": 120000,
                                 "source_row_label": "収納"},
                "fs.fee": {"value_state": "SET", "value": 10000,
                           "source_row_label": "管理費"},
                "fs.payable": {"value_state": "SET", "value": 105000,
                               "source_row_label": "送金確定額"}}}
    fact = v2_fact(snap, template_version_id=tpl_ver,
                   render_mode="TEMPLATE_TITLE",
                   template_content_hash=tpl_hash, template_title="P精算書",
                   rendered_scope={"title": "template_version",
                                   "headers": "fixed_renderer",
                                   "rows": "fixed_renderer"})
    fid, sha, fact = make_file_with_fact("p-g6", b"%PDF-1.4 p-g6\n", fact)
    s, inst = svc.call("POST", h.G104 + REG, payload_for(fact))
    assert s == 201, (s, inst)
    s2, sc = executive.call("POST", f"{h.G104}/instances/{inst['id']}/second-confirm", {})
    assert s2 == 200, (s2, sc)
    return fid, inst


# (a) source_refs tampered after registration
fid, inst2 = gate6_instance()
tampered = get_generation_fact(fid)
tampered["source_refs"] = dict(tampered["source_refs"], entity_id=999999)
set_generation_fact(fid, tampered)
s, b, ok = issue(inst2["id"], 422, "生成事実")
h.check("R4-06-02a ISSUE rejects generation source_refs tampered after registration",
        ok, f"{s} {b}")

# (b) statistics_as_of tampered after registration
fid, inst3 = gate6_instance()
tampered = dict(get_generation_fact(fid), statistics_as_of="1999-01-01T00:00:00Z")
set_generation_fact(fid, tampered)
s, b, ok = issue(inst3["id"], 422, "生成事実")
h.check("R4-06-02b ISSUE rejects generation statistics_as_of tampered after registration",
        ok, f"{s} {b}")

# (c) rendered content tampered (hash no longer matches the snapshot)
fid, inst4 = gate6_instance()
tampered = get_generation_fact(fid)
snap4 = dict(tampered["content_snapshot"])
snap4["rows"] = [["収納", 999999999]] + list(snap4.get("rows") or [])[1:]
tampered["content_snapshot"] = snap4
set_generation_fact(fid, tampered)
s, b, ok = issue(inst4["id"], 422, "生成事実")
h.check("R4-06-02c ISSUE rejects generation content_snapshot/rendered hash mismatch",
        ok, f"{s} {b}")

# (d) generation fact downgraded to the legacy field subset
fid, inst5 = gate6_instance()
current = get_generation_fact(fid)
legacy = {k: current.get(k) for k in (
    "event_id", "document_type", "source_fact_type", "template_version_id",
    "style_version_id", "file_id", "file_sha256", "management_contract_id",
    "recipient_party_id", "registered_instance_id")}
set_generation_fact(fid, legacy)
s, b, ok = issue(inst5["id"], 422, "生成事実")
h.check("R4-06-02d ISSUE rejects a generation fact downgraded to the legacy subset",
        ok, f"{s} {b}")

# =====================================================================
# R4-07-04: template participation consistency at registration.
# =====================================================================
_, ver_a, hash_a = template_chain("2025-01-01", title="P整合題")
snap_ok = {"title": "P整合題", "headers": ["項目", "金額・内容"],
           "rows": [["対象月", "2026-01-01"]]}
base_over = dict(template_version_id=ver_a, render_mode="TEMPLATE_TITLE",
                 template_content_hash=hash_a, template_title="P整合題",
                 rendered_scope={"title": "template_version",
                                 "headers": "fixed_renderer",
                                 "rows": "fixed_renderer"})
fid, sha, fact_ok = make_file_with_fact(
    "p-tpl-ok", b"%PDF-1.4 p-tpl-ok\n", v2_fact(snap_ok, **base_over))
s, b = svc.call("POST", h.G104 + REG, payload_for(fact_ok))
h.check("R4-07-04a consistent template binding registers (guard)",
        s == 201, f"{s} {b}")

fid, sha, fact_t = make_file_with_fact(
    "p-tpl-title", b"%PDF-1.4 p-tpl-title\n",
    v2_fact(snap_ok, **dict(base_over, template_title="別の題")))
expect_reject("R4-07-04b template_title != snapshot title -> registration rejected",
              svc, REG, payload_for(fact_t))

snap_bad = {"title": "偽の題", "headers": ["項目", "金額・内容"],
            "rows": [["対象月", "2026-01-01"]]}
fid, sha, fact_t2 = make_file_with_fact(
    "p-tpl-snap", b"%PDF-1.4 p-tpl-snap\n",
    v2_fact(snap_bad, **dict(base_over, template_title="偽の題")))
expect_reject("R4-07-04c snapshot title != template body title -> registration rejected",
              svc, REG, payload_for(fact_t2))

fid, sha, fact_t3 = make_file_with_fact(
    "p-tpl-scope", b"%PDF-1.4 p-tpl-scope\n",
    v2_fact(snap_ok, **dict(base_over, rendered_scope={
        "title": "template_version", "headers": "fixed_renderer",
        "rows": "template_version"})))
expect_reject("R4-07-04d rendered_scope claiming template-rendered rows -> rejected",
              svc, REG, payload_for(fact_t3))

snap_fs = {"title": "P固定", "headers": [], "rows": []}
fid, sha, fact_t4 = make_file_with_fact(
    "p-fs-scope", b"%PDF-1.4 p-fs-scope\n",
    v2_fact(snap_fs, rendered_scope={"title": "template_version",
                                      "headers": "fixed_renderer",
                                      "rows": "fixed_renderer"}))
expect_reject("R4-07-04e FIXED_STYLE generation claiming template title scope -> rejected",
              svc, REG, payload_for(fact_t4))

# =====================================================================
# R4-07-05: SUPERSEDED version missing actual_to (abnormal state) must
# be rejected at registration, consistent with ISSUE Gate 1.
# =====================================================================
h.ensure_doc_type(manager, "SETTLEMENT_STATEMENT")
s, tmpl = manager.call("POST", f"{h.G104}/templates", {
    "document_type": "SETTLEMENT_STATEMENT",
    "template_name": f"P-SUP-{tag()}", "description": "stage2p"})
assert s == 201, (s, tmpl)
def _ver(title):
    s, v = manager.call("POST", f"{h.G104}/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": title, "items": [], "checklist": []},
        "legal_source_refs": {}, "planned_from": "2025-01-01"})
    assert s == 201, (s, v)
    s, b = executive.call("POST", f"{h.G104}/template-versions/{v['id']}/approve", {})
    assert s == 200, (s, b)
    return v["id"]
old_ver = _ver("P旧版題")
s, b = manager.call("POST", f"{h.G104}/template-versions/{old_ver}/activate",
                    {"activation_date": "2025-01-01"})
assert s == 200, (s, b)
new_ver = _ver("P新版題")
s, b = manager.call("POST", f"{h.G104}/template-versions/{new_ver}/activate",
                    {"activation_date": "2025-06-01"})
assert s == 200, (s, b)
state = h.sql(f"SELECT CONCAT(status, ':', IFNULL(actual_to, 'NULL')) "
              f"FROM document_template_versions WHERE id={old_ver}")
h.check("R4-07-05a setup: old version SUPERSEDED with actual_to (guard)",
        state.startswith("SUPERSEDED:") and "NULL" not in state, state)
_, old_row = manager.call("GET", f"{h.G104}/template-versions/{old_ver}")
h.sql(f"UPDATE document_template_versions SET actual_to=NULL WHERE id={old_ver}")
snap_sup = {"title": "P旧版題", "headers": ["項目", "金額・内容"],
            "rows": [["対象月", "2025-03-01"]]}
fact_sup = v2_fact(snap_sup, template_version_id=old_ver,
                   render_mode="TEMPLATE_TITLE",
                   template_content_hash=old_row["content_hash"],
                   template_title="P旧版題",
                   rendered_scope={"title": "template_version",
                                   "headers": "fixed_renderer",
                                   "rows": "fixed_renderer"},
                   fact_date="2025-03-01")
fid, sha, fact_sup = make_file_with_fact("p-sup", b"%PDF-1.4 p-sup\n", fact_sup)
expect_reject("R4-07-05b SUPERSEDED version missing actual_to -> registration rejected (Gate 1 consistent)",
              svc, REG, payload_for(fact_sup))

# =====================================================================
# R4-06-03: D-6 two-sided proof -- a non-empty baseline item that the
# real document does NOT render still blocks ISSUE. The baseline is
# extended, never emptied; the matching document above already issued.
# =====================================================================
fs_baseline([
    {"item_key": "fs.collected", "label": "収納", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.fee", "label": "管理費", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.payable", "label": "送金確定額", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.unrendered", "label": "存在しない法定項目", "item_kind": "DOCUMENT_ITEM"},
])
sid, c6, p6 = make_settlement()
gen6, fact6 = generate_settlement(sid, tpl_ver)
items6 = (fact6.get("content_snapshot") or {}).get("items") or {}
h.check("R4-06-03a generation does not fabricate coverage for an unrendered item",
        "fs.unrendered" not in items6, json.dumps(items6, ensure_ascii=False)[:300])
inst6 = register_and_confirm(gen6, fact6, c6, p6)
s, b, ok = issue(inst6["id"], 422, "DC-09/DC-13")
h.check("R4-06-03b non-empty baseline still blocks a document lacking real coverage",
        ok, f"{s} {b}")

h.finish()
