"""RW-6 Stage 2 A1 identity and template counterexamples."""
import hashlib
import json
import uuid

import g104harness as h


def tag():
    return uuid.uuid4().hex[:10]


def post(client, path, payload):
    return client.call("POST", h.G104 + path, payload)


def expect(client, path, payload, status, reason=None):
    actual, body = post(client, path, payload)
    h.check(f"{path} returns {status} {reason or ''}",
            actual == status and (reason is None or reason in str(body.get("detail"))),
            repr((actual, body)))
    return body


def setup(client, path, payload, status=201):
    actual, body = post(client, path, payload)
    assert actual == status, (path, actual, body)
    return body


def draft(doc_type, contract, party, version=None, **extra):
    return dict(document_type=doc_type, management_contract_id=contract,
                recipient_party_id=party, template_version_id=version,
                business_root_key=f"A1-{tag()}", applicability_mode="FULL",
                content_snapshot=h.build_snapshot_for_baseline(
                    manager, h.LEGAL_CLASS_BY_DOC_TYPE[doc_type]), **extra)


def template(doc_type, existing=None, refs=None):
    if existing is None:
        h.ensure_doc_type(manager, doc_type)
        existing = setup(manager, "/templates", {
            "document_type": doc_type, "template_name": f"A1-{tag()}",
        })["id"]
    version = setup(manager, f"/templates/{existing}/versions", {
        "body_definition": {"title": "A1"}, "legal_source_refs": refs or {},
        "planned_from": "2025-01-01", "planned_to": "2025-12-31",
    })
    return existing, version["id"]


def approve(version):
    return setup(executive, f"/template-versions/{version}/approve", {}, 200)


def activate(version, date):
    return setup(manager, f"/template-versions/{version}/activate",
                 {"activation_date": date}, 200)


def issue(payload, fact_date, status=200, reason=None):
    iid = setup(manager, "/instances", payload)["id"]
    setup(executive, f"/instances/{iid}/second-confirm", {}, 200)
    return expect(manager, f"/instances/{iid}/issue", {"fact_date": fact_date},
                  status, reason)


def consent_replacement():
    party = h.clone_party("A1-C")
    payload = dict(scope_type="ALL_STATUTORY", method_types=["EMAIL"],
                   record_format="PDF", acquisition_channel="PAPER",
                   presentation_snapshot={"version": "1", "channel": "PAPER",
                                          "presented_at": "2025-01-01T00:00:00Z"},
                   confirmer_evidence="written consent",
                   consent_obtained_at="2025-01-02T00:00:00Z")
    old = setup(manager, "/consents", dict(payload, party_id=party,
                                          method_types=["EMAIL", "PORTAL"]))
    setup(executive, f"/consents/{old['id']}/activate", {}, 200)
    path = f"/consents/{old['id']}/supersede"
    expect(finance, path, payload, 403, "権限")
    expect(manager, path, payload, 422, "元の承諾より後")
    payload["consent_obtained_at"] = "2025-01-03T00:00:00Z"
    new = setup(manager, path, payload)
    h.check("replacement waits for activation", new["status"] == "PENDING_EVIDENCE")
    h.check("old grants remain active while replacement waits", int(h.sql(
        f"SELECT COUNT(*) FROM consent_grants WHERE consent_id={old['id']} "
        "AND grant_status='ACTIVE'")) > 0)
    stale = setup(manager, path, dict(payload, consent_obtained_at="2025-01-04T00:00:00Z"))
    path = f"/consents/{new['id']}/activate"
    expect(manager, path, {}, 403, "権限")
    h.check("both unauthorized consent attempts audited", h.sql(
        "SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
        f"AND ((action='g104.consents.supersede_rejected' AND object_id={old['id']}) "
        f"OR (action='g104.consents.activate_rejected' AND object_id={new['id']}))") == "2")
    if new["status"] == "PENDING_EVIDENCE":
        active = setup(executive, path, {}, 200)
        h.check("executive activates replacement grants", bool(active["grants"]))
        h.check("activation ends and links overlapping old grants", int(h.sql(
            f"SELECT COUNT(*) FROM consent_grants WHERE consent_id={old['id']} "
            "AND grant_status='ENDED' AND end_reason='SUPERSEDED' "
            "AND superseded_by_grant_id IS NOT NULL")) == len(active["grants"]))
        expect(executive, path, {}, 409, "PENDING_EVIDENCE")
        expect(executive, f"/consents/{stale['id']}/activate", {}, 409, "差し替え済")
        h.check("non-overlapping old grants remain active", int(h.sql(
            f"SELECT COUNT(*) FROM consent_grants WHERE consent_id={old['id']} "
            "AND grant_status='ACTIVE' AND method_type='PORTAL'")) == len(active["grants"]))


