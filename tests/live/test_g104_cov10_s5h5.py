"""G1-04 Stage 5 S5-H5: COV10-M01..M08 counterexample completion suite.

Closes the assertion gaps recorded in the S5 reconciliation (section 4,
COV10 rows) against the RW3/RW4 suites:

M01  two INDEPENDENT counterexamples for the report required-set
     proposition (baseline RW3 T13 fused both operations into one
     cloned counterexample whose valid=false was multiply determined):
     - M01-B: a NEW-STYLE issued report whose package declares the
       required_set_hash binding but whose persisted
       report_required_sets row is removed -> fail closed with the
       RW5-M01 binding-missing reason.
     - M01-A: a HISTORICALLY COMPATIBLE (legacy-shape) report -- the
       same fully-valid report re-shaped to the pre-v16 form (no
       persisted row AND no package binding, so validity resolves
       live) -- with every other Valid condition satisfied, then every
       ACTIVE baseline superseded -> fail closed with the
       no-ACTIVE-baseline reason. No clone is used; the two cases use
       different contracts, parties, instances, manipulations and code
       paths, and their rejection reasons are asserted distinct.
M02  independent counterexamples for the frozen destination_hash and
     delivery_id receipt bindings (baseline RW3 T04 tampered only
     package_hash / method / destination_party_id).
M03  the PASSED verification itself is proven established (response
     201 + persisted manual_delivery_verifications row read back as
     PASSED) before asserting ILLEGAL_RECORDED is never upgraded.
M04  SUCCESS / FAILED / UNKNOWN each read back the actual trusted
     receipt identity (receipt row id, delivery_id binding,
     execution_reference, executor_id, result) and the attempt event's
     receipt linkage -- not only the completed boolean.
M05  structural grep checks classify MATCH / NO_MATCH / ERROR
     distinctly; a missing object or a failed command is an ERROR
     outcome, never a PASS-shaped 0 (baseline RW4 app_grep_count
     normalised empty stdout to 0).
M06  anomalous empty required set: the rejection is pinned to the
     ISSUE gate with its exact reason, and no issuance side effects
     (file/package/doc_number/deliveries) exist afterwards.
M07  UNKNOWN applicability (missing field / NULL field / type
     mismatch): the real field state is read back from the database,
     the exact rejection reason is asserted, and a known-value
     positive control issues successfully.
M08  legal empty set: per-item basis, required/derived sets, the
     recomputed set_hash and the package binding are all verified
     item by item.

auto_link_evidence discipline: every create_and_issue_doc call in
this suite passes auto_link_evidence=False explicitly; evidence
file links are established only through the explicit link_evidence()
helper below.
"""

import hashlib
import json as _json
import re as _re
import subprocess
import uuid

import g104harness as h


EXPLANATION = "EXPLANATION_INITIAL"
REPORT = "PERIODIC_REPORT"
PERIOD_START = "2026-04-01"
ANNUAL_END = "2027-03-31"
OCC1 = "2026-10-03T00:00:00Z"
DELIVERY_AT = "2026-11-20T01:00:00Z"


def unique_key(tag):
    return f"cov10-{tag}-{uuid.uuid4().hex}"


def client_error(status):
    return 400 <= status < 500


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path):
    return manager.call("GET", f"{h.G104}{path}")


def setup_ok(name, result, expected_status):
    status, body = result
    ok = status == expected_status
    if not ok:
        h.check(f"{name} setup", False, f"expected {expected_status}, got {status}: {body}")
    return ok


def run_section(name, section):
    try:
        return section()
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError, OSError) as exc:
        h.check(f"{name} setup", False, repr(exc))
        return None


def clone_pair(tag, **overrides):
    party = h.clone_party(tag)
    contract = h.clone_contract(tag, owner_party_id=party, extra_overrides=overrides)
    return party, contract


def issue(doc_type, ver_id, contract, party, **kw):
    kw["auto_link_evidence"] = False
    return h.create_and_issue_doc(manager, exec1, doc_type, ver_id, contract, party, **kw)


def execute(instance, method, destination, **extra):
    return post("/deliveries/execute", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("execute"),
        **extra,
    })


def manual(instance, method, destination, events, occurred_at, **extra):
    return post("/deliveries/register-manual", {
        "instance_id": instance["id"],
        "method": method,
        "destination_snapshot": destination,
        "execution_idempotency_key": unique_key("manual"),
        "occurred_at": occurred_at,
        "events": events,
        **extra,
    })


