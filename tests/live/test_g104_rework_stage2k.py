"""RW-6 Stage 2 R3 sub-batch F: D2-1 / D2-2 evidence completion.

GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R2-20261207 section 1:
stage2d proved the R2 fixes with in-stack SQL tampering only. This suite
closes the two remaining evidence gaps with behaviour-level assertions:

D2-1(a) Code-level inventory of every path that can write
provision_blocks.ended_at (inspected 2026-12-07 on sb-r3@24716fa and
sb-r3base@806d06e; identical in both trees):
  1. INSERT  create_provision_block (backend/domain_g104.py):
     status='ACTIVE_BLOCK', ended_at is never set -> NULL at birth.
  2. UPDATE  formalize_provision_block: {'status': 'FORMALIZED',
     'ended_at': now} where now = _now_utc() at the formalize fact;
     reachable only from ACTIVE_BLOCK.
  3. UPDATE  release_provision_block: {'status': 'RELEASED',
     'ended_at': now} likewise, only from ACTIVE_BLOCK.
  These are the ONLY INSERT/UPDATE statements targeting provision_blocks
  in backend/ (grep 'provision_blocks' over backend/*.py, including all
  callers of the generic insert()/update() helpers).
  - rental.py: provision_blocks appears only in CREATE TABLE and in
    reconcile_g104_stage2c_schema (ADD COLUMN ended_at). No migration,
    startup reconcile (main.py run_startup_sequence ->
    verify_and_extend_*), or schema extension writes the column.
  - No background/scheduled task in backend/ references provision_blocks
    (only domain_g104.py mentions the table at all).
  Conclusion: NO path persists updated_at into ended_at. Every non-NULL
  ended_at is a real formalize/release fact time; legacy rows whose
  transition time was never persisted keep ended_at NULL forever,
  including across a code upgrade + startup reconcile (proved live by
  the seed -> restart -> verify flow below).

D2-1(b) Real upgrade path: mode 'seed' runs against the OLD stack
(sb-r3base): a provision block is created and released through the old
code's own API, then the row is put into the genuine legacy stock state
(ended_at NULL, only an early updated_at remains -- exactly what pre-R2
code left behind). The stack is then REPLACED by the new code
(sb-r3test compose, same database volume) whose startup reconcile runs
against the old database; mode 'verify' asserts ended_at is still NULL,
updated_at is byte-identical, and historical evaluation of a fact
inside the block interval still treats the end as unknown
(conservative), while a fact before the block start stays LEGAL.

D2-2 Real reference chain: an ISSUED document is produced through the
real issuance path (draft -> second-confirm -> issue, package bound).
Its template version is then put into the legacy-hash state (stored
content_hash replaced by the pre-R2 algorithm hash, as stock rows
carry). While legacy, fresh issuance against the version is blocked
(DC-15) -- the legacy state is behaviourally real. After
reapprove_legacy, this suite asserts the ORIGINAL issued package still
verifies end to end: package/content/approval hash chain recomputed
from the persisted rows, a real HAND delivery bound to the original
package_hash, an explanation bound to that delivery qualifying
expl-ready, and the approval identity traceable through the audit
chain (second-confirm ref == approval_hash; reapproval audit carries
legacy_content_hash:<legacy> with ref == the restored hash, which is
exactly the hash the issued document's approval chain binds).
"""
import hashlib
import json
import os
import sys

import g104harness as h
import test_g104_rework_stage2b as fixtures
import test_g104_rework_stage2c as s2c

STATE_PATH = os.environ.get(
    "STAGE2K_STATE", "/root/build/g104/r3/stage2k-seed.json")
