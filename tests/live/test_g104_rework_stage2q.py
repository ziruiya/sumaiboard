"""RW-6 Stage 2 R4-08 (R3-D2-2-01): genuine OLD-algorithm issuance chain.

GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R3-20261207, D2-2 PARTIAL:
stage2k's D2-2 evidence was rejected because its document was issued
under the NEW template-hash algorithm first, the version row was then
SQL-swapped to the legacy hash, and reapprove_legacy merely restored
the very hash the approval chain had bound from the start. Restoring it
proved nothing about a document whose approval chain genuinely bound
the OLD hash at issuance time.

Old-algorithm定位 (researched 2026-12-08 on sb-r3 history):
  template_version_content_hash in backend/domain_g104.py
  - OLD (ceb115a, the original G1-04 code, unchanged through 4906165 =
    RW-6 Stage 1 HEAD): sha256(canonical_json(body_definition)
    + layout_sha256 + canonical_json(checklist)). legal_source_refs is
    stored on the row but does NOT enter the hash.
  - NEW (introduced by 9db33ff, RW-6 Stage 2 FIX-A+FIX-B, STAGE0-M03):
    the same raw string PLUS canonical_json(legal_source_refs).
    template_version_content_hash(..., legacy=True) reproduces the OLD
    algorithm byte-for-byte (same body/checklist terms, refs omitted).
  - Legacy判定: there is no explicit flag. DC-15 gates (template
    approve / activate / ISSUE Gate 1) compare the stored content_hash
    against the NEW-algorithm recompute; a mismatch marks the row as
    legacy stock and blocks fresh issuance. reapprove_legacy first
    verifies stored == OLD-algorithm recompute, then rewrites the row's
    content_hash to the NEW hash and records the old one in the audit
    chain as note "legacy_content_hash:<old>" (ref == new hash).

This suite therefore builds the fixture on a REAL old-code stack
(git worktree of 4906165, docker-compose.r4old.yml, same MySQL volume
as the r3test stack) and walks the genuine old-code path end to end:
baseline -> template version (hash computed BY THE OLD CODE) ->
approve -> activate -> instance draft -> second-confirm -> ISSUE.
No SQL writes to any hash anywhere in this suite; the only SQL is
read-back. Mode 'oldseed' runs against the old stack and asserts the
stored version hash equals the OLD-algorithm hash (and differs from
the NEW one) and that the issued approval_hash recomputes ONLY under
the OLD template hash -- the assertion stage2k could never make.

Mode 'verify' runs after the stack is replaced by the current code
(sb-r3, docker-compose.r3test.yml, same volume; startup migrates the
v17 database to v19) and asserts GPT's five conditions:
  1. original approval_hash and package_hash unchanged by the upgrade
     and by reapprove_legacy;
  2. the approval chain recomputes under the template hash bound at
     original approval time (the OLD hash, recovered from the audit
     chain note, not from this suite's state file);
  3. original approver / second confirmer / issuer and the later
     re-approver are all traceable (instance columns + audit actors);
  4. new issuance after reapproval binds the NEW hash;
  5. the historical document's evidence chain is never rewritten
     (every persisted field of the issued instance is byte-identical
     to the values captured on the old stack).
Plus behaviour: while the version is legacy, fresh issuance is blocked
by DC-15; a still-DRAFT document second-confirmed under the old hash
cannot issue after reapproval until it is re-confirmed (its approval
is then re-bound under the NEW hash by a new, traceable act); the
original issued document still delivers (HAND, bound to its original
package_hash) and an explanation bound to that delivery qualifies
expl-ready.
"""
import hashlib
import json
import os
import sys

import g104harness as h
import test_g104_rework_stage2b as fixtures

STATE_PATH = os.environ.get(
    "STAGE2Q_STATE", "/root/build/g104/r4/stage2q-seed.json")