def verify(delivery_id, event_id, evidence_file_id, result="PASSED", **extra):
    return post(f"/deliveries/{delivery_id}/verifications", {
        "event_id": event_id,
        "evidence_file_id": evidence_file_id,
        "verification_result": result,
        **extra,
    })


def delivery_status(instance):
    s, body = get(f"/instances/{instance['id']}/delivery-status")
    assert s == 200, (s, body)
    return body


def attempt_of(instance, delivery_id):
    st = delivery_status(instance)
    return [a for a in st["attempts"] if a["id"] == delivery_id][0]


def activate_email_consent(name, party, presented_at, obtained_at):
    created = post("/consents", {
        "party_id": party,
        "scope_type": "ALL_STATUTORY",
        "method_types": ["EMAIL_SEND"],
        "record_format": "PDF",
        "presentation_snapshot": {"version": "v1", "presented_at": presented_at, "channel": "WEB"},
        "acquisition_channel": "WEB",
        "confirmer_evidence": "本人確認済",
        "evidence_file_id": ev_file,
        "consent_obtained_at": obtained_at,
    })
    if not setup_ok(f"{name} create consent", created, 201):
        return False
    active = post(f"/consents/{created[1]['id']}/activate", {}, client=exec1)
    if not setup_ok(f"{name} activate consent", active, 200):
        return False
    return active[1].get("status") == "ACTIVE"


def receipt_row(delivery_id):
    row = h.sql(
        "SELECT id, delivery_id, result, execution_reference, executor_id"
        f" FROM delivery_execution_receipts WHERE delivery_id={delivery_id}")
    parts = row.split("\t") if row else []
    if len(parts) != 5:
        return None
    return {"id": int(parts[0]), "delivery_id": int(parts[1]),
            "result": parts[2], "execution_reference": parts[3],
            "executor_id": parts[4]}


# ------------------------------------------------------------ report helpers
REPORT_BASE_ITEMS = [
    {"item_key": "management.inspection", "label": "巡回点検",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "management.cleaning", "label": "清掃確認",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "report.period", "label": "対象期間",
     "item_kind": "DOCUMENT_ITEM"},
]
_RPT_EV_FILE_ID, _ = h.make_stored_file("cov10-report-evidence")
RPT_EV_REF = f"stored_file:{_RPT_EV_FILE_ID}"
IMPL_FULL = [
    {"item": "management.inspection", "status": "IMPLEMENTED",
     "evidence_ref": RPT_EV_REF},
    {"item": "management.cleaning", "status": "NOT_IMPLEMENTED",
     "note": "対象設備なしのため未実施"},
]


def link_evidence(inst_id, snapshot):
    items = (snapshot or {}).get("implementation_items")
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
                fids.update(int(x) for x in _re.findall(r"stored_file:(\d+)", v))
    issued_at = h.sql(
        f"SELECT issued_at FROM document_instances WHERE id={inst_id}")
    for fid in sorted(fids):
        if not h.sql(f"SELECT id FROM stored_files WHERE id={fid}"):
            continue
        h.sql(
            "INSERT INTO file_links (tenant_id, file_id, entity_type, "
            "entity_id, link_role, visibility_class, linked_by, "
            "created_by, updated_by, created_at, updated_at) "
            f"VALUES (1, {fid}, 'DOCUMENT_INSTANCE', {inst_id}, "
            f"'EVIDENCE', 'INTERNAL', 4, 4, 4, '{issued_at}', '{issued_at}') "
            "ON DUPLICATE KEY UPDATE id=id")


def create_baseline(items, ref_tag):
    ver_num = h.next_baseline_version("STATUTORY_REPORT")
    s, base = post("/baselines", {
        "legal_class": "STATUTORY_REPORT",
        "law_source_ref": f"{ref_tag}-v{ver_num}"[:32],
        "items": items,
        "version": ver_num,
        "effective_from": "2026-01-01",
    })
    assert s == 201, (s, base)
    s2, _ = post(f"/baselines/{base['id']}/confirm", {}, client=exec1)
    assert s2 == 200, s2
    return base["id"]