BLOCK_START = "2026-11-19T10:00:00Z"
LEGACY_UPDATED_AT = "2026-11-20 10:00:00"
DURING = "2026-11-25T10:00:00Z"
BEFORE = "2026-11-19T09:00:00Z"
READY_AT = "2026-11-30T13:00:00Z"


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def sha(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- D2-1 seed
def seed():
    inst, contract, party = s2c.issued()
    s2c.consent(party)
    block = post("/provision-blocks", dict(
        party_id=party, received_at=BLOCK_START,
        source_note="F legacy stock block",
        scope={"method_types": ["EMAIL_SEND"]}))
    release = post(f"/provision-blocks/{block['id']}/release",
                   {"confirmed": True}, 200)
    h.check("F-D2-1 seed: old-code release persists its own ended_at",
            release.get("ended_at") is not None, repr(release))
    # Put the row into the genuine legacy stock state: pre-R2 transitions
    # changed only status + updated_at, so the end fact time was never
    # persisted. This is fixture construction; the assertions that matter
    # run after a full restart on the new code (verify mode).
    h.sql("UPDATE provision_blocks SET ended_at=NULL, "
          f"updated_at='{LEGACY_UPDATED_AT}' WHERE id={block['id']}")
    row = h.sql("SELECT CONCAT(status, '|', IFNULL(ended_at,'NULL'), '|', "
                f"updated_at) FROM provision_blocks WHERE id={block['id']}")
    h.check("F-D2-1 seed: legacy stock row staged (RELEASED, ended_at NULL)",
            row.startswith("RELEASED|NULL|2026-11-20 10:00:00"), repr(row))
    with open(STATE_PATH, "w") as fh:
        json.dump(dict(block_id=block["id"], instance_id=inst["id"],
                       contract_id=contract, party_id=party), fh)
    print(f"seed state written: {STATE_PATH}")


# -------------------------------------------------------------- D2-1 verify
def verify_upgrade():
    with open(STATE_PATH) as fh:
        state = json.load(fh)
    block_id, party = state["block_id"], state["party_id"]
    row = h.sql("SELECT CONCAT(status, '|', IFNULL(ended_at,'NULL'), '|', "
                f"updated_at) FROM provision_blocks WHERE id={block_id}")
    h.check("F-D2-1 upgrade: startup reconcile did NOT backfill ended_at",
            row.startswith("RELEASED|NULL|"), repr(row))
    h.check("F-D2-1 upgrade: updated_at identical after restart "
            "(no startup path touched the row)",
            row.startswith("RELEASED|NULL|" + LEGACY_UPDATED_AT), repr(row))
    view = fixtures.get(f"/provision-blocks?party_id={party}")
    mine = next(b for b in view if b["id"] == block_id)
    h.check("F-D2-1 upgrade: API view still reports ended_at=None",
            mine.get("ended_at") is None, repr(mine))
    inst = fixtures.get(f"/instances/{state['instance_id']}")
    during = s2c.manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                        at=DURING, record_format="PDF")
    s2c.verify(during, during["events"][0])
    s2c.completion(
        "F-D2-1 upgrade: historical fact inside legacy block stays "
        "conservative (end unknown) after new-code startup",
        inst, during, "UNVERIFIED", False)
    early = s2c.manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                       at=BEFORE, record_format="PDF")
    s2c.verify(early, early["events"][0])
    s2c.completion("F-D2-1 upgrade: fact before block start unaffected",
                   inst, early, "LEGAL", True)


# ------------------------------------------------------------------- D2-2
def instance_row(instance_id):
    raw = h.sql(
        "SELECT CONCAT(IFNULL(source_fact_type,'~'), '|', "
        "IFNULL(source_event_id,'~'), '|', recipient_party_id, '|', "
        "template_version_id) FROM document_instances "
        f"WHERE id={instance_id}")
    sft, sei, recipient, tpl = raw.split("|")
    snap = h.sql("SELECT content_snapshot FROM document_instances "
                 f"WHERE id={instance_id}")
    refs = h.sql("SELECT subject_refs FROM document_instances "
                 f"WHERE id={instance_id}")
    manifest = h.sql("SELECT package_manifest FROM document_instances "
                     f"WHERE id={instance_id}")
    hashes = h.sql("SELECT CONCAT(content_hash, '|', approval_hash, '|', "
                   f"package_hash) FROM document_instances WHERE id={instance_id}")
    content_hash, approval_hash, package_hash = hashes.split("|")
    return dict(
        snapshot=json.loads(snap), subject_refs=json.loads(refs or "{}"),
        source_fact_type=None if sft == "~" else sft,
        source_event_id=None if sei == "~" else int(sei),
        recipient_party_id=int(recipient), template_version_id=int(tpl),
        manifest=json.loads(manifest), content_hash=content_hash,
        approval_hash=approval_hash, package_hash=package_hash)


