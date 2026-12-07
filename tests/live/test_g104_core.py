"""G1-04 live core document chain tests (Batch E suite 2):
DC-01, DC-05/S2-04, DC-07, DC-09/DC-13, DC-14, DC-15/S2-06, DC-16, DC-36, DC-37, S2-07.
"""
import json
import os
import re
import sys
import threading
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()          # user 4, executive
exec2, _ = h.ex02_client() # second executive
manager = h.demo(2)        # user 2, manager (SM-03)

BASE_ITEMS = [
    {"item_key": "item1", "label": "管理受託者の商号等"},
    {"item_key": "item2", "label": "管理業務の内容"},
    {"item_key": "item3", "label": "管理報酬の額"},
]

FULL_SNAPSHOT = {
    "title": "管理受託契約重要事項説明書",
    "items": {
        "item1": {"value_state": "SET", "value": "株式会社テスト管理"},
        "item2": {"value_state": "SET", "value": "建物維持管理および家賃集金"},
        "item3": {"value_state": "SET", "value": "月額賃料の5%"},
    },
}


def make_template_chain(client, exec_client=exec1, *,
                        doc_type="EXPLANATION_INITIAL",
                        legal_class="STATUTORY_EXPLANATION",
                        items=None, planned_from="2026-01-01",
                        activation_date="2026-01-01",
                        test_self_approve=False):
    items = items if items is not None else BASE_ITEMS
    ver_num = h.next_baseline_version(legal_class)
    s, base = client.call("POST", f"{h.G104}/baselines", {
        "legal_class": legal_class,
        "law_source_ref": f"LAW-{uuid.uuid4().hex[:8]}"[:32],
        "items": items,
        "version": ver_num,
        "effective_from": planned_from,
    })
    assert s == 201, (s, base)
    sc, base_conf = exec_client.call("POST", f"{h.G104}/baselines/{base['id']}/confirm", {})
    assert sc == 200, (sc, base_conf)

    h.ensure_doc_type(client, doc_type)
    st, tmpl = client.call("POST", f"{h.G104}/templates", {
        "document_type": doc_type,
        "template_name": f"CORE-{doc_type}-{uuid.uuid4().hex[:6]}",
        "description": "Core test template",
    })
    assert st == 201, (st, tmpl)

    if test_self_approve:
        # Creator == approver must be rejected (422)
        ss, self_ver = exec_client.call("POST", f"{h.G104}/templates/{tmpl['id']}/versions", {
            "body_definition": {"title": "self-test", "items": items, "checklist": []},
            "legal_source_refs": {"baseline_id": base["id"]},
            "planned_from": planned_from,
        })
        assert ss == 201, (ss, self_ver)
        sa_self, b_self = exec_client.call(
            "POST", f"{h.G104}/template-versions/{self_ver['id']}/approve", {},
        )
        h.check("CORE-SELF-APPROVE template self-approve rejected (422)",
                sa_self == 422, f"{sa_self} {b_self}")

    sv, ver = client.call("POST", f"{h.G104}/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": doc_type, "items": items, "checklist": []},
        "legal_source_refs": {"baseline_id": base["id"]},
        "planned_from": planned_from,
    })
    assert sv == 201, (sv, ver)

    sa, ver_app = exec_client.call("POST", f"{h.G104}/template-versions/{ver['id']}/approve", {})
    assert sa == 200, (sa, ver_app)

    sact, ver_act = client.call("POST", f"{h.G104}/template-versions/{ver['id']}/activate", {
        "activation_date": activation_date,
    })
    assert sact == 200, (sact, ver_act)
    return base["id"], tmpl["id"], ver_act["id"]


# Setup baseline/template chain and verify self-approve rejection
base_id, tmpl_id, ver_id = make_template_chain(manager, exec1, test_self_approve=True)

# ---------------------------------------------------------------------------
# DC-01: full lifecycle -> expl-ready & expl-compliant branch A true
# ---------------------------------------------------------------------------
dc01_party = h.clone_party("DC01")
dc01_contract = h.clone_contract("DC01", owner_party_id=dc01_party)
dc01_rk = f"EXPL-DC01-{uuid.uuid4().hex[:8]}"
dc01_terms = {"owner_party_id": dc01_party, "fee": "5%"}
h.sql("INSERT INTO contract_terms_versions "
      "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from) "
      f"VALUES (1,{dc01_contract},1,'{h.sql_escape(json.dumps(dc01_terms))}','2026-01-01')")