def applicability_and_exemptions():
    owner, principal = h.clone_party("A1-O"), h.clone_party("A1-P")
    contract = h.clone_contract("A1-Multi", owner_party_id=owner,
                                extra_overrides={"principal_party_id": str(principal)})
    ce = setup(manager, "/conclusion-events", {
        "contract_id": contract, "event_kind": "CHANGE", "source": "MANUAL",
        "source_ref": "A1-AMEND", "fact_at": "2025-06-01T00:00:00Z",
    })
    compliant = (h.G104 + f"/criteria/expl-compliant?contract_id={contract}"
                 f"&conclusion_event_id={ce['id']}")
    ready = h.G104 + f"/criteria/expl-ready?contract_id={contract}&at=2025-06-01T00:00:00Z"
    def branch(path, expected):
        status, result = manager.call("GET", path)
        key = "ready" if "/expl-ready" in path else "compliant"
        h.check(f"{path} branch {expected}", status == 200 and result.get("branch") == expected
                and result.get(key) is (expected is not None), repr((status, result)))
    generic = dict(contract_id=contract, duty_kind="EXPLANATION_CHANGE", conclusion="NONE",
                   basis=json.dumps({"confirmed_by_executive": True, "confirmed_by": 4,
                                     "amendment_ref": "A1-AMEND"}))
    expect(manager, "/applicability", dict(generic, duty_kind="INVALID"), 422, "duty_kind")
    expect(manager, "/applicability", dict(generic, conclusion="INVALID"), 422, "conclusion")
    expect(manager, "/applicability", generic, 422, "確認")
    branch(compliant, None)
    for party, expected in ((principal, None), (owner, "B")):
        row = setup(manager, "/exemptions", {
            "party_id": party, "legal_basis": "RULE30-1", "qualification_evidence": "A1",
        })
        setup(executive, f"/exemptions/{row['id']}/confirm",
              {"valid_from": "2025-01-01T00:00:00Z"}, 200)
        branch(ready, expected)
        branch(compliant, expected)
    single = h.clone_contract("A1-Single", owner_party_id=owner)
    single_ready = h.G104 + f"/criteria/expl-ready?contract_id={single}&at=2025-06-01T00:00:00Z"
    branch(single_ready, "B")
    owner_only = h.clone_contract("A1-Owner", owner_party_id=owner, extra_overrides={
        "principal_party_id": str(h.clone_party("A1-NoEx")),
    })
    branch(h.G104 + f"/criteria/expl-ready?contract_id={owner_only}&at=2025-06-01T00:00:00Z", None)

    clean = h.clone_contract("A1-Change", owner_party_id=h.clone_party("A1-CH"))
    for amendment in ("OTHER", "A1-AMEND"):
        det = setup(manager, "/change-determinations", {
            "amendment_ref": amendment, "contract_id": clean, "mode": "NONE",
            "changed_items": [], "basis": "No change requiring explanation",
        })
        expect(manager, f"/change-determinations/{det['id']}/confirm", {}, 403, "権限")
        setup(executive, f"/change-determinations/{det['id']}/confirm", {}, 200)
        if amendment == "OTHER":
            clean_event = setup(manager, "/conclusion-events", {
                "contract_id": clean, "event_kind": "CHANGE", "source": "MANUAL",
                "source_ref": "A1-AMEND", "fact_at": "2025-06-01T00:00:00Z",
            })
            clean_check = (h.G104 + f"/criteria/expl-compliant?contract_id={clean}"
                           f"&conclusion_event_id={clean_event['id']}")
        branch(clean_check, "C" if amendment == "A1-AMEND" else None)