def make_report(contract, party, impl_items):
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", extra={"implementation_items": impl_items})
    instance = issue(REPORT, rep_ver_id, contract, party,
                     content_snapshot=snapshot,
                     subject_refs={"period_start": PERIOD_START,
                                   "period_end": ANNUAL_END})
    link_evidence(instance["id"], snapshot)
    s, d = execute(instance, "HAND", {"party_id": party, "address": "手交"})
    assert s == 201 and d.get("completed") is True, (s, d)
    s_e, b_e = post("/explanations", {
        "instance_id": instance["id"], "delivery_id": d["id"],
        "party_id": party, "method": "IN_PERSON",
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED", "understanding_confirmed": True,
    })
    assert s_e == 201, (s_e, b_e)
    return instance


def report_valid(instance):
    s, body = get(f"/criteria/report-valid?instance_id={instance['id']}")
    assert s == 200, (s, body)
    return body


def try_issue_report(contract, party, impl_items=None):
    """Create + second-confirm + issue; return (issue_status, body, inst_id, create_status, confirm_status)."""
    extra = {} if impl_items is None else {"implementation_items": impl_items}
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", extra=extra)
    s, inst = post("/instances", {
        "document_type": REPORT,
        "template_version_id": rep_ver_id,
        "management_contract_id": contract,
        "recipient_party_id": party,
        "business_root_key": unique_key("try"),
        "applicability_mode": "FULL",
        "content_snapshot": snapshot,
        "subject_refs": {"period_start": PERIOD_START, "period_end": ANNUAL_END},
    })
    if s != 201:
        return s, inst, None, s, None
    s2, _sc = post(f"/instances/{inst['id']}/second-confirm", {}, client=exec1)
    s_i, b_i = post(f"/instances/{inst['id']}/issue", {})
    if s_i == 200:
        link_evidence(inst["id"], snapshot)
    return s_i, b_i, inst["id"], s, s2


# ---------------------------------------------------------------- M02
def receipt_bindings():
    # M02_DESTINATION_HASH_TAMPER: the frozen destination_hash binding
    # gets its own counterexample (RW3 T04 never touched this field).
    party, contract = clone_pair("C10-M02A")
    inst = issue(EXPLANATION, expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "住所"}
    s, d = execute(inst, "HAND", dest)
    if not setup_ok("COV10-M02 destination_hash execute", (s, d), 201):
        return
    assert d.get("completed") is True, d
    rcpt = receipt_row(d["id"])
    assert rcpt is not None and rcpt["result"] == "SUCCESS", rcpt
    orig_hash = h.sql(
        "SELECT destination_hash FROM delivery_execution_receipts"
        f" WHERE delivery_id={d['id']}")
    assert orig_hash and orig_hash != "0" * 64, orig_hash
    h.sql("UPDATE delivery_execution_receipts SET destination_hash=REPEAT('0',64)"
          f" WHERE delivery_id={d['id']}")
    st = delivery_status(inst)
    att = [a for a in st["attempts"] if a["id"] == d["id"]][0]
    h.check("COV10-M02 receipt with tampered destination_hash does not complete",
            att.get("completed") is False and st["delivered"] is False,
            f"att_completed={att.get('completed')} delivered={st['delivered']}")

    # M02_DELIVERY_ID_REBIND: the receipt->delivery binding itself.
    # Two independently completed deliveries; re-pointing the first
    # delivery's completion event at the SECOND delivery's receipt
    # must revoke the first delivery's completion, because the
    # receipt's delivery_id binds it to the other delivery.
    party2, contract2 = clone_pair("C10-M02B")
    dest2 = {"party_id": party2, "address": "住所"}
    inst_a = issue(EXPLANATION, expl_ver_id, contract2, party2)
    inst_b = issue(EXPLANATION, expl_ver_id, contract2, party2)
    s, d_a = execute(inst_a, "HAND", dest2)
    s2, d_b = execute(inst_b, "HAND", dest2)
    if not (setup_ok("COV10-M02 rebind execute A", (s, d_a), 201)
            and setup_ok("COV10-M02 rebind execute B", (s2, d_b), 201)):
        return
    assert d_a.get("completed") is True and d_b.get("completed") is True, (d_a, d_b)
    rcpt_b = receipt_row(d_b["id"])
    assert rcpt_b is not None, rcpt_b
    h.sql(f"UPDATE delivery_events SET receipt_id={rcpt_b['id']}"
          f" WHERE delivery_id={d_a['id']} AND receipt_id IS NOT NULL")
    st_a = delivery_status(inst_a)
    att_a = [a for a in st_a["attempts"] if a["id"] == d_a["id"]][0]
    h.check("COV10-M02 event re-pointed at another delivery's receipt does not complete",
            att_a.get("completed") is False and st_a["delivered"] is False,
            f"att_completed={att_a.get('completed')} delivered={st_a['delivered']}")
    # The donor delivery is untouched by the rebind.
    st_b = delivery_status(inst_b)
    h.check("COV10-M02 donor delivery completion is unaffected by the rebind",
            st_b["delivered"] is True, f"delivered={st_b['delivered']}")


