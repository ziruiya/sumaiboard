"""RW-6 Stage 2 R5 sub-batch D: R5-06 (STAGE0-M07).

GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208, R5-06:

A (P1): the generation fact date (and every other provenance-identity
field of the v2 generation binding) must be written into the confirmed
immutable binding at registration -- not merely checked for legality
(interval membership) at ISSUE. Registration persists the generation
`fact_date` into subject_refs (which the second-confirmation approval
hash covers), and ISSUE Gate 6 verifies IDENTITY of the generation
fact_date against that bound value. Changing the stored generation
fact_date from 2026-01-01 to 2026-01-15 (both inside the template
interval) after registration/confirmation must fail Gate 6.

Field audit of the v2 generation binding (domain_g103 generation dict
vs registration / Gate 6): content_snapshot, rendered_content_hash,
source_refs, statistics_as_of, style_version_id, template_title,
rendered_scope, template_content_hash, file_sha256 and the legacy
identity fields were already identity-bound before R5-06; `fact_date`
was the sole provenance-identity field checked only for legality.

B (P2): the generation-end item derivation (store_report_pdf) must
tighten row -> item matching:
  - a value counts as SET only when it is not None and, for strings,
    strip() is non-empty (empty / whitespace-only values never SET);
  - label -> value pairs come only from structurally explicit pair
    rows (exactly two columns, the fixed renderer's label/value form);
    a multi-column detail row is never read as label -> value from its
    first two cells. Wide totals rows keep their existing explicit
    structure (row length == header length, totals label in the first
    cell, columns keyed by the header labels).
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


def set_generation_fact(file_id, fact):
    h.sql("UPDATE stored_files SET g104_generation_fact="
          f"'{h.sql_escape(json.dumps(fact))}' WHERE id={file_id}")


def get_generation_fact(file_id):
    return json.loads(h.sql(
        f"SELECT g104_generation_fact FROM stored_files WHERE id={file_id}"))


def make_file_with_fact(tag_, content, fact):
    file_id, sha = h.make_stored_file(tag_, content=content)
    fact = dict(fact, event_id=f"g103:{file_id}", file_id=file_id, file_sha256=sha)
    set_generation_fact(file_id, fact)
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


def template_chain(activation_date, title="V精算書"):
    h.ensure_doc_type(manager, "SETTLEMENT_STATEMENT")
    s, tmpl = manager.call("POST", f"{h.G104}/templates", {
        "document_type": "SETTLEMENT_STATEMENT",
        "template_name": f"V-{tag()}", "description": "stage2v"})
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


def fs_baseline(items):
    ver_num = h.next_baseline_version("FINANCIAL_STATEMENT")
    s, base = manager.call("POST", f"{h.G104}/baselines", {
        "legal_class": "FINANCIAL_STATEMENT",
        "law_source_ref": f"V-BRIDGE-v{ver_num}"[:32],
        "items": items, "version": ver_num, "effective_from": "2025-01-01"})
    assert s == 201, (s, base)
    sc, cb = executive.call("POST", f"{h.G104}/baselines/{base['id']}/confirm", {})
    assert sc == 200, (sc, cb)
    return base["id"]


def make_settlement(ctr, month="2026-01-01", cutoff="2026-01-31"):
    code = f"V-{tag()}"
    snap = json.dumps({"components": {"collected": 120000}, "cutoff": cutoff})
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
    return sid


def generate_settlement(settlement_id):
    s, gen = executive.call(
        "POST", "/api/rental/g103/reports/settlement-statement/generate",
        {"settlement_id": settlement_id})
    assert s == 201, (s, gen)
    return gen, get_generation_fact(gen["file_id"])


def issue(inst_id):
    return manager.call("POST", f"{h.G104}/instances/{inst_id}/issue",
                        {"fact_date": "2026-02-01"})


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive
svc = h.service03_client()
party = h.clone_party("V")
contract = h.clone_contract("V", owner_party_id=party)

# =====================================================================
# R5-06-B1: empty / whitespace-only rendered values never count as SET.
# The settlement renderer renders the row ["取数カットオフ", <cutoff>]
# from the calculation snapshot; a whitespace / empty cutoff is a
# rendered row whose value carries no fact. The numeric 収納 row is
# the positive guard.
# =====================================================================
fs_baseline([
    {"item_key": "fs.collected", "label": "収納", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.cutoff", "label": "取数カットオフ", "item_kind": "DOCUMENT_ITEM"},
])
pty_b = h.clone_party("VB")
ctr_b = h.clone_contract("VB", owner_party_id=pty_b)
sid_ws = make_settlement(ctr_b, cutoff="   ")
gen_ws, fact_ws = generate_settlement(sid_ws)
items_ws = (fact_ws.get("content_snapshot") or {}).get("items") or {}
h.check("R5-06-B1a whitespace-only rendered value does NOT count as SET",
        "fs.cutoff" not in items_ws,
        json.dumps(items_ws, ensure_ascii=False)[:300])
h.check("R5-06-B1b real numeric rendered value still counts as SET (guard)",
        items_ws.get("fs.collected", {}).get("value_state") == "SET"
        and items_ws.get("fs.collected", {}).get("value") == 120000,
        json.dumps(items_ws, ensure_ascii=False)[:300])
sid_empty = make_settlement(ctr_b, month="2026-02-01", cutoff="")
gen_e, fact_e = generate_settlement(sid_empty)
items_e = (fact_e.get("content_snapshot") or {}).get("items") or {}
h.check("R5-06-B1c empty-string rendered value does NOT count as SET",
        "fs.cutoff" not in items_e,
        json.dumps(items_e, ensure_ascii=False)[:300])

# =====================================================================
# R5-06-B2: a multi-column detail row is not a label -> value pair.
# The annual summary renders one wide row per month whose first cell
# is the month ("2026-01-01") and whose second cell is that month's
# collected amount; a baseline item labelled with the month string
# must NOT be recognised from that detail row. The wide totals row
# (年合計, keyed by the header labels) is the explicit structure and
# still covers 収納 (guard).
# =====================================================================
fs_baseline([
    {"item_key": "fs.collected", "label": "収納", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.monthrow", "label": "2026-01-01", "item_kind": "DOCUMENT_ITEM"},
])
s, agen = executive.call(
    "POST", "/api/rental/g103/reports/annual-summary/generate",
    {"management_contract_id": ctr_b, "year": 2026})
assert s == 201, (s, agen)
afact = get_generation_fact(agen["file_id"])
aitems = (afact.get("content_snapshot") or {}).get("items") or {}
h.check("R5-06-B2a multi-column monthly detail row is NOT misread as a label->value item",
        "fs.monthrow" not in aitems,
        json.dumps(aitems, ensure_ascii=False)[:300])
h.check("R5-06-B2b wide totals row still covers its header-labelled item (guard)",
        aitems.get("fs.collected", {}).get("value_state") == "SET",
        json.dumps(aitems, ensure_ascii=False)[:300])

# =====================================================================
# R5-06-A: generation fact_date identity is bound at registration and
# verified at ISSUE Gate 6. Baseline returns to the three rendered
# financial items so the crafted snapshot passes Gate 2 and the cases
# isolate Gate 6 (same fixture pattern as stage2p R4-06-02).
# =====================================================================
_, tpl_ver, tpl_hash = template_chain("2025-01-01", title="V精算書")
fs_baseline([
    {"item_key": "fs.collected", "label": "収納", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.fee", "label": "管理費", "item_kind": "DOCUMENT_ITEM"},
    {"item_key": "fs.payable", "label": "送金確定額", "item_kind": "DOCUMENT_ITEM"},
])


def gate6_instance():
    snap = {"title": "V精算書", "headers": ["項目", "金額・内容"],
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
                   template_content_hash=tpl_hash, template_title="V精算書",
                   rendered_scope={"title": "template_version",
                                   "headers": "fixed_renderer",
                                   "rows": "fixed_renderer"})
    fid, sha, fact = make_file_with_fact("v-g6", b"%PDF-1.4 v-g6\n", fact)
    s, inst = svc.call("POST", h.G104 + REG, payload_for(fact))
    assert s == 201, (s, inst)
    s2, sc = executive.call("POST", f"{h.G104}/instances/{inst['id']}/second-confirm", {})
    assert s2 == 200, (s2, sc)
    return fid, inst


fid, inst_ok = gate6_instance()
s, view = manager.call("GET", f"{h.G104}/instances/{inst_ok['id']}")
bound_refs = view.get("subject_refs") if isinstance(view, dict) else None
h.check("R5-06-A1 registration binds the generation fact_date into subject_refs",
        isinstance(bound_refs, dict) and bound_refs.get("fact_date") == "2026-01-01",
        repr(bound_refs)[:300])
s, b = issue(inst_ok["id"])
h.check("R5-06-A2 untampered generation still ISSUES (guard)",
        s == 200, f"{s} {b}")

fid, inst_t = gate6_instance()
tampered = dict(get_generation_fact(fid), fact_date="2026-01-15")
set_generation_fact(fid, tampered)
s, b = issue(inst_t["id"])
h.check("R5-06-A3 generation fact_date changed inside the template interval (2026-01-01 -> 2026-01-15) is rejected at Gate 6",
        400 <= s < 500 and "生成事実" in str(b.get("detail")),
        f"{s} {b}")

h.finish()