def templates_baselines_and_corrections():
    party = h.clone_party("A1-Docs")
    contract = h.clone_contract("A1-Docs", owner_party_id=party)
    other = h.clone_contract("A1-Diff", owner_party_id=party)
    op = "OPERATIONAL"
    legacy_refs = {"source": "legacy"}
    tid, old = template(op, refs=legacy_refs)
    _, unpublished = template(op, tid)
    approve(old)
    activate(old, "2026-01-10")
    approve(unpublished)
    type_id = h.ensure_doc_type(manager, op)["id"]
    inactive_default, _ = template(op)
    setup(manager, f"/document-types/{type_id}/default-template", {"template_id": inactive_default}, 200)
    expect(manager, "/instances", draft(op, contract, party), 422, "ACTIVE")
    setup(manager, f"/document-types/{type_id}/default-template", {"template_id": tid}, 200)
    _, generated = post(manager, "/instances", draft(op, contract, party))
    h.check("unspecified template uses active default", generated.get("template_version_id") == old)
    issue(draft(op, contract, party, unpublished), "2025-06-01", 422, "実適用期間")
    issue(draft(op, contract, party, old), "2026-01-09", 422, "カバーしていません")
    activate(unpublished, "2026-02-01")
    issue(draft(op, contract, party, old), "2026-01-10")
    issue(draft(op, contract, party, old), "2026-02-01")
    issue(draft(op, contract, party, old), "2026-02-02", 422, "カバーしていません")

    _, revised = template(op, tid, {"source": "original"})
    revised_row = setup(manager, f"/template-versions/{revised}/revise",
                        {"legal_source_refs": {"source": "updated"}}, 200)
    h.check("revised legal references receive an approval hash",
            approve(revised)["content_hash"] == revised_row["content_hash"])
    _, tampered = template(op, tid, {"source": "original"})
    h.sql(f"""UPDATE document_template_versions
              SET legal_source_refs=JSON_OBJECT('source', 'tampered') WHERE id={tampered}""")
    expect(executive, f"/template-versions/{tampered}/approve", {}, 409, "ハッシュ")
    _, tampered_after = template(op, tid, {"source": "original"})
    approve(tampered_after)
    h.sql(f"""UPDATE document_template_versions
              SET legal_source_refs=JSON_OBJECT('source', 'tampered') WHERE id={tampered_after}""")
    expect(manager, f"/template-versions/{tampered_after}/activate", {}, 409, "ハッシュ")
    # The pre-M03 API used json.dumps with default separators for body and checklist.
    legacy_payload = json.dumps({"title": "A1"}, ensure_ascii=False, sort_keys=True) + "[]"
    legacy_hash = hashlib.sha256(legacy_payload.encode("utf-8")).hexdigest()
    bound_payload = legacy_payload + json.dumps(legacy_refs, ensure_ascii=False, sort_keys=True)
    bound_hash = hashlib.sha256(bound_payload.encode("utf-8")).hexdigest()
    saved_hash = h.sql(f"SELECT content_hash FROM document_template_versions WHERE id={old}")
    h.sql(f"UPDATE document_template_versions SET content_hash='{legacy_hash}' WHERE id={old}")
    try:
        issue(draft(op, contract, party, old), "2026-01-10", 422, "ハッシュ")
        expect(executive, f"/template-versions/{old}/approve", {}, 409)
        expect(manager, f"/template-versions/{old}/approve", {"reapprove_legacy": True}, 403, "権限")
        reapproved = setup(executive, f"/template-versions/{old}/approve", {"reapprove_legacy": True}, 200)
        h.check("legacy reapproval binds the stored legal references",
                reapproved["legal_source_refs"] == legacy_refs
                and reapproved["content_hash"] == bound_hash)
        h.check("legacy reapproval preserves historical interval",
                reapproved["status"] == "SUPERSEDED"
                and reapproved["actual_from"] == "2026-01-10"
                and reapproved["actual_to"] == "2026-02-01")
        issue(draft(op, contract, party, old), "2026-01-10")
    finally:
        h.sql(f"UPDATE document_template_versions SET content_hash='{saved_hash}' WHERE id={old}")

    dtype, legal_class = "CONCLUSION_INITIAL", "STATUTORY_CONCLUSION"
    baseline = {"legal_class": legal_class, "law_source_ref": "A1",
                "items": [{"item_key": "A1", "label": "A1"}],
                "effective_from": "2026-01-01", "version": h.next_baseline_version(legal_class)}
    previous = setup(manager, "/baselines", dict(baseline, items=[
        {"item_key": "A1_previous", "label": "A1 previous"},
    ]))
    setup(executive, f"/baselines/{previous['id']}/confirm", {}, 200)
    conclusion_template, conclusion_version = template(dtype, refs={"baseline_id": previous["id"]})
    approve(conclusion_version)
    activate(conclusion_version, "2026-01-01")
    older_snapshot = draft(dtype, contract, party, conclusion_version)["content_snapshot"]
    _, next_conclusion_version = template(dtype, conclusion_template, refs={"baseline_id": previous["id"]})
    approve(next_conclusion_version)
    activate(next_conclusion_version, "2026-02-01")
    pending = setup(executive, "/baselines",
                    dict(baseline, version=h.next_baseline_version(legal_class)))
    h.check("baseline pending until independent confirmation", pending["status"] == "PENDING")
    expect(manager, f"/baselines/{pending['id']}/confirm", {}, 403, "権限")
    expect(executive, f"/baselines/{pending['id']}/confirm", {}, 422, "同一人物")
    _, pending_ver = template(dtype, refs={"baseline_id": pending["id"]})
    approve(pending_ver)
    activate(pending_ver, "2026-01-01")
    issue(draft(dtype, contract, party, pending_ver), "2026-01-01", 422, "法定基準")
    issue(draft(dtype, contract, party, conclusion_version), "2026-01-01")
    confirmed = setup(second_executive, f"/baselines/{pending['id']}/confirm", {}, 200)
    h.check("independent executive activates baseline", confirmed["status"] == "ACTIVE")
    issue(draft(dtype, contract, party, pending_ver), "2026-01-01")
    stale_historical = draft(dtype, contract, party, conclusion_version)
    stale_historical["content_snapshot"] = older_snapshot
    issue(stale_historical, "2026-01-01", 422, "法定項目 A1")
    issue(draft(dtype, contract, party, conclusion_version), "2026-01-01")
    setup(manager, f"/baselines/{pending['id']}/supersede", {}, 200)

    original_payload = draft(op, contract, party, unpublished)
    original = issue(original_payload, "2026-02-01")
    correction = dict(original_payload, supersedes_instance_id=original["id"])
    expect(manager, "/instances", dict(correction, management_contract_id=other), 422, "management_contract_id")
    expect(manager, "/instances", dict(correction, document_type=dtype,
                                       template_version_id=conclusion_version), 422, "document_type")
    expect(manager, "/instances", dict(correction, business_root_key=f"A1-{tag()}"), 422, "business_root_key")
    expect(manager, "/instances", dict(correction, revision_no=1), 422, "revision_no")
    created = setup(manager, "/instances", correction)
    replay = setup(manager, "/instances", correction)
    h.check("identical correction draft retries return same id", created["id"] == replay["id"])
    expect(manager, "/instances", dict(correction, content_snapshot={"title": "different"}),
           409, "冪等")
    plain = draft(op, contract, party, unpublished)
    first = setup(manager, "/instances", plain)
    replay = setup(manager, "/instances", plain)
    h.check("identical draft retries return same id", first["id"] == replay["id"])
    expect(manager, "/instances", dict(plain, subject_refs={"lease_id": 1}), 409, "冪等")
    return contract, party, unpublished, conclusion_version