# ---------------------------------------------------------------- M03
def illegal_not_upgraded():
    # M03_VERIFY_PASSED_READBACK: first PROVE the later verification
    # itself was established (HTTP 201 + persisted PASSED row), then
    # assert the illegal fact is not upgraded by it.
    party, contract = clone_pair("C10-M03")
    inst = issue(EXPLANATION, expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "郵送先"}
    evf, _ = h.make_stored_file("cov10-m03-evidence")
    s, d_ill = manual(inst, "PAPER_MAIL", dest, [
        {"event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
         "evidence_file_id": evf},
    ], OCC1, legality_assessment="ILLEGAL_RECORDED")
    if not setup_ok("COV10-M03 register illegal", (s, d_ill), 201):
        return
    event_id = d_ill["events"][0]["id"]
    s_ver, b_ver = verify(d_ill["id"], event_id, evf)
    persisted = h.sql(
        "SELECT verification_result FROM manual_delivery_verifications"
        f" WHERE delivery_id={d_ill['id']} AND event_id={event_id}")
    h.check("COV10-M03 subsequent PASSED verification is itself established",
            s_ver == 201 and persisted == "PASSED",
            f"verify={s_ver} {b_ver} persisted={persisted!r}")
    st = delivery_status(inst)
    att = [a for a in st["attempts"] if a["id"] == d_ill["id"]][0]
    h.check("COV10-M03 ILLEGAL_RECORDED is not upgraded by an established PASSED verification",
            att.get("legality_assessment") == "ILLEGAL_RECORDED"
            and att.get("completed") is False and st["delivered"] is False,
            f"att={att}")


# ---------------------------------------------------------------- M04
def receipt_identity_readback():
    # M04_RECEIPT_IDENTITY: for each executor result, read back the
    # trusted receipt identity and the attempt's event linkage.
    party, contract = clone_pair("C10-M04")
    if not activate_email_consent("COV10-M04", party, "2026-11-09T01:00:00Z",
                                  "2026-11-10T01:00:00Z"):
        return
    for result, expect_completed in (("SUCCESS", True), ("FAILED", False),
                                     ("UNKNOWN", False)):
        inst = issue(EXPLANATION, expl_ver_id, contract, party)
        dest = {"party_id": party, "email": f"m04-{result.lower()}@example.test"}
        if result != "SUCCESS":
            dest["simulated_result"] = result
        s, d = execute(inst, "EMAIL_SEND", dest)
        if not setup_ok(f"COV10-M04 execute {result}", (s, d), 201):
            return
        rcpt = receipt_row(d["id"])
        att = attempt_of(inst, d["id"])
        ev_receipt_ids = [e.get("receipt_id") for e in att.get("events", [])
                          if e.get("receipt_id") is not None]
        h.check(f"COV10-M04 {result} receipt identity read back and bound to the attempt",
                rcpt is not None
                and rcpt["result"] == result
                and rcpt["delivery_id"] == d["id"]
                and bool(rcpt["execution_reference"])
                and bool(rcpt["executor_id"])
                and ev_receipt_ids == [rcpt["id"]]
                and att.get("completed") is expect_completed
                and d.get("completed") is expect_completed,
                f"receipt={rcpt} events_receipt={ev_receipt_ids} att_completed={att.get('completed')}")