dc01_terms_id = int(h.sql(f"SELECT id FROM contract_terms_versions WHERE contract_id={dc01_contract}"))
dc01_source_ref = dc01_rk

s, inst = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": dc01_rk,
    "applicability_mode": "FULL",
    "content_snapshot": dict(FULL_SNAPSHOT, explained_terms=dc01_terms),
    "subject_refs": {"amendment_ref": dc01_source_ref},
})
h.check("DC-01a create EXPLANATION_INITIAL DRAFT",
        s == 201 and inst["status"] == "DRAFT", f"{s} {inst}")
inst_id = inst["id"]

# Self second-confirm must fail
s_self, b_self = manager.call("POST", f"{h.G104}/instances/{inst_id}/second-confirm", {})
h.check("DC-01b self second-confirm rejected (422)", s_self == 422, f"{s_self} {b_self}")

s, inst_sc = exec1.call("POST", f"{h.G104}/instances/{inst_id}/second-confirm", {})
h.check("DC-01c executive second-confirm succeeds",
        s == 200 and bool(inst_sc.get("approval_hash")), f"{s} {inst_sc}")

s, inst_iss = manager.call("POST", f"{h.G104}/instances/{inst_id}/issue", {})
h.check("DC-01d issue succeeds with DOC-YYYY-NNNNNN, file_id, package_hash",
        s == 200
        and inst_iss["status"] == "ISSUED"
        and bool(re.fullmatch(r"DOC-\d{4}-\d{6}", inst_iss.get("doc_number") or ""))
        and isinstance(inst_iss.get("file_id"), int)
        and len(inst_iss.get("package_hash") or "") == 64,
        f"{s} {inst_iss}")

s, deliv = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst_id,
    "method": "HAND",
    "destination_snapshot": {"party_id": dc01_party, "address": "現地手交"},
    "execution_idempotency_key": f"dc01-hand-{uuid.uuid4().hex[:8]}",
})
# RW-3 fixture alignment: the (test) executor performs the hand delivery
# at execute time and the completion event is issued with its receipt;
# callers no longer append completion facts.
h.check("DC-01e HAND delivery with DELIVERED_BASIS executed",
        s == 201 and deliv["completed"] is True, f"{s} {deliv}")

s, dstat = manager.call("GET", f"{h.G104}/instances/{inst_id}/delivery-status")
h.check("DC-01f delivery-status reports delivered=true",
        s == 200 and dstat["delivered"] is True, f"{s} {dstat}")

s, expl = manager.call("POST", f"{h.G104}/explanations", {
    "instance_id": inst_id,
    "delivery_id": deliv["id"],
    "party_id": dc01_party,
    "method": "IN_PERSON",
    "started_at": deliv["events"][0]["occurred_at"],
    "ended_at": deliv["events"][0]["occurred_at"],
    "outcome": "COMPLETED",
    "understanding_confirmed": True,
})
h.check("DC-01g explanation COMPLETED (IN_PERSON)",
        s == 201 and expl["outcome"] == "COMPLETED" and expl["understanding_confirmed"] is True,
        f"{s} {expl}")

s, ce = manager.call("POST", f"{h.G104}/conclusion-events", {
    "contract_id": dc01_contract,
    "event_kind": "INITIAL",
    # RW-3 fixture alignment: delivery completion is stamped by the
    # executor at server time (2026-11-30 in the test stack), so the
    # conclusion fact must be after it for branch A timing.
    "fact_at": "2026-12-01T05:00:00Z",
    "source": "MANUAL",
    "source_ref": dc01_source_ref,
    "terms_version_id": dc01_terms_id,
})
h.check("DC-01h conclusion event INITIAL created after explanation",
        s == 201 and ce["event_kind"] == "INITIAL", f"{s} {ce}")