def financial_bridge(contract, party, wrong_version):
    path = "/instances/register-03"
    # E1 (R2-03/R2-04) fixture alignment: registration goes through the
    # 03 service identity; the crafted generation carries the full v2
    # binding; the claimed template version is approved+activated so its
    # actual interval covers the bound fact date.
    svc = h.service03_client()
    _, version = template("SETTLEMENT_STATEMENT")
    approve(version)
    activate(version, "2025-01-01")
    _s, _vrow = manager.call("GET", f"{h.G104}/template-versions/{version}")
    assert _s == 200
    file_id, sha = h.make_stored_file("a1-fin")
    other_file, _ = h.make_stored_file("a1-other", content=b"%PDF-1.4 other\n")
    payload = dict(source_event_id=f"g103:{file_id}", document_type="SETTLEMENT_STATEMENT",
                   source_fact_type="確定", template_version_id=version, file_id=file_id,
                   file_sha256=sha, management_contract_id=contract, recipient_party_id=party,
                   applicability_mode="FULL", content_snapshot={"title": "A1"})
    expect(svc, path, payload, 422, "生成事実")
    expect(svc, path, dict(payload, document_type="OPERATIONAL"), 422, "のみ登録")
    expect(svc, path, dict(payload, intake_kind="HISTORICAL_ACCEPTED"), 422, "intake_kind")
    import hashlib as _hl
    generation = dict(event_id=payload["source_event_id"], document_type="SETTLEMENT_STATEMENT",
                      source_fact_type="確定", template_version_id=version,
                      style_version_id="settlement-v1", file_id=file_id, file_sha256=sha,
                      management_contract_id=contract, recipient_party_id=party,
                      content_snapshot={"title": "A1"},
                      rendered_content_hash=_hl.sha256(json.dumps(
                          {"title": "A1"}, ensure_ascii=False, sort_keys=True,
                          default=str).encode()).hexdigest(),
                      source_refs={"source_settlement_ids": [1],
                                   "entity_type": "SETTLEMENT", "entity_id": 1},
                      statistics_as_of="2025-06-30T00:00:00Z", fact_date="2025-06-01",
                      render_mode="TEMPLATE_TITLE",
                      template_content_hash=_vrow["content_hash"],
                      template_title="A1",
                      rendered_scope={"title": "template_version",
                                      "headers": "fixed_renderer",
                                      "rows": "fixed_renderer"})
    h.sql("UPDATE stored_files SET g104_generation_fact="
          f"'{h.sql_escape(json.dumps(generation))}' WHERE id={file_id}")
    expect(finance, path, payload, 403, "権限")
    expect(manager, path, payload, 403, "権限")
    expect(svc, path, dict(payload, template_version_id=wrong_version), 422, "テンプレート")
    _, same_type_wrong_version = template("SETTLEMENT_STATEMENT")
    expect(svc, path, dict(payload, template_version_id=same_type_wrong_version), 422, "テンプレート")
    expect(svc, path, dict(payload, style_version_id="forged"), 422, "style_version_id")
    expect(svc, path, dict(payload, source_fact_type="案"), 422, "生成事実")
    created = setup(svc, path, payload)
    replay = setup(svc, path, payload)
    h.check("identical generation registration idempotent", created["id"] == replay["id"])
    for changes in ({"recipient_party_id": h.clone_party("A1-Away")},
                    {"document_type": "ANNUAL_SUMMARY"},
                    {"file_id": other_file, "file_sha256": None},
                    {"file_sha256": "0" * 64}):
        expect(svc, path, dict(payload, **changes), 409, "生成イベント")

    status, generated = executive.call("POST", "/api/rental/g103/reports/annual-summary/generate",
                                       {"management_contract_id": contract, "year": 2025})
    assert status == 201, (status, generated)
    _fact = json.loads(h.sql(
        f"SELECT g104_generation_fact FROM stored_files WHERE id={generated['file_id']}"))
    native = dict(payload, source_event_id=generated["source_event_id"],
                  document_type="ANNUAL_SUMMARY", source_fact_type="確定",
                  template_version_id=None, style_version_id=generated["style_version_id"],
                  file_id=generated["file_id"], file_sha256=generated["sha256"],
                  content_snapshot=_fact["content_snapshot"])
    expect(svc, path, dict(native, template_version_id=0), 422, "テンプレート")
    expect(svc, path, native, 201)

    _, _, approved_version = h.ensure_active_template(manager, executive, "SETTLEMENT_STATEMENT", items=[])
    settlement_code = f"A1-{tag()}"
    h.sql(f"""INSERT INTO owner_settlements
              (tenant_id, settlement_code, management_contract_id, settlement_month,
               settlement_kind, cutoff_date, opening_available_balance, collected_income,
               management_fee, approved_expenses, adjustment_amount, payable_amount,
               closing_available_balance, outstanding_expense_balance, calculation_snapshot, status)
              VALUES (1, '{settlement_code}', {contract}, '2026-01-01', 'REGULAR', '2026-01-31',
                      0, 0, 0, 0, 0, 0, 0, 0, '{{}}', 'FINALIZED')""")
    settlement_id = int(h.sql(f"SELECT id FROM owner_settlements WHERE settlement_code='{settlement_code}'"))
    generation_path = "/api/rental/g103/reports/settlement-statement/generate"
    status, wrong = executive.call("POST", generation_path, {
        "settlement_id": settlement_id, "template_version_id": wrong_version,
    })
    h.check("03 renderer rejects a different template document type",
            status == 422 and "document_type" in str(wrong.get("detail")), repr((status, wrong)))
    status, generated = executive.call("POST", generation_path, {
        "settlement_id": settlement_id, "template_version_id": approved_version,
    })
    assert status == 201, (status, generated)
    _fact = json.loads(h.sql(
        f"SELECT g104_generation_fact FROM stored_files WHERE id={generated['file_id']}"))
    real_payload = dict(payload, source_event_id=generated["source_event_id"],
                        template_version_id=approved_version, style_version_id=generated["style_version_id"],
                        file_id=generated["file_id"], file_sha256=generated["sha256"],
                        content_snapshot=_fact["content_snapshot"])
    instance = setup(svc, path, real_payload)
    expect(executive, f"/instances/{instance['id']}/accept-historical-confirm", {},
           422, "intake_kind")
    setup(executive, f"/instances/{instance['id']}/second-confirm", {}, 200)
    # R3 final-regression root cause (2026-12-07, disclosed): the E1
    # binding stores the ACTUAL 03-generated snapshot ({title, headers,
    # rows} -- no statutory items map), so Gate 2 legitimately blocks
    # ISSUE while a confirmed FINANCIAL_STATEMENT baseline with item_keys
    # is ACTIVE (e.g. the v1 baseline the harness ensure_active_template
    # creates when an earlier suite runs first). The A1-era fixture only
    # passed because it fabricated item coverage in the snapshot. This
    # fixture now establishes its class-baseline landscape explicitly
    # and proves both directions instead of depending on ambient state:
    # blocked under an item-bearing baseline, issued under a baseline
    # whose class carries no required items.
    def register_fs_baseline(items):
        ver_num = h.next_baseline_version("FINANCIAL_STATEMENT")
        s, base = manager.call("POST", f"{h.G104}/baselines", {
            "legal_class": "FINANCIAL_STATEMENT",
            "law_source_ref": f"A1-BRIDGE-v{ver_num}"[:32],
            "items": items,
            "version": ver_num,
            "effective_from": "2025-01-01",
        })
        assert s == 201, (s, base)
        sc, _ = executive.call(
            "POST", f"{h.G104}/baselines/{base['id']}/confirm", {})
        assert sc == 200, sc
        return base["id"]

    s, bases = manager.call(
        "GET", f"{h.G104}/baselines?legal_class=FINANCIAL_STATEMENT&status=ACTIVE")
    assert s == 200, (s, bases)

    def has_item_keys(row):
        return any(isinstance(it, dict) and it.get("item_key")
                   for it in (row.get("items") or []))

    latest = max(bases, key=lambda r: (r["version"], r["id"]), default=None)
    if latest is None or not has_item_keys(latest):
        register_fs_baseline([
            {"item_key": "item1", "label": "item1", "item_kind": "DOCUMENT_ITEM"},
            {"item_key": "item2", "label": "item2", "item_kind": "DOCUMENT_ITEM"},
            {"item_key": "item3", "label": "item3", "item_kind": "DOCUMENT_ITEM"},
        ])
    expect(manager, f"/instances/{instance['id']}/issue", {"fact_date": "2026-02-01"},
           422, "DC-09/DC-13")
    register_fs_baseline([])
    expect(manager, f"/instances/{instance['id']}/issue", {"fact_date": "2026-02-01"}, 200)