# ---------------------------------------------------------------- M01
def required_set_counterexamples():
    # --- M01-B first (needs an ACTIVE baseline): new-style binding
    # declared in the package, persisted row removed.
    party_b, contract_b = clone_pair("C10-M01B", start_date="'2026-04-01'")
    inst_b = make_report(contract_b, party_b, list(IMPL_FULL))
    body_b0 = report_valid(inst_b)
    assert body_b0["valid"] is True, body_b0
    row_b = h.sql(
        "SELECT set_hash FROM report_required_sets"
        f" WHERE instance_id={inst_b['id']}")
    s_g, stored_b = get(f"/instances/{inst_b['id']}")
    bound_b = (stored_b.get("package_manifest") or {}).get("required_set_hash")
    assert row_b and bound_b == row_b, (row_b, bound_b)
    h.sql(f"DELETE FROM report_required_sets WHERE instance_id={inst_b['id']}")
    body_b = report_valid(inst_b)
    reason_b = " / ".join(body_b.get("reasons") or [])
    h.check("COV10-M01-B new-style report with declared binding but missing persisted set fails closed",  # M01B_BOUND_SET_ROW_MISSING
            body_b["valid"] is False
            and "required_set_hash が記録されているにもかかわらず" in reason_b
            and "RW5-M01" in reason_b,
            f"valid={body_b['valid']} reasons={reason_b}")

    # --- M01-A: historically compatible legacy shape. A DIFFERENT
    # contract/party/instance, fully valid on the new-style path
    # first; then re-shaped to the pre-v16 legacy form (persisted row
    # removed AND package binding removed) so validity resolves live;
    # still valid while a baseline is ACTIVE (proves every other
    # Valid condition holds); then every ACTIVE baseline is
    # superseded and validity must fail closed on the missing
    # baseline alone.
    party_a, contract_a = clone_pair("C10-M01A", start_date="'2026-04-01'")
    inst_a = make_report(contract_a, party_a, list(IMPL_FULL))
    body_a0 = report_valid(inst_a)
    assert body_a0["valid"] is True, body_a0
    s_g, stored_a = get(f"/instances/{inst_a['id']}")
    manifest_a = dict(stored_a.get("package_manifest") or {})
    assert manifest_a.pop("required_set_hash", None), manifest_a
    # A genuine pre-v16 legacy issuance carries a package whose hash
    # was computed over a manifest that NEVER had the binding: the
    # package_hash chain (instance / delivery / receipt) must be
    # re-derived consistently, exactly as that issuance would have
    # produced it. (Editing the manifest alone would instead forge a
    # tampered package -- _explanation_materials_valid binds
    # canonical_sha256(manifest) == package_hash -- which is a
    # different proposition from historical compatibility.)
    legacy_pkg_hash = hashlib.sha256(
        _json.dumps(manifest_a, ensure_ascii=False, sort_keys=True,
                    default=str).encode("utf-8")).hexdigest()
    h.sql("UPDATE document_instances SET package_manifest='"
          + h.sql_escape(_json.dumps(manifest_a, ensure_ascii=False,
                                      sort_keys=True, default=str))
          + f"', package_hash='{legacy_pkg_hash}' WHERE id={inst_a['id']}")
    h.sql(f"UPDATE document_deliveries SET package_hash='{legacy_pkg_hash}'"
          f" WHERE instance_id={inst_a['id']}")
    h.sql("UPDATE delivery_execution_receipts SET package_hash='"
          + legacy_pkg_hash
          + "' WHERE delivery_id IN (SELECT id FROM document_deliveries"
          f" WHERE instance_id={inst_a['id']})")
    # The explanation record's stamped materials package hash is part
    # of the same issuance chain: a legacy issuance would have stamped
    # the legacy package hash there too (_bound_delivery_for_explanation
    # binds record.materials_package_hash == delivery.package_hash).
    h.sql(f"UPDATE explanation_records SET materials_package_hash='{legacy_pkg_hash}'"
          f" WHERE instance_id={inst_a['id']}")
    h.sql(f"DELETE FROM report_required_sets WHERE instance_id={inst_a['id']}")
    body_a1 = report_valid(inst_a)
    h.check("COV10-M01-A legacy-shape report stays valid while an ACTIVE baseline exists (other conditions proven)",
            body_a1["valid"] is True, f"valid={body_a1}")
    s_rows, rows = get("/baselines?legal_class=STATUTORY_REPORT&status=ACTIVE")
    assert s_rows == 200 and rows, (s_rows, rows)
    for row in rows:
        post(f"/baselines/{row['id']}/supersede", {})
    body_a2 = report_valid(inst_a)
    reason_a = " / ".join(body_a2.get("reasons") or [])
    h.check("COV10-M01-A legacy report with no ACTIVE baseline fails closed",  # M01A_NO_ACTIVE_BASELINE
            body_a2["valid"] is False
            and "有効な法定基準（ACTIVE）が存在しない" in reason_a
            and "RW3-M04" in reason_a,
            f"valid={body_a2['valid']} reasons={reason_a}")
    h.check("COV10-M01 the two counterexamples reject for distinct reasons",
            reason_a != reason_b and "RW5-M01" not in reason_a
            and "有効な法定基準（ACTIVE）が存在しない" not in reason_b,
            f"A={reason_a} B={reason_b}")
    # Restore an ACTIVE baseline for the sections that follow, and
    # refresh the report template: the supersede-all above also
    # superseded the baseline the current template version references
    # (DC-14 would block every later issue), so a new template version
    # bound to the restored baseline is required.
    create_baseline(REPORT_BASE_ITEMS, "C10-RESTORE")
    global rep_ver_id
    _t = h.ensure_active_template(manager, exec1, REPORT)
    rep_ver_id = _t[2]


