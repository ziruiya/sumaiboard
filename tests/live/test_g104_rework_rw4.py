"""G1-04 RW-4 rework counterexample suite (GPT R4 verdict RW4-M01..M05).

M01: simulated executor only via injected plugin (env-pointed module
     outside the application package); old env+DEPLOYMENT_ID substring
     gate gone; application code never reads simulated_result.
M02: manual completion counts only verification-bound events.
M05: completion time derives from the same trusted event set.
M03: required set persisted as independent immutable metadata
     (report_required_sets), set_hash bound into package_manifest;
     confirmed content_snapshot/content_hash untouched by issue.
M04: anomalous empty required set vs legal empty set; three-valued
     applicability (UNKNOWN -> fail-closed, never KeyError/500).
"""

import json as _json
import subprocess
import uuid

import g104harness as h


EXPLANATION = "EXPLANATION_INITIAL"
REPORT = "PERIODIC_REPORT"
PERIOD_START = "2026-04-01"
ANNUAL_END = "2027-03-31"
OCC1 = "2026-10-03T00:00:00Z"


def unique_key(tag):
    return f"rw4-{tag}-{uuid.uuid4().hex}"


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


def app_printenv(name):
    out = subprocess.run(
        ["docker", "exec", h.APP_CONTAINER, "printenv", name],
        capture_output=True, text=True)
    return out.stdout.strip()


def app_grep_count(pattern, path):
    out = subprocess.run(
        ["docker", "exec", h.APP_CONTAINER, "grep", "-c", pattern, path],
        capture_output=True, text=True)
    try:
        return int(out.stdout.strip() or "0")
    except ValueError:
        return -1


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


# ---------------------------------------------------------------- M01
def executor_isolation():
    # Structural: the test stack reaches the simulated executor ONLY via
    # the injected plugin module pointed to by the dedicated env var.
    plugin = app_printenv("G104_TEST_EXECUTOR_PLUGIN")
    h.check("RW4-M01 test stack injects executor via G104_TEST_EXECUTOR_PLUGIN",
            plugin.endswith("g104_test_executor.py"), f"plugin={plugin!r}")
    legacy = app_printenv("G104_TEST_EXECUTOR_ENABLED")
    h.check("RW4-M01 legacy G104_TEST_EXECUTOR_ENABLED gate is gone from the stack env",
            legacy == "", f"legacy={legacy!r}")
    n_sim = app_grep_count("simulated_result", "/app/backend/domain_g104.py")
    h.check("RW4-M01 application code never reads simulated_result",
            n_sim == 0, f"grep count={n_sim}")
    n_env = app_grep_count("G104_TEST_EXECUTOR_ENABLED", "/app/backend/domain_g104.py")
    h.check("RW4-M01 application code has no env+DEPLOYMENT_ID substring gate",
            n_env == 0, f"grep count={n_env}")

    party, contract = clone_pair("RW4-EXEC")
    instance = issue(EXPLANATION, expl_ver_id, contract, party)
    dest = {"party_id": party, "address": "住所"}

    # T06-class positive: injected executor completes via the real
    # receipt issuance path.
    s, d_hand = execute(instance, "HAND", dest)
    h.check("RW4-M01 injected executor (HAND) completes via issued receipt",
            s == 201 and d_hand.get("completed") is True, f"{s} {d_hand}")

    # Steering lives in the plugin only: a FAILED steer still derives no
    # completion (same issuance + predicate path).
    instance2 = issue(EXPLANATION, expl_ver_id, contract, party)
    if not activate_email_consent("RW4-M01", party, "2026-11-09T01:00:00Z",
                                  "2026-11-10T01:00:00Z"):
        return
    s, d_fail = execute(instance2, "EMAIL_SEND", {
        "party_id": party, "email": "rw4@example.test",
        "simulated_result": "FAILED"})
    h.check("RW4-M01 plugin-steered FAILED receipt derives no completion",
            s == 201 and d_fail.get("completed") is False
            and delivery_status(instance2)["delivered"] is False,
            f"{s} {d_fail}")