s, ready = manager.call("GET", f"{h.G104}/criteria/expl-ready?contract_id={dc01_contract}")
h.check("DC-01i criteria/expl-ready branch A true",
        s == 200 and ready.get("ready") is True and ready.get("branch") == "A",
        f"{s} {ready}")

s, comp = manager.call(
    "GET", f"{h.G104}/criteria/expl-compliant?contract_id={dc01_contract}&conclusion_event_id={ce['id']}",
)
h.check("DC-01j criteria/expl-compliant branch A true",
        s == 200 and comp.get("compliant") is True and comp.get("branch") == "A",
        f"{s} {comp}")

# ---------------------------------------------------------------------------
# DC-09 / DC-13: missing baseline item or UNKNOWN -> issue rejected & DRAFT
# ---------------------------------------------------------------------------
missing_snap = {
    "title": "欠落テスト",
    "items": {
        "item1": {"value_state": "SET", "value": "A"},
        "item2": {"value_state": "SET", "value": "B"},
    },
}
s, m_inst = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": f"DC09-{uuid.uuid4().hex[:8]}",
    "applicability_mode": "FULL",
    "content_snapshot": missing_snap,
})
assert s == 201, (s, m_inst)
exec1.call("POST", f"{h.G104}/instances/{m_inst['id']}/second-confirm", {})
s_miss, b_miss = manager.call("POST", f"{h.G104}/instances/{m_inst['id']}/issue", {})
_, m_after = manager.call("GET", f"{h.G104}/instances/{m_inst['id']}")
h.check("DC-09 missing baseline item rejected (4xx) & stays DRAFT",
        400 <= s_miss < 500 and m_after["status"] == "DRAFT",
        f"{s_miss} {b_miss} status={m_after.get('status')}")

unknown_snap = {
    "title": "UNKNOWNテスト",
    "items": {
        "item1": {"value_state": "SET", "value": "A"},
        "item2": {"value_state": "SET", "value": "B"},
        "item3": {"value_state": "UNKNOWN", "value": None},
    },
}
s, u_inst = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": f"DC13-{uuid.uuid4().hex[:8]}",
    "applicability_mode": "FULL",
    "content_snapshot": unknown_snap,
})
assert s == 201, (s, u_inst)
exec1.call("POST", f"{h.G104}/instances/{u_inst['id']}/second-confirm", {})
s_unk, b_unk = manager.call("POST", f"{h.G104}/instances/{u_inst['id']}/issue", {})
_, u_after = manager.call("GET", f"{h.G104}/instances/{u_inst['id']}")
h.check("DC-13 item UNKNOWN rejected (4xx) & stays DRAFT",
        400 <= s_unk < 500 and u_after["status"] == "DRAFT",
        f"{s_unk} {b_unk} status={u_after.get('status')}")