def approval_recompute(row, template_hash):
    snapshot = row["snapshot"]
    return sha({
        "content_hash": sha(snapshot),
        "template_version_id": row["template_version_id"],
        "template_content_hash": template_hash,
        "attachments": snapshot.get("attachments", [])
        if isinstance(snapshot, dict) else [],
        "recipient_party_id": row["recipient_party_id"],
        "subject_refs": row["subject_refs"],
        "source_fact_type": row["source_fact_type"],
        "source_event_id": row["source_event_id"],
    })


def legacy_reference_chain():
    base_id, _tpl, _ver = h.ensure_active_template(
        fixtures.manager, fixtures.executive, "EXPLANATION_INITIAL")
    contract, party = fixtures.contract_fixture()
    tmpl = post("/templates", {"document_type": "EXPLANATION_INITIAL",
                               "template_name": "F-D22-" + fixtures.tag()})
    items = [{"item_key": f"item{i}", "label": f"項目{i}",
              "item_kind": "DOCUMENT_ITEM"} for i in (1, 2, 3)]
    body = {"title": "EXPLANATION_INITIAL", "items": items, "checklist": []}
    refs = {"baseline_id": base_id}
    ver = post(f"/templates/{tmpl['id']}/versions", {
        "body_definition": body, "legal_source_refs": refs,
        "planned_from": "2026-01-01"})
    post(f"/template-versions/{ver['id']}/approve", {}, 200,
         client=fixtures.executive)
    post(f"/template-versions/{ver['id']}/activate", {}, 200)
    bound_hash = ver["content_hash"]
    legacy_hash = hashlib.sha256(
        (canonical(body) + "" + canonical(body.get("checklist", [])))
        .encode("utf-8")).hexdigest()
    h.check("F-D2-2 fixture: legacy algorithm hash differs from bound hash",
            legacy_hash != bound_hash, legacy_hash)

    payload = fixtures.draft("EXPLANATION_INITIAL", contract, party,
                             template_version_id=ver["id"])
    issued = fixtures.issue(payload)
    row = instance_row(issued["id"])
    h.check("F-D2-2 issued package chain recomputes before legacy tamper",
            sha(row["manifest"]) == row["package_hash"]
            and row["manifest"]["content_hash"] == row["content_hash"]
            and sha(row["snapshot"]) == row["content_hash"]
            and row["manifest"]["approval_hash"] == row["approval_hash"]
            and approval_recompute(row, bound_hash) == row["approval_hash"],
            repr(row["package_hash"]))

    # Legacy stock state: the version row now carries the old-algorithm
    # hash, exactly as pre-R2 rows do in a real old database.
    h.sql(f"UPDATE document_template_versions SET content_hash='{legacy_hash}' "
          f"WHERE id={ver['id']}")
    stored = h.sql("SELECT content_hash FROM document_template_versions "
                   f"WHERE id={ver['id']}")
    h.check("F-D2-2 legacy state staged on the version row",
            stored == legacy_hash, repr(stored))

    # The legacy state is behaviourally real: fresh issuance against this
    # version is refused by the DC-15 hash gate.
    draft2 = post("/instances", fixtures.draft(
        "EXPLANATION_INITIAL", contract, party,
        template_version_id=ver["id"]))
    post(f"/instances/{draft2['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    status, resp = fixtures.manager.call(
        "POST", h.G104 + f"/instances/{draft2['id']}/issue", {})
    h.check("F-D2-2 while legacy, new issuance is blocked by the hash gate",
            status != 200 and ("DC-15" in str(resp) or "ハッシュ" in str(resp)),
            repr((status, resp)))
    # ...while the already-issued document's persisted package chain is
    # untouched by the version row's legacy state.
    row_mid = instance_row(issued["id"])
    h.check("F-D2-2 issued package chain intact while version is legacy",
            sha(row_mid["manifest"]) == row_mid["package_hash"]
            and row_mid["approval_hash"] == row["approval_hash"]
            and row_mid["manifest"]["approval_hash"] == row["approval_hash"],
            repr(row_mid["package_hash"]))

    done = post(f"/template-versions/{ver['id']}/approve",
                {"reapprove_legacy": True}, 200, client=fixtures.executive)
    h.check("F-D2-2 reapproval restores exactly the hash the issued "
            "document binds", done["content_hash"] == bound_hash, repr(done))
    h.check("F-D2-2 version stays ACTIVE after reapproval",
            done["status"] == "ACTIVE", repr(done["status"]))

    audit = h.sql("SELECT reason FROM audit_events WHERE "
                  "action='g104.template_versions.approve' "
                  f"AND object_id={ver['id']} ORDER BY id DESC LIMIT 1")
    detail = json.loads(audit) if audit else {}
    h.check("F-D2-2 reapproval audit preserves the legacy hash",
            detail.get("note") == f"legacy_content_hash:{legacy_hash}",
            repr(audit))
    h.check("F-D2-2 reapproval audit ref is the restored (bound) hash",
            detail.get("ref") == bound_hash, repr(audit))
    confirm_audit = h.sql(
        "SELECT reason FROM audit_events WHERE "
        "action='g104.instances.second_confirm' "
        f"AND object_id={issued['id']} ORDER BY id DESC LIMIT 1")
    confirm_detail = json.loads(confirm_audit) if confirm_audit else {}
    h.check("F-D2-2 approval identity traceable: second-confirm audit "
            "ref == issued approval_hash",
            confirm_detail.get("ref") == row["approval_hash"],
            repr(confirm_audit))

    row = instance_row(issued["id"])
    tpl_now = h.sql("SELECT content_hash FROM document_template_versions "
                    f"WHERE id={ver['id']}")
    h.check("F-D2-2 after reapproval the full package/approval/content "
            "chain of the ORIGINAL issued document verifies",
            sha(row["manifest"]) == row["package_hash"]
            and row["manifest"]["content_hash"] == row["content_hash"]
            and sha(row["snapshot"]) == row["content_hash"]
            and row["manifest"]["approval_hash"] == row["approval_hash"]
            and approval_recompute(row, tpl_now) == row["approval_hash"],
            repr(row["package_hash"]))

    # Behavioural: the healed version issues again (re-confirm recomputes
    # the binding under the restored hash), and the ORIGINAL document
    # still delivers against its original package and qualifies an
    # explanation bound to that delivery.
    post(f"/instances/{draft2['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    healed = post(f"/instances/{draft2['id']}/issue", {}, 200)
    h.check("F-D2-2 after reapproval the version issues new documents",
            healed.get("status") == "ISSUED", repr(healed.get("status")))
    inst = fixtures.get(f"/instances/{issued['id']}")
    delivery = fixtures.hand(inst, party)
    h.check("F-D2-2 original document delivers against its original "
            "package after reapproval",
            delivery.get("package_hash") == row["package_hash"],
            repr(delivery.get("package_hash")))
    materials_file, _ = h.make_stored_file(
        "stage2k-materials",
        json.dumps(inst["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"],
        ended_at="2026-11-30T12:30:00Z",
        materials_content_hash=inst["content_hash"],
        materials_evidence_file_id=materials_file))
    ready = fixtures.get(
        f"/criteria/expl-ready?contract_id={contract}&at={READY_AT}")
    h.check("F-D2-2 explanation bound to the original package delivery "
            "qualifies expl-ready after reapproval",
            ready["ready"] is True, repr(ready))


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive, fixtures.finance = (
        h.demo(2), h.guest(), h.demo(3))
    s2c.evidence, _ = h.make_stored_file("stage2k")
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    sections = []
    if mode in ("seed", "all"):
        sections.append(seed)
    if mode in ("verify", "all"):
        sections.append(verify_upgrade)
    if mode in ("verify", "d2only", "all"):
        sections.append(legacy_reference_chain)
    for section in sections:
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError,
                ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