# ---------------------------------------------------------------- M02+M05
def trusted_manual_events():
    party, contract = clone_pair("RW4-MAN")
    dest = {"party_id": party, "address": "郵送先"}
    evf, _ = h.make_stored_file("rw4-manual-evidence")

    # Positive control: a verification-bound DELIVERED_BASIS completes.
    inst_c = issue(EXPLANATION, expl_ver_id, contract, party)
    s, d_c = manual(inst_c, "PAPER_MAIL", dest, [
        {"event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
         "evidence_file_id": evf},
    ], OCC1)
    if not setup_ok("RW4-M02 control register", (s, d_c), 201):
        return
    s_ver, b_ver = verify(d_c["id"], d_c["events"][0]["id"], evf)
    att_c = attempt_of(inst_c, d_c["id"])
    h.check("RW4-M02 verified DELIVERED_BASIS completes manual delivery",
            s_ver == 201 and att_c.get("legality_assessment") == "LEGAL"
            and att_c.get("completed") is True,
            f"verify={s_ver} {b_ver} att={att_c}")

    # M02 counterexample (the R4 paper example): legality is established
    # by a verified RECORD_COMPLETED, then an UNVERIFIED DELIVERED_BASIS
    # is added. The unverified event must not contribute completion.
    inst_b = issue(EXPLANATION, expl_ver_id, contract, party)
    s, d_b = manual(inst_b, "PAPER_MAIL", dest, [
        {"event_type": "RECORD_COMPLETED", "occurred_at": OCC1,
         "evidence_file_id": evf},
        {"event_type": "DELIVERED_BASIS", "occurred_at": OCC1},
    ], OCC1)
    if not setup_ok("RW4-M02 register", (s, d_b), 201):
        return
    rec_event = [e for e in d_b["events"] if e["event_type"] == "RECORD_COMPLETED"][0]
    s_ver, b_ver = verify(d_b["id"], rec_event["id"], evf)
    att_b = attempt_of(inst_b, d_b["id"])
    h.check("RW4-M02 unverified DELIVERED_BASIS cannot borrow another event's verification",
            s_ver == 201 and att_b.get("legality_assessment") == "LEGAL"
            and att_b.get("completed") is False,
            f"verify={s_ver} {b_ver} att={att_b}")

    # M05: completion time must come from the trusted set only. The
    # verified event is at OCC1 (2026-10-03); a later UNVERIFIED
    # DELIVERED_BASIS at 2026-11-25 must not move the completion time
    # past the conclusion fact_at 2026-11-01.
    explained_terms = {"owner_party_id": party, "fee": "5%"}
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from) "
          f"VALUES (1,{contract},1,'{h.sql_escape(_json.dumps(explained_terms))}','2026-01-01')")
    terms_id = int(h.sql(f"SELECT id FROM contract_terms_versions WHERE contract_id={contract}"))
    source_ref = unique_key("rw4-m05")
    snapshot = h.build_snapshot_for_baseline(manager, "STATUTORY_EXPLANATION",
                                             extra={"explained_terms": explained_terms})
    inst_a = issue(EXPLANATION, expl_ver_id, contract, party, content_snapshot=snapshot,
                   subject_refs={"amendment_ref": source_ref})
    s, d_a = manual(inst_a, "PAPER_MAIL", dest, [
        {"event_type": "DELIVERED_BASIS", "occurred_at": OCC1,
         "evidence_file_id": evf},
    ], OCC1)
    if not setup_ok("RW4-M05 register", (s, d_a), 201):
        return
    verify(d_a["id"], d_a["events"][0]["id"], evf)
    materials_file_id, _ = h.make_stored_file(
        "rw4-m05-materials",
        _json.dumps(inst_a["content_snapshot"], sort_keys=True, ensure_ascii=False).encode(),
        "application/json",
    )
    s_e, b_e = post("/explanations", {
        "instance_id": inst_a["id"], "delivery_id": d_a["id"],
        "party_id": party, "method": "IN_PERSON",
        "started_at": "2026-10-03T12:00:00Z",
        "ended_at": "2026-10-04T00:00:00Z",
        "materials_content_hash": inst_a["content_hash"],
        "materials_evidence_file_id": materials_file_id,
        "outcome": "COMPLETED", "understanding_confirmed": True,
    })
    if not setup_ok("RW4-M05 explanation", (s_e, b_e), 201):
        return
    s_app, b_app = post(f"/deliveries/{d_a['id']}/events", {
        "event_type": "DELIVERED_BASIS",
        "occurred_at": "2026-11-25T00:00:00Z",
    })
    if not setup_ok("RW4-M05 append unverified", (s_app, b_app), 201):
        return
    att_a = attempt_of(inst_a, d_a["id"])
    h.check("RW4-M05 delivery stays completed via its trusted event",
            att_a.get("completed") is True, f"att={att_a}")
    s_ce, ce = post("/conclusion-events", {
        "contract_id": contract, "event_kind": "INITIAL",
        "fact_at": "2026-11-01T05:00:00Z", "source": "MANUAL",
        "terms_version_id": terms_id, "source_ref": source_ref,
    })
    if not setup_ok("RW4-M05 conclusion event", (s_ce, ce), 201):
        return
    s_comp, comp = get(
        f"/criteria/expl-compliant?contract_id={contract}"
        f"&conclusion_event_id={ce['id']}")
    h.check("RW4-M05 completion time ignores unverified later event (branch A)",
            s_comp == 200 and comp.get("compliant") is True
            and comp.get("branch") == "A",
            f"{s_comp} {comp}")