# ---------------------------------------------------------------------------
# DC-36 / DC-37 / S2-07: register-03 (03 bridge)
# ---------------------------------------------------------------------------
h.ensure_doc_type(manager, "SETTLEMENT_STATEMENT")
def financial_generation(tag, fact_type, template_version=None, snapshot=None):
    # E1 (R2-03/R2-04) fixture alignment: crafted generation facts must
    # carry the full v2 binding a real 03 generation writes (rendered
    # content snapshot + hash, source refs, statistics cutoff, fact
    # date, render mode / template participation), and registration
    # goes through the 03 service identity.
    file_id, sha = h.make_stored_file(tag)
    event_id = f"g103:{file_id}"
    snapshot = snapshot if snapshot is not None else {"title": "精算書", "amount": 100000}
    tpl_hash = None
    if template_version is not None:
        _s, _v = manager.call("GET", f"{h.G104}/template-versions/{template_version}")
        assert _s == 200, (_s, _v)
        tpl_hash = _v["content_hash"]
        # R4-07 fixture alignment (disclosed): a generation claiming a
        # template version renders its title FROM body_definition.title
        # (the real 03 renderer overwrites the title with it), so the
        # crafted snapshot title must be the body title for the
        # template_title / snapshot title / body title chain to hold.
        snapshot = dict(snapshot, title=_v["body_definition"]["title"])
    fact = dict(event_id=event_id, document_type="SETTLEMENT_STATEMENT",
                source_fact_type=fact_type, template_version_id=template_version,
                style_version_id="settlement-v1", file_id=file_id, file_sha256=sha,
                management_contract_id=dc01_contract, recipient_party_id=dc01_party,
                content_snapshot=snapshot,
                rendered_content_hash=h.sha256_of(snapshot) if hasattr(h, "sha256_of") else None,
                source_refs={"source_settlement_ids": [1], "entity_type": "SETTLEMENT",
                             "entity_id": 1},
                statistics_as_of="2026-01-31T00:00:00Z", fact_date="2026-01-01",
                render_mode="TEMPLATE_TITLE" if template_version is not None else "FIXED_STYLE",
                template_content_hash=tpl_hash,
                template_title=snapshot.get("title") if template_version is not None else None,
                rendered_scope={"title": "template_version" if template_version is not None else "caller",
                                "headers": "fixed_renderer", "rows": "fixed_renderer"})
    if fact["rendered_content_hash"] is None:
        import hashlib as _hl
        fact["rendered_content_hash"] = _hl.sha256(json.dumps(
            snapshot, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    h.sql("UPDATE stored_files SET g104_generation_fact="
          f"'{h.sql_escape(json.dumps(fact))}' WHERE id={file_id}")
    return event_id, file_id, sha


ev_draft, fin_file_id, fin_sha = financial_generation("dc36-draft", "案", snapshot={"title": "精算書(案)", "amount": 100000})
s, r_draft = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_draft,
    "document_type": "SETTLEMENT_STATEMENT",
    "source_fact_type": "案",
    "file_id": fin_file_id,
    "file_sha256": fin_sha,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "精算書(案)", "amount": 100000},
})
assert s == 201, (s, r_draft)
exec1.call("POST", f"{h.G104}/instances/{r_draft['id']}/second-confirm", {})
# The fixture below represents a generator that used a G1-04 template version.
fin_base, fin_tpl, fin_ver = make_template_chain(
    manager, exec1,
    doc_type="SETTLEMENT_STATEMENT",
    legal_class="FINANCIAL_STATEMENT",
    items=[],
)
ev_draft2, fin_file_id, fin_sha = financial_generation("dc36-draft2", "案", fin_ver, snapshot={"title": "精算書(案)", "amount": 100000})
s, r_draft2 = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_draft2,
    "document_type": "SETTLEMENT_STATEMENT",
    "template_version_id": fin_ver,
    "source_fact_type": "案",
    "file_id": fin_file_id,
    "file_sha256": fin_sha,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "SETTLEMENT_STATEMENT", "amount": 100000},
})
assert s == 201, (s, r_draft2)
exec1.call("POST", f"{h.G104}/instances/{r_draft2['id']}/second-confirm", {})
s_iss_d, b_iss_d = manager.call("POST", f"{h.G104}/instances/{r_draft2['id']}/issue", {})
h.check("DC-36a register-03 with source_fact_type=案 rejected at issue",
        s_iss_d == 422, f"{s_iss_d} {b_iss_d}")

ev_conf, fin_file_id, fin_sha = financial_generation("dc36-conf", "確定", fin_ver, snapshot={"title": "精算書(確定)", "amount": 100000})
s, r_conf = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_conf,
    "document_type": "SETTLEMENT_STATEMENT",
    "template_version_id": fin_ver,
    "source_fact_type": "確定",
    "file_id": fin_file_id,
    "file_sha256": fin_sha,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "SETTLEMENT_STATEMENT", "amount": 100000},
})
assert s == 201, (s, r_conf)
exec1.call("POST", f"{h.G104}/instances/{r_conf['id']}/second-confirm", {})
s_iss_c, b_iss_c = manager.call("POST", f"{h.G104}/instances/{r_conf['id']}/issue", {})
h.check("DC-36b register-03 with source_fact_type=確定 issues cleanly",
        s_iss_c == 200 and b_iss_c["status"] == "ISSUED", f"{s_iss_c} {b_iss_c}")