# ---------------------------------------------------------------- M05
def grep_count_strict(pattern, path):
    """Strict structural grep: returns the count on a completed grep
    (exit 0 = matches, exit 1 = no lines matched). Any other outcome
    (missing object, docker/exec failure, unparsable output) raises --
    it can never be normalised into a PASS-shaped 0."""
    out = subprocess.run(
        ["docker", "exec", h.APP_CONTAINER, "grep", "-c", pattern, path],
        capture_output=True, text=True, timeout=h.DOCKER_TIMEOUT)
    if out.returncode == 0:
        return int(out.stdout.strip())
    if out.returncode == 1:
        return 0
    raise RuntimeError(
        f"grep failed rc={out.returncode}: {out.stderr.strip()[:200]}")


def grep_classify(pattern, path):
    try:
        n = grep_count_strict(pattern, path)
    except (RuntimeError, ValueError, subprocess.TimeoutExpired):
        return "ERROR"
    return "MATCH" if n > 0 else "NO_MATCH"


def structural_grep_classification():
    # M05_STRICT_GREP
    target = "/app/backend/domain_g104.py"
    h.check("COV10-M05 structural check classifies a real match as MATCH",
            grep_classify("delivery_execution_receipts", target) == "MATCH",
            f"class={grep_classify('delivery_execution_receipts', target)}")
    h.check("COV10-M05 structural check classifies a real non-match as NO_MATCH",
            grep_classify("simulated_result", target) == "NO_MATCH",
            f"class={grep_classify('simulated_result', target)}")
    missing = grep_classify("anything", "/app/backend/no_such_file_cov10.py")
    h.check("COV10-M05 missing check object is ERROR, never a PASS-shaped NO_MATCH",
            missing == "ERROR", f"class={missing}")
    h.check("COV10-M05 the three outcomes are pairwise distinct",
            len({grep_classify("delivery_execution_receipts", target),
                 grep_classify("simulated_result", target), missing}) == 3, "")


# ---------------------------------------------------------------- M06
def anomalous_empty_set():
    # M06_ISSUE_GATE_REASON: baseline with NO IMPLEMENTATION_ITEM.
    # Every other issuance precondition is satisfied (create 201,
    # second-confirm 200); the rejection must land exactly at the
    # ISSUE gate, carry the anomalous-empty-set reason, and leave no
    # issuance side effects.
    create_baseline([
        {"item_key": "report.period", "label": "対象期間",
         "item_kind": "DOCUMENT_ITEM"},
        {"item_key": "report.note", "label": "備考",
         "item_kind": "DOCUMENT_ITEM"},
    ], "C10-ANOM")
    party, contract = clone_pair("C10-M06", start_date="'2026-04-01'")
    s_i, b_i, inst_id, s_create, s_conf = try_issue_report(
        contract, party, [{"item": "任意項目", "status": "DONE"}])
    assert s_create == 201 and s_conf == 200, (s_create, s_conf)
    detail = str(b_i.get("detail") if isinstance(b_i, dict) else b_i)
    h.check("COV10-M06 anomalous empty set is rejected at the ISSUE gate with its exact reason",
            client_error(s_i)
            and "IMPLEMENTATION_ITEM）が存在しない" in detail
            and "RW4-M04" in detail,
            f"issue={s_i} detail={detail}")
    s_g, stored = get(f"/instances/{inst_id}")
    n_deliveries = h.sql(
        "SELECT COUNT(*) FROM document_deliveries"
        f" WHERE instance_id={inst_id}")
    h.check("COV10-M06 rejected issue leaves no issuance side effects",
            s_g == 200 and stored.get("status") == "DRAFT"
            and not stored.get("file_id") and not stored.get("doc_number")
            and not stored.get("package_hash")
            and n_deliveries == "0",
            f"stored={stored.get('status')}/{stored.get('file_id')}/"
            f"{stored.get('doc_number')} deliveries={n_deliveries}")


