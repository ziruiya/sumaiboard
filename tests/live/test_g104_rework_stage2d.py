"""RW-6 Stage 2 R2 targeted rework proofs (GPT pre-review R2-01/R2-02, D2)."""
import hashlib
import json

import g104harness as h
import test_g104_rework_stage2b as fixtures
import test_g104_rework_stage2c as s2c

BEFORE = "2026-11-19T10:00:00Z"
AFTER = "2026-11-30T13:00:00Z"


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def ready(contract, at):
    body = fixtures.get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    return body["ready"]


def make_complaint(contract):
    status, complaint = fixtures.manager.call("POST", "/api/rental/complaints", {
        "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
        "description": fixtures.tag(), "assigned_user_id": 2,
        "received_at": "2026-06-01T00:00:00Z",
    })
    assert status == 201, (status, complaint)
    cid = complaint["id"]
    post(f"/complaints/{cid}/classify", dict(
        statutory_class="UNCLASSIFIED", classification_note="Linked",
        management_contract_id=contract, occurred_at="2026-06-01T00:00:00Z"), 200)
    return cid


def report_blocked(contract, cid):
    result = fixtures.get(
        f"/complaints/report-set?contract_id={contract}"
        "&period_start=2026-06-01&period_end=2026-06-30")
    return any(f"complaint_id={cid}" in r for r in result["gate_blockers"])


def role_matrix():
    contract, _party = fixtures.contract_fixture()
    cid = make_complaint(contract)
    h.check("R2-01 unclassified complaint blocks before exclusion",
            report_blocked(contract, cid))
    exclude = f"/complaints/{cid}/exclude-from-report"
    payload = dict(contract_id=contract, basis="Reviewed: outside entrusted service")
    post(exclude, payload, 403, "権限", client=fixtures.finance)
    post(exclude, payload)  # manager: the frozen spec 14.2 role
    h.check("R2-01 manager exclusion clears the complaint gate",
            not report_blocked(contract, cid))

    contract2, _party2 = fixtures.contract_fixture()
    cid2 = make_complaint(contract2)
    h.check("R2-01 second complaint blocks before exclusion",
            report_blocked(contract2, cid2))
    post(f"/complaints/{cid2}/exclude-from-report",
         dict(contract_id=contract2, basis="Reviewed: outside entrusted service"),
         client=fixtures.executive)
    h.check("R2-01 executive (manager hierarchy) exclusion also clears",
            not report_blocked(contract2, cid2))


def legacy_block_end():
    inst, _contract, party = s2c.issued()
    s2c.consent(party)
    block = post("/provision-blocks", dict(
        party_id=party, received_at="2026-11-19T10:00:00Z",
        source_note="legacy stop", scope={"method_types": ["EMAIL_SEND"]}))
    release = post(f"/provision-blocks/{block['id']}/release",
                   {"confirmed": True}, 200)
    h.check("R2-D2-1 released block persists ended_at before tampering",
            release.get("ended_at") is not None, repr(release))
    # Simulate a legacy row: the release fact time was never persisted and
    # only an early system timestamp remains.
    h.sql("UPDATE provision_blocks SET ended_at=NULL, "
          f"updated_at='2026-11-20 10:00:00' WHERE id={block['id']}")
    row = s2c.manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                     at="2026-11-25T10:00:00Z", record_format="PDF")
    s2c.verify(row, row["events"][0])
    s2c.completion("R2-D2-1 legacy block with unknown end stays conservative",
                   inst, row, "UNVERIFIED", False)
    early = s2c.manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                       at="2026-11-19T09:00:00Z", record_format="PDF")
    s2c.verify(early, early["events"][0])
    s2c.completion("R2-D2-1 fact before block start is unaffected",
                   inst, early, "LEGAL", True)