# DC-37: register-03 twice with same source_event_id -> same instance id, no duplicate
ev_idem, fin_file_id, _ = financial_generation("dc37-idem", "確定", fin_ver, snapshot={"title": "冪等テスト"})
s1, i1 = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_idem,
    "document_type": "SETTLEMENT_STATEMENT",
    "template_version_id": fin_ver,
    "source_fact_type": "確定",
    "file_id": fin_file_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "SETTLEMENT_STATEMENT"},
})
s2, i2 = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_idem,
    "document_type": "SETTLEMENT_STATEMENT",
    "template_version_id": fin_ver,
    "source_fact_type": "確定",
    "file_id": fin_file_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "SETTLEMENT_STATEMENT"},
})
dup_cnt = int(h.sql(
    f"SELECT COUNT(*) FROM document_instances WHERE tenant_id=1 AND source_event_id='{h.sql_escape(ev_idem)}'"
))
h.check("DC-37 register-03 twice with same source_event_id -> same id, count=1",
        s1 == 201 and s2 == 201 and i1["id"] == i2["id"] and dup_cnt == 1,
        f"id1={i1.get('id')} id2={i2.get('id')} cnt={dup_cnt}")

# S2-07: two register-03 with different source_event_id -> two coexisting instances
ev_a, file_a, _ = financial_generation("s207-a", "確定", fin_ver, snapshot={"title": "A"})
ev_b, file_b, _ = financial_generation("s207-b", "確定", fin_ver, snapshot={"title": "B"})
sa, ia = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_a,
    "document_type": "SETTLEMENT_STATEMENT",
    "template_version_id": fin_ver,
    "source_fact_type": "確定",
    "file_id": file_a,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "SETTLEMENT_STATEMENT"},
})
sb, ib = h.service03_client().call("POST", f"{h.G104}/instances/register-03", {
    "source_event_id": ev_b,
    "document_type": "SETTLEMENT_STATEMENT",
    "template_version_id": fin_ver,
    "source_fact_type": "確定",
    "file_id": file_b,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "content_snapshot": {"title": "SETTLEMENT_STATEMENT"},
})
coexist_cnt = int(h.sql(
    f"SELECT COUNT(*) FROM document_instances WHERE tenant_id=1 AND source_event_id IN ('{h.sql_escape(ev_a)}','{h.sql_escape(ev_b)}')"
))
h.check("S2-07 two register-03 with different source_event_id coexist",
        sa == 201 and sb == 201 and ia["id"] != ib["id"] and coexist_cnt == 2,
        f"ia={ia.get('id')} ib={ib.get('id')} cnt={coexist_cnt}")

# ---------------------------------------------------------------------------
# DC-15 / S2-06: approval invalidation on content mutation after second-confirm
# ---------------------------------------------------------------------------
s, inst15 = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": f"DC15-{uuid.uuid4().hex[:8]}",
    "applicability_mode": "FULL",
    "content_snapshot": FULL_SNAPSHOT,
})
assert s == 201, (s, inst15)
s, _ = exec1.call("POST", f"{h.G104}/instances/{inst15['id']}/second-confirm", {})
assert s == 200
# Fault injection via SQL: mutate content_snapshot after second-confirm without updating approval_hash
h.sql(
    "UPDATE document_instances SET content_snapshot = "
    "JSON_SET(content_snapshot, '$.title', '改ざん後タイトル') "
    f"WHERE id={inst15['id']}"
)
s_15, b_15 = manager.call("POST", f"{h.G104}/instances/{inst15['id']}/issue", {})
h.check("DC-15/S2-06 issue rejected after content_snapshot mutation post-second-confirm",
        s_15 == 422, f"{s_15} {b_15}")

# ---------------------------------------------------------------------------
# DC-05 / S2-04: version switch ACTIVE -> SUPERSEDED, old instance still readable
# ---------------------------------------------------------------------------
_, tpl05, v1_id = make_template_chain(manager, exec1, planned_from="2026-01-01", activation_date="2026-01-01")
_, v1_before = manager.call("GET", f"{h.G104}/template-versions/{v1_id}")
h.check("DC-05a v1 ACTIVE with actual_to=None",
        v1_before["status"] == "ACTIVE" and v1_before["actual_to"] is None,
        str(v1_before))