# ---------------------------------------------------------------- M03
REPORT_BASE_ITEMS = [
    {"item_key": "management.inspection", "label": "巡回点検",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "management.cleaning", "label": "清掃確認",
     "item_kind": "IMPLEMENTATION_ITEM"},
    {"item_key": "report.period", "label": "対象期間",
     "item_kind": "DOCUMENT_ITEM"},
]
# S4A fixture alignment (Q5 / COV03-M13, propositions unchanged):
# implemented items carry a fact reference to a real ACTIVE stored
# evidence file; the NOT_IMPLEMENTED item carries its explanation.
_RW4_EV_FILE_ID, _ = h.make_stored_file("rw4-report-evidence")
RW4_EV_REF = f"stored_file:{_RW4_EV_FILE_ID}"
IMPL_FULL = [
    {"item": "management.inspection", "status": "IMPLEMENTED",
     "evidence_ref": RW4_EV_REF},
    {"item": "management.cleaning", "status": "NOT_IMPLEMENTED",
     "note": "対象設備なしのため未実施"},
]


def link_evidence(inst_id, snapshot):
    import re as _re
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


def setup_report_baseline():
    return create_baseline(REPORT_BASE_ITEMS, "RW4-REPORT")


def make_report(contract, party, impl_items):
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", extra={"implementation_items": impl_items})
    instance = h.create_and_issue_doc(
        manager, exec1, REPORT, rep_ver_id, contract, party,
        content_snapshot=snapshot,
        subject_refs={"period_start": PERIOD_START, "period_end": ANNUAL_END},
    )
    s, d = execute(instance, "HAND", {"party_id": party, "address": "手交"})
    assert s == 201 and d.get("completed") is True, (s, d)
    s_e, b_e = post("/explanations", {
        "instance_id": instance["id"], "delivery_id": d["id"],
        "party_id": party, "method": "IN_PERSON",
        # R4-H fixture correction: the explanation is placed at the
        # bound delivery's completion time (was fixed 2026-11-20,
        # before the execute-time completion -- the R4-05 temporal
        # relation, same correction as sub-batch D). Assertions
        # unchanged.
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


def required_set_persistence():
    party, contract = clone_pair("RW4-RS", start_date="'2026-04-01'")

    # Capture the confirmed (second-confirmation) content BEFORE issue:
    # issue must not rewrite it (no rw3_required_set inside the snapshot,
    # content_hash identical), while the required set is persisted as
    # independent metadata bound into package_manifest.
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT",
        extra={"implementation_items": list(IMPL_FULL)})
    s, inst = post("/instances", {
        "document_type": REPORT,
        "template_version_id": rep_ver_id,
        "management_contract_id": contract,
        "recipient_party_id": party,
        "business_root_key": unique_key("rs"),
        "applicability_mode": "FULL",
        "content_snapshot": snapshot,
        "subject_refs": {"period_start": PERIOD_START, "period_end": ANNUAL_END},
    })
    if not setup_ok("RW4-M03 create report", (s, inst), 201):
        return
    s2, _sc = post(f"/instances/{inst['id']}/second-confirm", {}, client=exec1)
    if not setup_ok("RW4-M03 second-confirm", (s2, _sc), 200):
        return
    s_d, draft = get(f"/instances/{inst['id']}")
    pre_snapshot = draft["content_snapshot"]
    pre_hash = draft["content_hash"]
    pre_approval = draft["approval_hash"]
    s_i, issued = post(f"/instances/{inst['id']}/issue", {})
    if not setup_ok("RW4-M03 issue report", (s_i, issued), 200):
        return
    link_evidence(inst["id"], snapshot)
    h.check("RW4-M03 issue does not rewrite confirmed content_snapshot/content_hash",
            issued["content_snapshot"] == pre_snapshot
            and issued["content_hash"] == pre_hash
            and "rw3_required_set" not in (issued["content_snapshot"] or {}),
            f"pre_hash={pre_hash} post_hash={issued['content_hash']}")
    manifest = issued["package_manifest"]
    row = h.sql(
        "SELECT baseline_id, baseline_version, required_items, derived_items,"
        f" set_hash FROM report_required_sets WHERE instance_id={inst['id']}")
    parts = row.split("\t") if row else []
    h.check("RW4-M03 required set persisted as independent immutable metadata",
            len(parts) == 5
            and sorted(_json.loads(parts[2])) == [
                "management.cleaning", "management.inspection"]
            and manifest.get("required_set_hash") == parts[4]
            and manifest.get("content_hash") == pre_hash
            and manifest.get("approval_hash") == pre_approval,
            f"row={row!r} manifest={manifest}")
    # Complete the report (delivery + explanation) and confirm validity
    # is judged against the persisted set.
    s, d = execute(issued, "HAND", {"party_id": party, "address": "手交"})
    assert s == 201 and d.get("completed") is True, (s, d)
    s_e, b_e = post("/explanations", {
        "instance_id": inst["id"], "delivery_id": d["id"],
        "party_id": party, "method": "IN_PERSON",
        # R4-H fixture correction: the explanation is placed at the
        # bound delivery's completion time (was fixed 2026-11-20,
        # before the execute-time completion -- the R4-05 temporal
        # relation, same correction as sub-batch D). Assertions
        # unchanged.
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED", "understanding_confirmed": True,
    })
    assert s_e == 201, (s_e, b_e)
    body = report_valid(issued)
    h.check("RW4-M03 report valid against persisted required set",
            body["valid"] is True, str(body))

    # Hash integrity: tampering with the persisted set breaks its
    # set_hash and must fail closed.
    party2, contract2 = clone_pair("RW4-RS2", start_date="'2026-04-01'")
    inst2 = make_report(contract2, party2, list(IMPL_FULL))
    body3 = report_valid(inst2)
    assert body3["valid"] is True, body3
    h.sql("UPDATE report_required_sets SET required_items='[\"management.money\"]'"
          f" WHERE instance_id={inst2['id']}")
    body4 = report_valid(inst2)
    h.check("RW4-M03 tampered persisted set fails hash integrity (Valid=false)",
            body4["valid"] is False
            and any("RW4-M03" in r or "ハッシュ" in r for r in body4["reasons"]),
            str(body4))

    # Persisted set governs: a later baseline revision adding an item
    # must not rewrite the first report's validity. (Last step of this
    # section: the extra-item baseline becomes the latest ACTIVE one.)
    create_baseline(REPORT_BASE_ITEMS + [
        {"item_key": "management.extra_rw4", "label": "追加項目",
         "item_kind": "IMPLEMENTATION_ITEM"}], "RW4-EXTRA")
    body2 = report_valid(issued)
    h.check("RW4-M03 later baseline revision does not rewrite persisted validity",
            body2["valid"] is True, str(body2))


# ---------------------------------------------------------------- M04
def try_issue_report(contract, party, impl_items=None):
    """Create + second-confirm + issue a report; return (status, body, id)."""
    extra = {} if impl_items is None else {"implementation_items": impl_items}
    snapshot = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", extra=extra)
    s, inst = post("/instances", {
        "document_type": REPORT,
        "template_version_id": rep_ver_id,
        "management_contract_id": contract,
        "recipient_party_id": party,
        "business_root_key": unique_key("m04"),
        "applicability_mode": "FULL",
        "content_snapshot": snapshot,
        "subject_refs": {"period_start": PERIOD_START, "period_end": ANNUAL_END},
    })
    if s != 201:
        return s, inst, None
    post(f"/instances/{inst['id']}/second-confirm", {}, client=exec1)
    s_i, b_i = post(f"/instances/{inst['id']}/issue", {})
    if s_i == 200:
        link_evidence(inst["id"], snapshot)
    return s_i, b_i, inst["id"]


def required_set_indeterminacy():
    flag = {"contract_field": "settlement_cutoff_day"}

    # Positive control: known non-zero flag value -> item APPLICABLE and
    # required; omitting it is invalid.
    create_baseline([
        {"item_key": "management.safety", "label": "安全確認",
         "item_kind": "IMPLEMENTATION_ITEM", "applicability": flag},
    ], "RW4-APP")
    party, contract = clone_pair("RW4-A1", start_date="'2026-04-01'")
    cutoff = int(h.sql(
        f"SELECT settlement_cutoff_day FROM management_contracts WHERE id={contract}"))
    assert cutoff != 0, cutoff
    inst = make_report(contract, party, [])
    body = report_valid(inst)
    h.check("RW4-M04 known-value APPLICABLE item is required (omission invalid)",
            body["valid"] is False
            and any("management.safety" in r for r in body["reasons"]),
            str(body))

    # Legal empty set: every IMPLEMENTATION_ITEM judged NOT_APPLICABLE
    # on a known value (flag == 0). Submission may be empty; the
    # determinations are recorded in the persisted set basis.
    create_baseline([
        {"item_key": "management.safety", "label": "安全確認",
         "item_kind": "IMPLEMENTATION_ITEM", "applicability": flag},
        {"item_key": "management.patrol", "label": "巡回",
         "item_kind": "IMPLEMENTATION_ITEM", "applicability": flag},
    ], "RW4-EMPTY")
    party, contract = clone_pair("RW4-A2", start_date="'2026-04-01'",
                                 settlement_cutoff_day="0")
    inst = make_report(contract, party, [])
    body = report_valid(inst)
    try:
        basis = h.sql(
            f"SELECT basis FROM report_required_sets WHERE instance_id={inst['id']}")
    except RuntimeError:
        basis = ""
    h.check("RW4-M04 legal empty set: empty submission is valid, basis recorded",
            body["valid"] is True and "NOT_APPLICABLE" in basis,
            f"valid={body} basis={basis!r}")

    # Anomalous empty set: baseline has NO IMPLEMENTATION_ITEM at all ->
    # no valid required set can be formed; fail closed (issue blocked,
    # or issued report explicitly invalid).
    create_baseline([
        {"item_key": "report.period", "label": "対象期間",
         "item_kind": "DOCUMENT_ITEM"},
        {"item_key": "report.note", "label": "備考",
         "item_kind": "DOCUMENT_ITEM"},
    ], "RW4-ANOM")
    party, contract = clone_pair("RW4-A3", start_date="'2026-04-01'")
    s_i, b_i, inst_id = try_issue_report(contract, party, [
        {"item": "任意項目", "status": "DONE"}])
    if client_error(s_i):
        h.check("RW4-M04 anomalous empty set fails closed at issue", True)
    elif s_i == 200 and inst_id is not None:
        # Issue went through: complete delivery + explanation so the
        # ONLY remaining validity question is the required-set check.
        s, d = execute(b_i, "HAND", {"party_id": party, "address": "手交"})
        assert s == 201 and d.get("completed") is True, (s, d)
        s_e, b_e = post("/explanations", {
            "instance_id": inst_id, "delivery_id": d["id"],
            "party_id": party, "method": "IN_PERSON",
            # R4-H fixture correction: explanation at the bound
            # delivery's completion time (was fixed 2026-11-20, before
            # the execute-time completion -- R4-05 temporal relation),
            # so the ONLY remaining validity question here is the
            # required-set check, as this case intends. Assertions
            # unchanged.
            "started_at": d["events"][0]["occurred_at"],
            "ended_at": d["events"][0]["occurred_at"],
            "outcome": "COMPLETED", "understanding_confirmed": True,
        })
        assert s_e == 201, (s_e, b_e)
        s_v, b_v = get(f"/criteria/report-valid?instance_id={inst_id}")
        h.check("RW4-M04 anomalous empty set fails closed at issue",
                s_v == 200 and b_v["valid"] is False,
                f"issue={s_i} valid={b_v}")
    else:
        h.check("RW4-M04 anomalous empty set fails closed at issue", False,
                f"issue={s_i} {b_i}")

    # UNKNOWN applicability must fail closed with a client error, never
    # a 500/KeyError and never silently treated as not-applicable.
    for tag, field in (
        ("missing field", "no_such_field_rw4"),
        ("NULL field", "termination_reason"),
        ("type-mismatched field", "start_date"),
    ):
        create_baseline([
            {"item_key": "management.mystery", "label": "不明項目",
             "item_kind": "IMPLEMENTATION_ITEM",
             "applicability": {"contract_field": field}},
        ], "RW4-UNK")
        party, contract = clone_pair("RW4-A4", start_date="'2026-04-01'")
        s_i, b_i, _id = try_issue_report(contract, party, list(IMPL_FULL))
        h.check(f"RW4-M04 UNKNOWN applicability ({tag}) fails closed, not 500",
                client_error(s_i) and s_i != 500,
                f"issue={s_i} {b_i}")


if __name__ == "__main__":
    h.guard_environment()
    exec1 = h.guest()
    manager = h.demo(2)

    expl_t = run_section("RW4 explanation template",
                         lambda: h.ensure_active_template(manager, exec1, EXPLANATION))
    rep_t = run_section("RW4 report template",
                        lambda: h.ensure_active_template(manager, exec1, REPORT))
    ev = run_section("RW4 evidence file", lambda: h.make_stored_file("rw4-evidence"))
    if ev is not None:
        ev_file, _ = ev
    if expl_t is not None:
        _, _, expl_ver_id = expl_t
        run_section("RW4-M01", executor_isolation)
        run_section("RW4-M02/M05", trusted_manual_events)
    if rep_t is not None:
        _, _, rep_ver_id = rep_t
        if run_section("RW4 report baseline", setup_report_baseline) is not None:
            run_section("RW4-M03", required_set_persistence)
            run_section("RW4-M04", required_set_indeterminacy)

    h.finish()