def legacy_hash_preserved():
    h.ensure_doc_type(fixtures.manager, "EXPLANATION_INITIAL")
    tmpl = post("/templates", {"document_type": "EXPLANATION_INITIAL",
                               "template_name": "R2D-" + fixtures.tag()})
    body = {"title": "R2D"}
    refs = {"source": "r2d"}
    ver = post(f"/templates/{tmpl['id']}/versions", {
        "body_definition": body, "legal_source_refs": refs,
        "planned_from": "2025-01-01", "planned_to": "2025-12-31"})
    legacy_payload = json.dumps(body, ensure_ascii=False, sort_keys=True) + "[]"
    legacy_hash = hashlib.sha256(legacy_payload.encode("utf-8")).hexdigest()
    h.sql(f"UPDATE document_template_versions SET content_hash='{legacy_hash}' "
          f"WHERE id={ver['id']}")
    done = post(f"/template-versions/{ver['id']}/approve",
                {"reapprove_legacy": True}, 200, client=fixtures.executive)
    h.check("R2-D2-2 reapproval moves to the bound hash",
            done["content_hash"] != legacy_hash, repr(done))
    reason = h.sql("SELECT reason FROM audit_events WHERE "
                   "action='g104.template_versions.approve' "
                   f"AND object_id={ver['id']} ORDER BY id DESC LIMIT 1")
    h.check("R2-D2-2 legacy hash preserved in the audit chain",
            reason is not None and f"legacy_content_hash:{legacy_hash}" in str(reason),
            repr(reason))
    ver2 = post(f"/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": "R2D2"}, "legal_source_refs": refs,
        "planned_from": "2025-01-01", "planned_to": "2025-12-31"})
    post(f"/template-versions/{ver2['id']}/approve", {}, 200,
         client=fixtures.executive)
    reason2 = h.sql("SELECT reason FROM audit_events WHERE "
                    "action='g104.template_versions.approve' "
                    f"AND object_id={ver2['id']} ORDER BY id DESC LIMIT 1")
    h.check("R2-D2-2 ordinary approval carries no legacy marker",
            reason2 is not None and "legacy_content_hash" not in str(reason2),
            repr(reason2))


def materials_binding():
    contract, party = fixtures.contract_fixture()
    inst = post("/instances", fixtures.draft("EXPLANATION_INITIAL", contract, party))
    materials_file, _ = h.make_stored_file(
        "stage2d-equivalent",
        json.dumps(inst["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    post("/explanations", fixtures.explain(
        inst, party, ended_at=BEFORE,
        materials_content_hash=inst["content_hash"],
        materials_evidence_file_id=materials_file))
    post(f"/instances/{inst['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    post(f"/instances/{inst['id']}/issue", {}, 200)
    count = h.sql("SELECT COUNT(*) FROM document_deliveries "
                  f"WHERE instance_id={inst['id']}")
    h.check("R2-02 ISSUE creates no delivery rows", int(count) == 0, repr(count))
    h.check("R2-02 artifact alone without delivery does not qualify",
            ready(contract, AFTER) is False)
    delivery = fixtures.hand(inst, party)
    # R3 R2-02 construction correction (disclosed): GPT ruled this exact
    # coexistence scene unacceptable as closing evidence -- the DRAFT
    # explanation never bound the later delivery, so it must still NOT
    # qualify; only a record bound to that very delivery may qualify.
    h.check("R2-02 (R3) unbound artifact plus later delivery still does not qualify",
            ready(contract, AFTER) is False)
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"],
        ended_at="2026-11-30T12:30:00Z",
        materials_content_hash=inst["content_hash"],
        materials_evidence_file_id=materials_file))
    h.check("R2-02 artifact plus the bound completed delivery to the recipient qualifies",
            ready(contract, AFTER) is True)

    contract2, party2 = fixtures.contract_fixture()
    inst2 = post("/instances", fixtures.draft("EXPLANATION_INITIAL", contract2, party2))
    file2, _ = h.make_stored_file(
        "stage2d-wrong",
        json.dumps(inst2["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    post("/explanations", fixtures.explain(
        inst2, party2, ended_at=BEFORE,
        materials_content_hash=inst2["content_hash"],
        materials_evidence_file_id=file2))
    post(f"/instances/{inst2['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    issued2 = post(f"/instances/{inst2['id']}/issue", {}, 200)
    dest = json.dumps({"party_id": party, "address": "other recipient"})
    h.sql("INSERT INTO document_deliveries "
          "(tenant_id,instance_id,attempt_no,method,destination_snapshot,package_hash,"
          "initiated_by,initiated_at,channel,execution_idempotency_key,status) VALUES "
          f"(1,{inst2['id']},1,'HAND','{h.sql_escape(dest)}',"
          f"'{issued2['package_hash']}',2,'2026-11-30 12:00:00',"
          f"'MANUAL_REGISTERED','{fixtures.tag()}','COMPLETED')")
    h.check("R2-02 delivery addressed to another recipient does not qualify",
            ready(contract2, AFTER) is False)


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive, fixtures.finance = (
        h.demo(2), h.guest(), h.demo(3))
    s2c.evidence, _ = h.make_stored_file("stage2d")
    for section in (role_matrix, legacy_block_end, legacy_hash_preserved,
                    materials_binding):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError, ValueError,
                OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