s, inst05 = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": v1_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": f"DC05-{uuid.uuid4().hex[:8]}",
    "applicability_mode": "FULL",
    "content_snapshot": FULL_SNAPSHOT,
})
assert s == 201, (s, inst05)
exec1.call("POST", f"{h.G104}/instances/{inst05['id']}/second-confirm", {})
s, inst05_iss = manager.call("POST", f"{h.G104}/instances/{inst05['id']}/issue", {})
assert s == 200, (s, inst05_iss)
orig_file_id = inst05_iss["file_id"]

s, v2 = manager.call("POST", f"{h.G104}/templates/{tpl05}/versions", {
    "body_definition": {"title": "v2", "items": BASE_ITEMS, "checklist": []},
    "legal_source_refs": {"baseline_id": base_id},
    "planned_from": "2026-12-01",
})
assert s == 201, (s, v2)
s, _ = exec1.call("POST", f"{h.G104}/template-versions/{v2['id']}/approve", {})
assert s == 200
s, v2_act = manager.call("POST", f"{h.G104}/template-versions/{v2['id']}/activate", {
    "activation_date": "2026-11-30",
})
assert s == 200, (s, v2_act)

_, v1_after = manager.call("GET", f"{h.G104}/template-versions/{v1_id}")
_, inst05_read = manager.call("GET", f"{h.G104}/instances/{inst05['id']}")
h.check("DC-05b/S2-04 v1 SUPERSEDED with actual_to set, v2 ACTIVE, old instance readable with original file",
        v1_after["status"] == "SUPERSEDED"
        and v1_after["actual_to"] == "2026-11-30"
        and v1_after["superseded_by_version_id"] == v2["id"]
        and v2_act["status"] == "ACTIVE"
        and inst05_read["status"] == "ISSUED"
        and inst05_read["file_id"] == orig_file_id,
        f"v1={v1_after} v2={v2_act} inst={inst05_read}")

# ---------------------------------------------------------------------------
# DC-07: correction rev2 supersedes rev1 -> rev1 CORRECTED, new delivery rejected
# ---------------------------------------------------------------------------
dc07_rk = f"DC07-{uuid.uuid4().hex[:8]}"
s, r1 = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": dc07_rk,
    "applicability_mode": "FULL",
    "content_snapshot": FULL_SNAPSHOT,
})
assert s == 201, (s, r1)
exec1.call("POST", f"{h.G104}/instances/{r1['id']}/second-confirm", {})
s, r1_iss = manager.call("POST", f"{h.G104}/instances/{r1['id']}/issue", {})
assert s == 200, (s, r1_iss)

s, r2 = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": dc07_rk,
    "supersedes_instance_id": r1["id"],
    "applicability_mode": "FULL",
    "content_snapshot": dict(FULL_SNAPSHOT, title="訂正版"),
})
assert s == 201 and r2["revision_no"] == 2, (s, r2)
exec1.call("POST", f"{h.G104}/instances/{r2['id']}/second-confirm", {})
s, r2_iss = manager.call("POST", f"{h.G104}/instances/{r2['id']}/issue", {})
assert s == 200, (s, r2_iss)

_, r1_after = manager.call("GET", f"{h.G104}/instances/{r1['id']}")
# API Gate in execute_delivery checks inst["status"] == "ISSUED" -> rejects CORRECTED rev1
s_deliv_old, b_deliv_old = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": r1["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": dc01_party},
    "execution_idempotency_key": f"dc07-old-{uuid.uuid4().hex[:8]}",
})
h.check("DC-07 rev1 becomes CORRECTED and new formal delivery for rev1 is rejected",
        r1_after["status"] == "CORRECTED"
        and r2_iss["status"] == "ISSUED"
        and s_deliv_old == 422,
        f"r1={r1_after.get('status')} r2={r2_iss.get('status')} deliv={s_deliv_old} {b_deliv_old}")