def receipts(contract, party, operational_version, conclusion_version):
    file_id, _ = h.make_stored_file("a1-receipt")
    checks = dict.fromkeys((
        "rental_housing", "management_method", "contract_period", "remuneration",
        "renewal_termination", "manager_registration", "management_services",
        "subcontracting", "liability", "owner_reporting", "tenant_notification",
    ), True)
    historical = dict(management_contract_id=contract, recipient_party_id=party,
                      applicability_mode="FULL", item_checks=checks,
                      file_id=file_id)
    path = "/instances/accept-historical"
    expect(manager, path, dict(historical, template_version_id=operational_version), 422, "document_type")
    expect(manager, path, dict(historical, recipient_party_id=h.clone_party("A1-Unrelated")), 422, "recipient_party_id")
    expect(manager, path, dict(historical, template_version_id=conclusion_version), 201)
    no_template = expect(manager, path, historical, 201)
    h.check("historical receipt without a template remains unbound",
            no_template.get("template_version_id") == 0)
    if no_template.get("id"):
        confirmed = expect(executive, f"/instances/{no_template['id']}/accept-historical-confirm", {
            "historical_issued_date": "2025-01-01T00:00:00Z",
            "delivery_evidence_ref": "A1 signed delivery evidence",
        }, 200)
        h.check("historical receipt without a template can be confirmed",
                confirmed.get("status") == "ISSUED")

    lease = int(h.sql("SELECT MIN(id) FROM leases WHERE tenant_id=1"))
    forged = issue(draft("OPERATIONAL", contract, party, operational_version,
                         subject_refs={"lease_id": lease}), "2026-02-01")
    payload = dict(subject_type="LEASE", subject_id=lease, file_id=file_id,
                   service_name="A1", external_namespace=f"A1-{tag()}",
                   external_reference="reference", obtained_at="2026-02-01T00:00:00Z")
    expect(manager, "/receipts", dict(payload, instance_id=forged["id"]), 409, "IDENTITY_MISMATCH")
    expect(manager, "/receipts", dict(payload, external_reference="no-instance"), 201)
    source = forged["file_id"]
    link_status, link_body = manager.call("POST", f"/api/rental/g102/files/{source}/links", {
        "entity_type": "LEASE", "entity_id": lease, "link_role": "EVIDENCE",
    })
    assert link_status == 201, (link_status, link_body)
    expect(manager, "/receipts", dict(payload, instance_id=forged["id"],
                                     external_reference="wrong-contract"), 409, "IDENTITY_MISMATCH")
    h.sql(f"""INSERT INTO management_contract_units
              (tenant_id, management_contract_id, unit_id, valid_from)
              SELECT 1, {contract}, unit_id, start_date FROM leases WHERE id={lease}""")
    expect(manager, "/receipts", dict(payload, instance_id=forged["id"],
                                     external_reference="registered-source"), 201)


if __name__ == "__main__":
    h.guard_environment()
    manager, executive, finance = h.demo(2), h.guest(), h.demo(3)
    second_executive, _ = h.ex02_client()
    consent_replacement()
    applicability_and_exemptions()
    contract, party, operational_version, conclusion_version = templates_baselines_and_corrections()
    financial_bridge(contract, party, operational_version)
    receipts(contract, party, operational_version, conclusion_version)
    h.finish()