READY_AT = "2026-11-30T13:00:00Z"
DOC_TYPE = "EXPLANATION_INITIAL"


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def sha(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def old_algorithm_hash(body, layout_sha, refs):
    raw = canonical(body) + (layout_sha or "") + canonical(
        body.get("checklist", []))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_algorithm_hash(body, layout_sha, refs):
    raw = canonical(body) + (layout_sha or "") + canonical(
        body.get("checklist", [])) + canonical(refs)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
    if manifest in ("", "NULL"):
        manifest = "" 
    hashes = h.sql("SELECT CONCAT(IFNULL(content_hash,'~'), '|', "
                   "IFNULL(approval_hash,'~'), '|', IFNULL(package_hash,'~')) "
                   f"FROM document_instances WHERE id={instance_id}")
    content_hash, approval_hash, package_hash = hashes.split("|")
    return dict(
        snapshot=json.loads(snap), subject_refs=json.loads(refs or "{}"),
        source_fact_type=None if sft == "~" else sft,
        source_event_id=None if sei == "~" else int(sei),
        recipient_party_id=int(recipient), template_version_id=int(tpl),
        manifest=json.loads(manifest) if manifest else None,
        manifest_raw=manifest,
        content_hash=content_hash,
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


def instance_fingerprint(instance_id):
    return h.sql(
        "SELECT CONCAT(status, '|', content_hash, '|', approval_hash, '|', "
        "package_hash, '|', doc_number, '|', issued_by, '|', "
        "second_confirmer_id, '|', issued_at, '|', file_id) "
        "FROM document_instances "
        f"WHERE id={instance_id}")


def audit_row(action, object_id, latest=False):
    order = "DESC" if latest else "ASC"
    raw = h.sql(
        "SELECT CONCAT(id, '|', IFNULL(actor_id,'~')) FROM audit_events "
        f"WHERE action='{action}' AND object_id={object_id} "
        f"ORDER BY id {order} LIMIT 1")
    reason = h.sql(
        "SELECT reason FROM audit_events "
        f"WHERE action='{action}' AND object_id={object_id} "
        f"ORDER BY id {order} LIMIT 1")
    if not raw:
        return None
    audit_id, actor = raw.split("|")
    return dict(id=int(audit_id),
                actor_id=None if actor == "~" else int(actor),
                detail=json.loads(reason) if reason else {})


# ------------------------------------------------------------------ oldseed
def ensure_baseline_old(legal_class, items):
    s, bases = fixtures.manager.call(
        "GET", h.G104 + f"/baselines?legal_class={legal_class}&status=ACTIVE")
    assert s == 200, (s, bases)
    if bases:
        return sorted(bases, key=lambda r: (r["version"], r["id"]))[-1]["id"]
    ver_num = int(h.sql(
        "SELECT COALESCE(MAX(version), 0) FROM statutory_baselines "
        f"WHERE tenant_id=1 AND legal_class='{legal_class}'")) + 1
    base = post("/baselines", {
        "legal_class": legal_class,
        "law_source_ref": f"LAW-{legal_class[:12]}-v{ver_num}"[:32],
        "items": items, "version": ver_num, "effective_from": "2026-01-01"})
    post(f"/baselines/{base['id']}/confirm", {}, 200,
         client=fixtures.executive)
    return base["id"]


def oldseed():
    legal_class = h.LEGAL_CLASS_BY_DOC_TYPE[DOC_TYPE]
    h.ensure_doc_type(fixtures.manager, DOC_TYPE)
    items = [{"item_key": f"item{i}", "label": f"項目{i}",
              "item_kind": "DOCUMENT_ITEM"} for i in (1, 2, 3)]
    base_id = ensure_baseline_old(legal_class, items)
    contract, party = fixtures.contract_fixture()

    tmpl = post("/templates", {"document_type": DOC_TYPE,
                               "template_name": "Q-OLD-"
                               + fixtures.tag()})
    body = {"title": DOC_TYPE, "items": items, "checklist": []}
    refs = {"baseline_id": base_id}
    ver = post(f"/templates/{tmpl['id']}/versions", {
        "body_definition": body, "legal_source_refs": refs,
        "planned_from": "2026-01-01"})
    old_hash = old_algorithm_hash(body, "", refs)
    new_hash = new_algorithm_hash(body, "", refs)
    h.check("Q-oldseed fixture: old and new algorithm hashes differ",
            old_hash != new_hash, old_hash)
    stored = h.sql("SELECT content_hash FROM document_template_versions "
                   f"WHERE id={ver['id']}")
    h.check("Q-oldseed: OLD code stored the OLD-algorithm hash at "
            "version creation (no SQL tampering anywhere in this suite)",
            stored == old_hash, repr(stored))
    h.check("Q-oldseed: stored hash is NOT the new-algorithm hash",
            stored != new_hash, repr(stored))

    post(f"/template-versions/{ver['id']}/approve", {}, 200,
         client=fixtures.executive)
    stored = h.sql("SELECT content_hash FROM document_template_versions "
                   f"WHERE id={ver['id']}")
    h.check("Q-oldseed: old-code approval left the OLD hash in place",
            stored == old_hash, repr(stored))
    post(f"/template-versions/{ver['id']}/activate",
         {"activation_date": "2026-01-01"}, 200)

    snap = h.build_snapshot_for_baseline(fixtures.manager, legal_class)

    def draft_old(root_key):
        return post("/instances", dict(
            document_type=DOC_TYPE, template_version_id=ver["id"],
            management_contract_id=contract, recipient_party_id=party,
            business_root_key=root_key, content_snapshot=snap,
            applicability_mode="FULL"))

    issued = draft_old("Q-OLD-ISSUED-" + fixtures.tag())
    post(f"/instances/{issued['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    issued = post(f"/instances/{issued['id']}/issue", {}, 200)
    h.check("Q-oldseed: document ISSUED on the old code",
            issued.get("status") == "ISSUED", repr(issued.get("status")))
    row = instance_row(issued["id"])
    h.check("Q-oldseed: issued approval chain recomputes under the OLD "
            "template hash (genuinely bound at issuance)",
            approval_recompute(row, old_hash) == row["approval_hash"],
            row["approval_hash"])
    h.check("Q-oldseed: issued approval chain does NOT recompute under "
            "the NEW template hash (the stage2k fixture could not say "
            "this -- its chain was born bound to the new hash)",
            approval_recompute(row, new_hash) != row["approval_hash"],
            row["approval_hash"])
    h.check("Q-oldseed: package chain recomputes on the old code",
            sha(row["manifest"]) == row["package_hash"]
            and row["manifest"]["content_hash"] == row["content_hash"]
            and sha(row["snapshot"]) == row["content_hash"]
            and row["manifest"]["approval_hash"] == row["approval_hash"],
            row["package_hash"])

    # A second document left second-confirmed but unissued on the old
    # code: its approval also binds the OLD hash at this point.
    draft = draft_old("Q-OLD-DRAFT-" + fixtures.tag())
    post(f"/instances/{draft['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    drow = instance_row(draft["id"])
    h.check("Q-oldseed: pending draft's approval also binds the OLD hash",
            approval_recompute(drow, old_hash) == drow["approval_hash"]
            and approval_recompute(drow, new_hash) != drow["approval_hash"],
            drow["approval_hash"])

    ver_audit = audit_row("g104.template_versions.approve", ver["id"])
    h.check("Q-oldseed: old-code template approval audit ref is the "
            "OLD hash", ver_audit["detail"].get("ref") == old_hash,
            repr(ver_audit))
    confirm_audit = audit_row("g104.instances.second_confirm", issued["id"])
    issue_audit = audit_row("g104.instances.issue", issued["id"])
    ver_row = h.sql(
        "SELECT CONCAT(created_by, '|', approved_by, '|', status) FROM "
        f"document_template_versions WHERE id={ver['id']}")
    v_created, v_approved, v_status = ver_row.split("|")
    state = dict(
        baseline_id=base_id, contract_id=contract, party_id=party,
        template_id=tmpl["id"], version_id=ver["id"],
        body=body, refs=refs, old_hash=old_hash, new_hash=new_hash,
        version_created_by=int(v_created),
        version_approved_by=int(v_approved),
        version_status=v_status,
        template_approve_actor=ver_audit["actor_id"],
        instance_id=issued["id"], draft_id=draft["id"],
        fingerprint=instance_fingerprint(issued["id"]),
        manifest_raw=row["manifest_raw"],
        approval_hash=row["approval_hash"],
        package_hash=row["package_hash"],
        content_hash=row["content_hash"],
        draft_approval_hash=drow["approval_hash"],
        second_confirmer=confirm_audit["actor_id"],
        issuer=issue_audit["actor_id"],
    )
    with open(STATE_PATH, "w") as fh:
        json.dump(state, fh)
    print(f"oldseed state written: {STATE_PATH}")


# ------------------------------------------------------------------- verify
def verify():
    with open(STATE_PATH) as fh:
        st = json.load(fh)
    ver_id, inst_id = st["version_id"], st["instance_id"]
    old_hash, new_hash = st["old_hash"], st["new_hash"]

    migrated = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
        "TABLE_SCHEMA='sb_g104' AND TABLE_NAME IN "
        "('legal_confirmation_versions','manual_verification_corrections')")
    h.check("Q-upgrade: v17 database migrated by new-code startup "
            "(v18/v19 tables present)", migrated == "2", repr(migrated))

    stored = h.sql("SELECT content_hash FROM document_template_versions "
                   f"WHERE id={ver_id}")
    h.check("Q-upgrade: startup/migration did NOT rewrite the legacy "
            "version hash (still the OLD hash)", stored == old_hash,
            repr(stored))
    # body_definition / legal_source_refs are MySQL JSON columns: the
    # server re-orders keys by its own rules, so equality is judged on
    # the parsed structure, not the raw bytes.
    body_now = h.sql("SELECT body_definition FROM "
                     f"document_template_versions WHERE id={ver_id}")
    refs_now = h.sql("SELECT legal_source_refs FROM "
                     f"document_template_versions WHERE id={ver_id}")
    h.check("Q-upgrade: version body/refs unchanged after upgrade "
            "(parsed JSON equality; JSON column key order is server-"
            "normalised)", json.loads(body_now) == st["body"]
            and json.loads(refs_now) == st["refs"],
            repr(body_now[:80]))

    row = instance_row(inst_id)
    h.check("Q-cond5 pre: issued instance fingerprint identical after "
            "upgrade", instance_fingerprint(inst_id) == st["fingerprint"],
            instance_fingerprint(inst_id))
    h.check("Q-cond5 pre: package manifest byte-identical after upgrade",
            row["manifest_raw"] == st["manifest_raw"], "")
    h.check("Q-cond1 pre: approval/package hashes unchanged by upgrade",
            row["approval_hash"] == st["approval_hash"]
            and row["package_hash"] == st["package_hash"], "")
    h.check("Q-cond2 pre: historical approval recomputes under the OLD "
            "hash on the NEW code (before any reapproval)",
            approval_recompute(row, old_hash) == row["approval_hash"], "")
    h.check("Q-cond2 pre: ... and not under the NEW hash",
            approval_recompute(row, new_hash) != row["approval_hash"], "")

    # While legacy, fresh issuance is blocked by the DC-15 hash gate.
    snap = h.build_snapshot_for_baseline(
        fixtures.manager, h.LEGAL_CLASS_BY_DOC_TYPE[DOC_TYPE])
    blocked_draft = post("/instances", dict(
        document_type=DOC_TYPE, template_version_id=ver_id,
        management_contract_id=st["contract_id"],
        recipient_party_id=st["party_id"],
        business_root_key="Q-NEW-BLOCKED-" + fixtures.tag(),
        content_snapshot=snap, applicability_mode="FULL"))
    post(f"/instances/{blocked_draft['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    status, resp = fixtures.manager.call(
        "POST", h.G104 + f"/instances/{blocked_draft['id']}/issue", {})
    h.check("Q-legacy: fresh issuance against the legacy version is "
            "blocked by the hash gate on the new code",
            status != 200 and ("DC-15" in str(resp) or "ハッシュ" in str(resp)),
            repr((status, resp)))

    # Reapproval under the new code.
    done = post(f"/template-versions/{ver_id}/approve",
                {"reapprove_legacy": True}, 200, client=fixtures.executive)
    h.check("Q-reapprove: version hash becomes the NEW-algorithm hash",
            done["content_hash"] == new_hash, repr(done))
    h.check("Q-reapprove: version stays ACTIVE",
            done["status"] == "ACTIVE", repr(done["status"]))
    re_audit = audit_row("g104.template_versions.approve", ver_id,
                         latest=True)
    h.check("Q-cond2: reapproval audit preserves the OLD hash as "
            "legacy_content_hash note",
            re_audit["detail"].get("note") == f"legacy_content_hash:{old_hash}",
            repr(re_audit))
    h.check("Q-cond2: reapproval audit ref is the NEW hash",
            re_audit["detail"].get("ref") == new_hash, repr(re_audit))
    recovered_old = re_audit["detail"]["note"].split(":", 1)[1]
    row = instance_row(inst_id)
    h.check("Q-cond2: approval chain recomputes under the template "
            "hash recovered from the audit chain (the hash bound at "
            "original approval time)",
            approval_recompute(row, recovered_old) == row["approval_hash"],
            recovered_old)

    h.check("Q-cond1: original approval_hash and package_hash unchanged "
            "by reapproval",
            row["approval_hash"] == st["approval_hash"]
            and row["package_hash"] == st["package_hash"], "")
    h.check("Q-cond5: issued instance fingerprint + manifest still "
            "byte-identical after reapproval",
            instance_fingerprint(inst_id) == st["fingerprint"]
            and row["manifest_raw"] == st["manifest_raw"], "")

    orig_audit = audit_row("g104.template_versions.approve", ver_id)
    confirm_audit = audit_row("g104.instances.second_confirm", inst_id)
    issue_audit = audit_row("g104.instances.issue", inst_id)
    h.check("Q-cond3: original template approver traceable via audit "
            "(actor + ref == OLD hash)",
            orig_audit["actor_id"] == st["template_approve_actor"]
            == st["version_approved_by"]
            and orig_audit["detail"].get("ref") == old_hash,
            repr(orig_audit))
    h.check("Q-cond3: original second confirmer traceable (instance "
            "column + audit actor + audit ref == approval_hash)",
            confirm_audit["actor_id"] == st["second_confirmer"]
            and confirm_audit["detail"].get("ref") == st["approval_hash"]
            and h.sql("SELECT second_confirmer_id FROM document_instances "
                      f"WHERE id={inst_id}") == str(st["second_confirmer"]),
            repr(confirm_audit))
    h.check("Q-cond3: issuer traceable via issue audit actor",
            issue_audit["actor_id"] == st["issuer"], repr(issue_audit))
    h.check("Q-cond3: re-approver traceable via reapproval audit actor "
            "(a different act from the original approval)",
            re_audit["actor_id"] == st["template_approve_actor"]
            and re_audit["id"] != orig_audit["id"], repr(re_audit))

    # Condition 4: new issuance binds the NEW hash. The draft blocked
    # above was second-confirmed while the version was legacy (approval
    # bound the OLD hash); after reapproval it must re-confirm first.
    status, resp = fixtures.manager.call(
        "POST", h.G104 + f"/instances/{blocked_draft['id']}/issue", {})
    h.check("Q-cond4: stale (old-bound) approval cannot issue after "
            "reapproval -- re-confirmation is required",
            status != 200, repr((status, resp)))
    post(f"/instances/{blocked_draft['id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    healed = post(f"/instances/{blocked_draft['id']}/issue", {}, 200)
    h.check("Q-cond4: re-confirmed draft issues after reapproval",
            healed.get("status") == "ISSUED", repr(healed.get("status")))
    hrow = instance_row(blocked_draft["id"])
    h.check("Q-cond4: new issuance approval binds the NEW hash only",
            approval_recompute(hrow, new_hash) == hrow["approval_hash"]
            and approval_recompute(hrow, old_hash) != hrow["approval_hash"],
            hrow["approval_hash"])

    # The genuine old-stock pending draft heals the same way.
    status, resp = fixtures.manager.call(
        "POST", h.G104 + f"/instances/{st['draft_id']}/issue", {})
    h.check("Q-oldstock draft: old-bound approval cannot issue after "
            "reapproval", status != 200, repr((status, resp)))
    post(f"/instances/{st['draft_id']}/second-confirm", {}, 200,
         client=fixtures.executive)
    healed2 = post(f"/instances/{st['draft_id']}/issue", {}, 200)
    drow = instance_row(st["draft_id"])
    h.check("Q-oldstock draft: re-confirmed and issued under the NEW "
            "hash; its original old-bound approval_hash was replaced "
            "only by this new traceable confirmation act",
            healed2.get("status") == "ISSUED"
            and approval_recompute(drow, new_hash) == drow["approval_hash"]
            and drow["approval_hash"] != st["draft_approval_hash"],
            drow["approval_hash"])

    # Behavioural: the ORIGINAL issued document still delivers against
    # its original package and qualifies an explanation bound to it.
    inst = fixtures.get(f"/instances/{inst_id}")
    delivery = fixtures.hand(inst, st["party_id"])
    h.check("Q-behaviour: original document delivers against its "
            "original package after upgrade + reapproval",
            delivery.get("package_hash") == st["package_hash"],
            repr(delivery.get("package_hash")))
    materials_file, _ = h.make_stored_file(
        "stage2q-materials",
        json.dumps(inst["content_snapshot"], sort_keys=True,
                   ensure_ascii=False).encode(), "application/json")
    post("/explanations", fixtures.explain(
        inst, st["party_id"], delivery_id=delivery["id"],
        ended_at="2026-11-30T12:30:00Z",
        materials_content_hash=inst["content_hash"],
        materials_evidence_file_id=materials_file))
    ready = fixtures.get(
        f"/criteria/expl-ready?contract_id={st['contract_id']}"
        f"&at={READY_AT}")
    h.check("Q-behaviour: explanation bound to the original package "
            "delivery qualifies expl-ready",
            ready["ready"] is True, repr(ready))


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive, fixtures.finance = (
        h.demo(2), h.guest(), h.demo(3))
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    sections = []
    if mode in ("oldseed", "all"):
        sections.append(oldseed)
    if mode in ("verify", "all"):
        sections.append(verify)
    for section in sections:
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError,
                ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