# ---------------------------------------------------------------- M07
def unknown_applicability():
    # M07_UNKNOWN_REASON: three UNKNOWN shapes, each with its real
    # field state read back from the database first, then the exact
    # rejection reason at the ISSUE gate; plus a known-value control.
    cases = []
    n_cols = h.sql(
        "SELECT COUNT(*) FROM information_schema.columns"
        " WHERE table_schema=DATABASE() AND table_name='management_contracts'"
        " AND column_name='no_such_field_cov10'")
    cases.append(("missing field", "no_such_field_cov10", n_cols == "0",
                  f"column count={n_cols}"))
    party_n, contract_n = clone_pair("C10-M07N", start_date="'2026-04-01'")
    null_state = h.sql(
        "SELECT termination_reason IS NULL FROM management_contracts"
        f" WHERE id={contract_n}")
    cases.append(("NULL field", "termination_reason", null_state == "1",
                  f"termination_reason IS NULL -> {null_state}"))
    dtype = h.sql(
        "SELECT data_type FROM information_schema.columns"
        " WHERE table_schema=DATABASE() AND table_name='management_contracts'"
        " AND column_name='start_date'")
    cases.append(("type-mismatched field", "start_date", dtype == "date",
                  f"start_date data_type={dtype}"))

    for tag, field, state_ok, state_detail in cases:
        h.check(f"COV10-M07 field state for UNKNOWN case ({tag}) is as constructed",
                state_ok, state_detail)
        create_baseline([
            {"item_key": "management.mystery", "label": "不明項目",
             "item_kind": "IMPLEMENTATION_ITEM",
             "applicability": {"contract_field": field}},
        ], "C10-UNK")
        party, contract = clone_pair("C10-M07", start_date="'2026-04-01'")
        s_i, b_i, inst_id, s_create, s_conf = try_issue_report(
            contract, party, list(IMPL_FULL))
        detail = str(b_i.get("detail") if isinstance(b_i, dict) else b_i)
        s_g, stored = get(f"/instances/{inst_id}") if inst_id else (None, {})
        h.check(f"COV10-M07 UNKNOWN applicability ({tag}) rejected with exact reason, not 500",
                s_create == 201 and s_conf == 200
                and client_error(s_i) and s_i != 500
                and "適用性 UNKNOWN" in detail and "RW4-M04" in detail
                and stored.get("status") == "DRAFT",
                f"create={s_create} confirm={s_conf} issue={s_i} detail={detail}")

    # Positive control: a known flag value on the same construction
    # issues successfully (the UNKNOWN rejections are not a blanket
    # failure of the applicability path).
    create_baseline([
        {"item_key": "management.safety", "label": "安全確認",
         "item_kind": "IMPLEMENTATION_ITEM",
         "applicability": {"contract_field": "settlement_cutoff_day"}},
    ], "C10-KNOWN")
    party, contract = clone_pair("C10-M07K", start_date="'2026-04-01'")
    cutoff = int(h.sql(
        f"SELECT settlement_cutoff_day FROM management_contracts WHERE id={contract}"))
    s_i, b_i, _id, _c, _f = try_issue_report(contract, party, [
        {"item": "management.safety", "status": "IMPLEMENTED",
         "evidence_ref": RPT_EV_REF}])
    h.check("COV10-M07 known-value applicability positive control issues",
            cutoff != 0 and s_i == 200, f"cutoff={cutoff} issue={s_i} {b_i}")