# ---------------------------------------------------------------------------
# DC-16 concurrency: two threads simultaneously create+issue corrections of same parent
# ---------------------------------------------------------------------------
dc16_rk = f"DC16-{uuid.uuid4().hex[:8]}"
s, p16 = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver_id,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": dc16_rk,
    "applicability_mode": "FULL",
    "content_snapshot": FULL_SNAPSHOT,
})
assert s == 201, (s, p16)
exec1.call("POST", f"{h.G104}/instances/{p16['id']}/second-confirm", {})
s, p16_iss = manager.call("POST", f"{h.G104}/instances/{p16['id']}/issue", {})
assert s == 200, (s, p16_iss)

barrier = threading.Barrier(2)
results_16 = []

def worker_16(rev_no):
    m = h.demo(2)
    ex = h.guest() if rev_no == 2 else exec2
    barrier.wait()
    sc, inst_c = m.call("POST", f"{h.G104}/instances", {
        "document_type": "EXPLANATION_INITIAL",
        "template_version_id": ver_id,
        "management_contract_id": dc01_contract,
        "recipient_party_id": dc01_party,
        "business_root_key": dc16_rk,
        "revision_no": rev_no,
        "supersedes_instance_id": p16["id"],
        "applicability_mode": "FULL",
        "content_snapshot": dict(FULL_SNAPSHOT, title=f"競合訂正-{rev_no}"),
    })
    if sc != 201:
        results_16.append(("create", sc, inst_c))
        return
    ssc, _ = ex.call("POST", f"{h.G104}/instances/{inst_c['id']}/second-confirm", {})
    if ssc != 200:
        results_16.append(("confirm", ssc, inst_c))
        return
    si, bi = m.call("POST", f"{h.G104}/instances/{inst_c['id']}/issue", {})
    results_16.append(("issue", si, bi))

t1 = threading.Thread(target=worker_16, args=(2,))
t2 = threading.Thread(target=worker_16, args=(3,))
t1.start()
t2.start()
t1.join()
t2.join()

issued_heads = int(h.sql(
    f"SELECT COUNT(*) FROM document_instances WHERE tenant_id=1 AND business_root_key='{h.sql_escape(dc16_rk)}' AND status='ISSUED'"
))
statuses_16 = sorted(r[1] for r in results_16)
h.check("DC-16 concurrent correction create+issue yields exactly 1 ISSUED chain head",
        issued_heads == 1 and 200 in statuses_16 and any(st in (409, 422) for st in statuses_16),
        f"issued_heads={issued_heads} results={[(r[0], r[1]) for r in results_16]}")

# ---------------------------------------------------------------------------
# DC-14: template version whose baseline is superseded -> issue rejected
# Run last so v2 stays ACTIVE for subsequent suites.
# ---------------------------------------------------------------------------
b14_v1, tpl14, ver14 = make_template_chain(manager, exec1, planned_from="2026-01-01", activation_date="2026-01-01")
# Create v2 baseline (same items) and supersede v1
v2_num = h.next_baseline_version("STATUTORY_EXPLANATION")
s, b14_v2 = manager.call("POST", f"{h.G104}/baselines", {
    "legal_class": "STATUTORY_EXPLANATION",
    "law_source_ref": f"LAW-V2-{uuid.uuid4().hex[:6]}"[:32],
    "items": BASE_ITEMS,
    "version": v2_num,
    "effective_from": "2026-06-01",
})
assert s == 201, (s, b14_v2)
s, _ = exec1.call("POST", f"{h.G104}/baselines/{b14_v2['id']}/confirm", {})
assert s == 200
s, _ = manager.call("POST", f"{h.G104}/baselines/{b14_v1}/supersede", {})
assert s == 200

s, inst14 = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": ver14,
    "management_contract_id": dc01_contract,
    "recipient_party_id": dc01_party,
    "business_root_key": f"DC14-{uuid.uuid4().hex[:8]}",
    "applicability_mode": "FULL",
    "content_snapshot": FULL_SNAPSHOT,
})
assert s == 201, (s, inst14)
exec1.call("POST", f"{h.G104}/instances/{inst14['id']}/second-confirm", {})
s_14, b_14 = manager.call("POST", f"{h.G104}/instances/{inst14['id']}/issue", {})
h.check("DC-14 issue with version referencing SUPERSEDED baseline rejected (422)",
        s_14 == 422, f"{s_14} {b_14}")

h.finish()