# ---------------------------------------------------------------- M08
def legal_empty_set_full():
    # M08_EMPTY_SET_HASH: legal empty set verified item by item --
    # basis determinations, required/derived sets, recomputed set_hash
    # and the package binding.
    flag = {"contract_field": "settlement_cutoff_day"}
    create_baseline([
        {"item_key": "management.safety", "label": "安全確認",
         "item_kind": "IMPLEMENTATION_ITEM", "applicability": flag},
        {"item_key": "management.patrol", "label": "巡回",
         "item_kind": "IMPLEMENTATION_ITEM", "applicability": flag},
    ], "C10-EMPTY")
    party, contract = clone_pair("C10-M08", start_date="'2026-04-01'",
                                 settlement_cutoff_day="0")
    inst = make_report(contract, party, [])
    body = report_valid(inst)
    row = h.sql(
        "SELECT baseline_id, baseline_version, required_items, derived_items,"
        f" basis, set_hash FROM report_required_sets WHERE instance_id={inst['id']}")
    parts = row.split("\t") if row else []
    ok_row = len(parts) == 6
    basis = _json.loads(parts[4]) if ok_row else {}
    recomputed = None
    if ok_row:
        # Independent recomputation of the backend's _required_set_hash
        # (canonical_json = json.dumps(ensure_ascii=False,
        # sort_keys=True, default=str); sha256 over that payload).
        payload = {"instance_id": int(inst["id"]),
                   "baseline_id": int(parts[0]),
                   "baseline_version": int(parts[1]),
                   "required": [], "derived": [], "basis": basis}
        recomputed = hashlib.sha256(
            _json.dumps(payload, ensure_ascii=False, sort_keys=True,
                        default=str).encode("utf-8")).hexdigest()
    s_g, stored = get(f"/instances/{inst['id']}")
    bound = (stored.get("package_manifest") or {}).get("required_set_hash")
    h.check("COV10-M08 legal empty set: basis records NOT_APPLICABLE per item, sets are empty",
            ok_row and _json.loads(parts[2]) == [] and _json.loads(parts[3]) == []
            and basis == {"management.safety": "NOT_APPLICABLE",
                          "management.patrol": "NOT_APPLICABLE"},
            f"row={row!r}")
    h.check("COV10-M08 legal empty set: recomputed set_hash equals persisted set_hash and package binding",
            recomputed is not None and recomputed == parts[5] and bound == parts[5],
            f"recomputed={recomputed} persisted={parts[5] if ok_row else None} bound={bound}")
    h.check("COV10-M08 legal empty set: empty submission is valid",
            body["valid"] is True, f"valid={body}")


def clean_malformed_baselines():
    for legal_class in ("STATUTORY_EXPLANATION", "STATUTORY_CONCLUSION",
                        "STATUTORY_REPORT", "FINANCIAL_STATEMENT"):
        s, rows = get(f"/baselines?legal_class={legal_class}&status=ACTIVE")
        assert s == 200, (s, rows)
        for row in rows:
            items = row.get("items") or []
            if not items or any(not isinstance(it, dict) or not it.get("item_key")
                                for it in items):
                post(f"/baselines/{row['id']}/supersede", {})


if __name__ == "__main__":
    h.guard_environment()
    exec1 = h.guest()
    manager = h.demo(2)
    clean_malformed_baselines()

    expl_t = run_section("COV10 explanation template",
                         lambda: h.ensure_active_template(manager, exec1, EXPLANATION))
    rep_t = run_section("COV10 report template",
                        lambda: h.ensure_active_template(manager, exec1, REPORT))
    ev = run_section("COV10 evidence file", lambda: h.make_stored_file("cov10-evidence"))
    if ev is not None:
        ev_file, _ = ev
    if expl_t is not None:
        _, _, expl_ver_id = expl_t
        run_section("COV10-M02", receipt_bindings)
        run_section("COV10-M03", illegal_not_upgraded)
        run_section("COV10-M04", receipt_identity_readback)
    run_section("COV10-M05", structural_grep_classification)
    if rep_t is not None:
        _, _, rep_ver_id = rep_t
        if run_section("COV10 report baseline",
                       lambda: create_baseline(REPORT_BASE_ITEMS, "C10-BASE")) is not None:
            run_section("COV10-M01", required_set_counterexamples)
            run_section("COV10-M06", anomalous_empty_set)
            run_section("COV10-M07", unknown_applicability)
            run_section("COV10-M08", legal_empty_set_full)

    h.finish()
