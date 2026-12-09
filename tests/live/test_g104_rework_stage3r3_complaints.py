"""G1-04 RW-6 Stage 3 R3 C-cluster: S3-R2-05 (old-path final projection
+ legacy migration precondition), S3-R2-06 (correction current
projection / correction lineage / unified report consumption / impact
completeness + per-operation retry identity), S3-R2-07 (UNKNOWN
occurrence link basis / common lock / unknown original basis),
S3-R2-08 (rejection-audit object identity + per-scenario assertions),
COV06-M02 supplementary evidence (old detail vs new consumption).

Counterexamples are taken from the R2 signoff reply (2026-12-08):
- future REOPENED + earlier RESOLVED via the old path;
- A->B subsequent change, then correction of the initial segment A->C:
  the CURRENT authoritative attribution must stay B;
- correction of a July CONTACT in November must impact the July
  issued report;
- attribution-correction impact check set must include the old
  attribution A;
- UNKNOWN occurrence must not satisfy every assignment period.
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()     # executive
manager = h.demo(2)   # manager (user id 2)
finance = h.demo(3)   # hq_finance (user id 3)
G = h.G104
tag = uuid.uuid4().hex[:6]

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")

pA = h.clone_party("R3CA")
cA = h.clone_contract("R3CA", owner_party_id=pA)
pB = h.clone_party("R3CB")
cB = h.clone_contract("R3CB", owner_party_id=pB)
pC = h.clone_party("R3CC")
cC = h.clone_contract("R3CC", owner_party_id=pC)

MAY = ("2026-05-01", "2026-05-31")
JUL = ("2026-07-01", "2026-07-31")
NOV = ("2026-11-01", "2026-11-30")


def make_complaint(received_at, desc, building=1):
    s, b = manager.call("POST", "/api/rental/complaints", {
        "building_id": building, "category": "NOISE", "urgency": "NORMAL",
        "description": desc, "assigned_user_id": 2,
        "received_at": received_at,
    })
    assert s == 201, (s, b)
    return b["id"]


def detail(cid, client=manager):
    s, b = client.call("GET", f"/api/rental/complaints/{cid}")
    assert s == 200, (s, b)
    return b


def actions_of(cid):
    s, b = manager.call("GET", f"{G}/complaints/{cid}/actions")
    assert s == 200, (s, b)
    return b


def append_action(cid, payload, client=manager):
    return client.call("POST", f"{G}/complaints/{cid}/actions", payload)


def classify(cid, client=manager, **kw):
    payload = {"statutory_class": "STATUTORY_TENANT",
               "classification_note": "R3C判定"}
    payload.update(kw)
    return client.call("POST", f"{G}/complaints/{cid}/classify", payload)


def old_transition(cid, action, client=manager, extra=None):
    row = detail(cid, client)
    payload = {"version": row["version"]}
    if extra:
        payload.update(extra)
    return client.call("POST", f"/api/rental/complaints/{cid}/{action}", payload)


def report_set(contract, period):
    s, b = manager.call(
        "GET", f"{G}/complaints/report-set?contract_id={contract}"
               f"&period_start={period[0]}&period_end={period[1]}")
    assert s == 200, (s, b)
    return b


def pop_ids(rs):
    return {r["id"] for r in rs["population"]}


def get_impacts(cid):
    s, b = manager.call("GET", f"{G}/complaints/{cid}/report-impacts")
    assert s == 200, (s, b)
    return b["impacts"]


def issue_report(contract, party, period):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title="R3C report",
        extra={"implementation_items": [
            {"item": "item1", "status": "DONE"},
            {"item": "item2", "status": "DONE"},
            {"item": "item3", "status": "DONE"},
        ]})
    return h.create_and_issue_doc(
        manager, exec1, "PERIODIC_REPORT", rep_ver_id, contract, party,
        content_snapshot=snap,
        subject_refs={"period_start": period[0], "period_end": period[1]})



def link(cid, payload, client=manager):
    return client.call("POST", f"{G}/complaints/{cid}/case-links", payload)


# ===========================================================================
# S3-R2-05 (1): old path final projection is decided by the single
# derivation core -- future REOPENED + earlier RESOLVED via old path.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-05a-{tag}")
s, b = append_action(c, {"action_type": "REOPENED",
                         "occurred_at": "2026-12-20T00:00:00Z",
                         "summary": "将来日付の再開事実"})
assert s == 201, (s, b)
s, b = old_transition(c, "start")
assert s == 200, (s, b)
s, b = old_transition(c, "resolve", extra={"resolution_summary": "旧画面解決"})
h.check("R3C-05 old resolve accepted as a fact append", s == 200, f"{s} {b}")
a = actions_of(c)
d = detail(c)
h.check("R3C-05 derived status is OPEN (future REOPENED governs)",
        a["derived_status"] == "OPEN", f"{a['derived_status']}")
h.check("R3C-05 old-path projection follows the core: NOT RESOLVED",
        d["status"] != "RESOLVED", f"status={d['status']}")
h.check("R3C-05 old-path resolved_at projection matches the core (None)",
        d["resolved_at"] is None, f"resolved_at={d['resolved_at']}")

# Convert-to-work-order path: INVESTIGATION fact first, then projection.
c = make_complaint("2026-05-10T01:00:00Z", f"R3C-05b-{tag}")
row = detail(c)
s, b = manager.call("POST", f"/api/rental/complaints/{c}/create-work-order",
                    {"version": row["version"]})
h.check("R3C-05 convert creates the work order", s == 201, f"{s} {b}")
a = actions_of(c)
d = detail(c)
h.check("R3C-05 convert appends the INVESTIGATION fact and projects "
        "IN_PROGRESS from the derived (OPEN) state",
        any(x["action_type"] == "INVESTIGATION" for x in a["actions"])
        and a["derived_status"] == "OPEN" and d["status"] == "IN_PROGRESS",
        f"actions={[x['action_type'] for x in a['actions']]} status={d['status']}")

# ===========================================================================
# S3-R2-05 (2): legacy rows WITHOUT any migrate-actions call must be
# consumed safely (read-time derivation fallback / lazy migration).
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-05c-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
# Simulate a pre-migration legacy row: resolved in the old columns,
# no action facts at all, and migrate-actions is NEVER called.
h.sql(f"DELETE FROM complaint_actions WHERE complaint_id={c}")
h.sql("UPDATE complaints SET status='RESOLVED', "
      "resolved_at='2026-05-20 00:00:00', "
      f"resolution_summary='旧解決' WHERE id={c}")
a = actions_of(c)
h.check("R3C-05 legacy row without migration: derived status RESOLVED "
        "from the legacy facts (not OPEN-by-default)",
        a["derived_status"] == "RESOLVED", f"{a['derived_status']}")
h.check("R3C-05 legacy row without migration: derived resolved_at is "
        "the real legacy resolved time",
        (a["derived_resolved_at"] or "").startswith("2026-05-20"),
        f"{a['derived_resolved_at']}")
rs = report_set(cA, MAY)
h.check("R3C-05 legacy row without migration: report-set May treats it "
        "as resolved in period",
        c in {r["id"] for r in rs["resolved_in_period"]},
        f"resolved_in_period={[r['id'] for r in rs['resolved_in_period']]}")

# ===========================================================================
# S3-R2-06 (1): correction of the initial segment must NOT rewrite the
# CURRENT projection: A -> B (subsequent), correct initial A -> C.
# Current authoritative attribution stays B everywhere.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-06a-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(c, management_contract_id=cB,
                change_kind="SUBSEQUENT_CHANGE",
                classification_note="R3C後続変更B")
assert s == 200, (s, b)
s, b = classify(c, management_contract_id=cC,
                change_kind="ERROR_CORRECTION", corrects_history_index=0,
                classification_note="R3C初期帰属訂正C")
h.check("R3C-06 correction of initial segment accepted", s == 200, f"{s} {b}")
h.check("R3C-06 classify response CURRENT contract is B (as-of end), "
        "not the corrected initial C",
        b.get("management_contract_id") == cB,
        f"response contract={b.get('management_contract_id')} cB={cB} cC={cC}")
d = detail(c)
h.check("R3C-06 old detail CURRENT contract is B",
        d["management_contract_id"] == cB,
        f"detail contract={d['management_contract_id']}")
cur = int(h.sql(f"SELECT management_contract_id FROM complaints WHERE id={c}"))
h.check("R3C-06 complaints row CURRENT projection is B", cur == cB,
        f"row contract={cur}")
rs_may_c = report_set(cC, MAY)
rs_nov_b = report_set(cB, NOV)
h.check("R3C-06 period attribution preserved: May belongs to corrected C",
        c in pop_ids(rs_may_c), f"may C population={pop_ids(rs_may_c)}")
h.check("R3C-06 period attribution preserved: Nov belongs to B",
        c in pop_ids(rs_nov_b), f"nov B population={pop_ids(rs_nov_b)}")
entry = [r for r in rs_nov_b["population"] if r["id"] == c][0]
h.check("R3C-06 report-set period view carries asof_class/asof_contract "
        "(B for Nov)",
        entry.get("asof_contract") == cB
        and entry.get("asof_class") == "STATUTORY_TENANT",
        f"entry asof={entry.get('asof_class')}/{entry.get('asof_contract')}")
gate_b = report_set(cB, NOV)["gate_blockers"]
h.check("R3C-06 current gate for B does not block on this classified "
        "complaint", not any(f"complaint_id={c}" in g for g in gate_b),
        f"gate_b={gate_b}")

# ===========================================================================
# S3-R2-06 (2): correction lineage -- corrects must not target an
# ERROR_CORRECTION history entry, nor a CORRECTION action.
# ===========================================================================
hist_len = len(json.loads(h.sql(
    f"SELECT classification_history FROM complaints WHERE id={c}")))
corr_index = hist_len - 1  # the ERROR_CORRECTION entry just appended
s, b = classify(c, management_contract_id=cA,
                change_kind="ERROR_CORRECTION",
                corrects_history_index=corr_index,
                classification_note="R3C訂正の訂正")
h.check("R3C-06 correcting an ERROR_CORRECTION entry is rejected",
        s >= 400, f"{s} {b}")

c2 = make_complaint("2026-04-10T01:00:00Z", f"R3C-06b-{tag}")
s, b = append_action(c2, {"action_type": "RESOLVED",
                          "occurred_at": "2026-05-20T00:00:00Z",
                          "summary": "解決"})
assert s == 201, (s, b)
res_id = b["action"]["id"]
s, b = append_action(c2, {"action_type": "CORRECTION",
                          "occurred_at": "2026-06-01T00:00:00Z",
                          "summary": "解決訂正", "corrects_action_id": res_id})
assert s == 201, (s, b)
corr_id = b["action"]["id"]
s, b = append_action(c2, {"action_type": "CORRECTION",
                          "occurred_at": "2026-06-02T00:00:00Z",
                          "summary": "訂正の訂正", "corrects_action_id": corr_id})
h.check("R3C-06 CORRECTION targeting a CORRECTION action is rejected "
        "(no silent success-without-effect)",
        s >= 400, f"{s} {b}")

# ===========================================================================
# S3-R2-06 (3): unified report consumption -- a case link created in
# November must not rewrite the May set in ANY consumer (gate,
# report-set, derived-item probe), and must apply in November in all.
# ===========================================================================
unit1 = int(h.sql("SELECT id FROM units WHERE tenant_id=1 "
                  "AND building_id=1 ORDER BY id LIMIT 1"))
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {cB}, {unit1}, '2026-01-01')")
cu = make_complaint("2026-05-10T01:00:00Z", f"R3C-06c-{tag}")
s, b = classify(cu, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, b = link(cu, {"case_id": f"CASE-{tag}-U", "management_contract_id": cB,
                 "basis": "同一建物の共用部事案"})
assert s == 201, (s, b)
rs = report_set(cB, MAY)
h.check("R3C-06 report-set May (link created Nov): complaint NOT in "
        "the May set via the November link",
        cu not in pop_ids(rs), f"may population={pop_ids(rs)} cu={cu}")
rs = report_set(cB, ("2026-12-01", "2026-12-31"))
h.check("R3C-06 report-set Dec (link created Dec 8 real time): "
        "complaint IS in the Dec set via the link",
        cu in pop_ids(rs), f"dec population={pop_ids(rs)} cu={cu}")
# Derived-item probe consistency: issuing a May report for cB must NOT
# derive management.complaints from the November link.
inst = issue_report(cB, pB, MAY)
inst_id = inst["id"]
derived = h.sql("SELECT derived_items FROM report_required_sets "
                f"WHERE instance_id={inst_id} ORDER BY id DESC LIMIT 1")
h.check("R3C-06 derived-item probe May: November link does not derive "
        "the complaints item for May",
        "complaints" not in (derived or ""),
        f"derived_items={derived} instance={inst_id}")

# ===========================================================================
# S3-R2-06 (4a): CORRECTION impact span includes the CORRECTED action's
# own occurrence date (April occ / May resolved / July CONTACT /
# November correction of the July CONTACT -> July report impacted).
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-06d-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
s, b = append_action(c, {"action_type": "RESOLVED",
                         "occurred_at": "2026-05-20T00:00:00Z",
                         "summary": "解決"})
assert s == 201, (s, b)
s, b = append_action(c, {"action_type": "CONTACT",
                         "occurred_at": "2026-07-15T00:00:00Z",
                         "summary": "7月連絡"})
assert s == 201, (s, b)
contact_id = b["action"]["id"]
inst = issue_report(cA, pA, JUL)
jul_inst = inst["id"]
n0 = len(get_impacts(c))
s, b = append_action(c, {"action_type": "CORRECTION",
                         "occurred_at": "2026-11-10T00:00:00Z",
                         "summary": "7月連絡の訂正",
                         "corrects_action_id": contact_id})
assert s == 201, (s, b)
imp = get_impacts(c)
h.check("R3C-06 correction of the July CONTACT impacts the July issued "
        "report (corrected action's own date is in the span)",
        any(i["instance_id"] == jul_inst for i in imp) and len(imp) > n0,
        f"impacts={imp} jul_inst={jul_inst}")

# ===========================================================================
# S3-R2-06 (4b): attribution-correction impact check set includes the
# OLD attribution A (A -> B subsequent, correct initial A -> C: the May
# report issued for A must gain an impact).
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-06e-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
inst = issue_report(cA, pA, MAY)
may_inst_a = inst["id"]
s, b = classify(c, management_contract_id=cB,
                change_kind="SUBSEQUENT_CHANGE",
                classification_note="R3C後続変更B")
assert s == 200, (s, b)
n_a_before = len([i for i in get_impacts(c)
                  if i["instance_id"] == may_inst_a
                  and i["contract_id"] == cA])
s, b = classify(c, management_contract_id=cC,
                change_kind="ERROR_CORRECTION", corrects_history_index=0,
                classification_note="R3C初期帰属訂正C")
assert s == 200, (s, b)
imp = get_impacts(c)
n_a_after = len([i for i in imp
                 if i["instance_id"] == may_inst_a
                 and i["contract_id"] == cA])
h.check("R3C-06 attribution correction checks the OLD attribution A: "
        "the correction itself adds an impact for A's May report",
        n_a_after > n_a_before,
        f"A impacts {n_a_before}->{n_a_after} all={imp}")

# ===========================================================================
# S3-R2-06 (4c): per-operation retry identity -- the SAME request
# re-sent creates no second fact row / second impact; an independent
# change creates its own.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-06f-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
inst = issue_report(cA, pA, MAY)
assert s in (200, 201), (s, inst)
# actions append retry
# R4 criterion adjustment (disclosed, S3-R3-06-A): retry identity is
# now the stable request_id, not content equality -- the re-send below
# carries the SAME request_id, which is what makes it a retry.
p = {"action_type": "CONTACT", "occurred_at": "2026-05-15T00:00:00Z",
     "summary": "再送同一連絡", "request_id": "R3C06-A1"}
s1, b1 = append_action(c, p)
n_act = len(actions_of(c)["actions"])
n_imp = len(get_impacts(c))
s2, b2 = append_action(c, p)
h.check("R3C-06 actions retry: same request re-sent returns the same "
        "action row, no second row, no second impact",
        s1 == 201 and s2 in (200, 201)
        and b2["action"]["id"] == b1["action"]["id"]
        and len(actions_of(c)["actions"]) == n_act
        and len(get_impacts(c)) == n_imp,
        f"s={s1}/{s2} ids={b1['action']['id']}/{b2.get('action', {}).get('id')}")
s3, b3 = append_action(c, {"action_type": "CONTACT",
                           "occurred_at": "2026-05-16T00:00:00Z",
                           "summary": "独立した別連絡"})
h.check("R3C-06 actions independent change: new row and new impact",
        s3 == 201 and b3["action"]["id"] != b1["action"]["id"]
        and len(get_impacts(c)) > n_imp,
        f"s={s3} impacts {n_imp}->{len(get_impacts(c))}")
# classify retry
cp = {"statutory_class": "STATUTORY_TENANT",
      "classification_note": "R3C再送判定",
      "management_contract_id": cB, "change_kind": "SUBSEQUENT_CHANGE",
      "request_id": "R3C06-C1"}
s1, b1 = manager.call("POST", f"{G}/complaints/{c}/classify", cp)
h1 = h.sql(f"SELECT classification_history FROM complaints WHERE id={c}")
n_imp = len(get_impacts(c))
s2, b2 = manager.call("POST", f"{G}/complaints/{c}/classify", cp)
h2 = h.sql(f"SELECT classification_history FROM complaints WHERE id={c}")
h.check("R3C-06 classify retry: identical re-send appends no second "
        "history segment and no second impact",
        s1 == 200 and s2 == 200 and h1 == h2
        and len(get_impacts(c)) == n_imp,
        f"s={s1}/{s2} hist_same={h1 == h2}")
# exclude retry
ce = make_complaint("2026-05-10T01:00:00Z", f"R3C-06g-{tag}")
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {cA}, {unit1}, '2026-01-01')")
h.sql("UPDATE complaints SET occurred_at='2026-05-10 00:00:00', "
      f"occurred_unknown=0 WHERE id={ce}")
s, b = link(ce, {"case_id": f"CASE-{tag}-EX", "management_contract_id": cA,
                 "basis": "同一建物の共用部事案"})
assert s == 201, (s, b)
ep = {"contract_id": cA, "basis": "対象外事案"}
s1, b1 = manager.call("POST", f"{G}/complaints/{ce}/exclude-from-report", ep)
n_det = int(h.sql("SELECT COUNT(*) FROM applicability_determinations "
                  f"WHERE contract_id={cA} AND status='ACTIVE'"))
s2, b2 = manager.call("POST", f"{G}/complaints/{ce}/exclude-from-report", ep)
n_det2 = int(h.sql("SELECT COUNT(*) FROM applicability_determinations "
                   f"WHERE contract_id={cA} AND status='ACTIVE'"))
h.check("R3C-06 exclude retry: identical re-send returns the same "
        "determination, no second row",
        s1 in (200, 201) and s2 in (200, 201)
        and b1["id"] == b2["id"] and n_det == n_det2,
        f"s={s1}/{s2} ids={b1.get('id')}/{b2.get('id')} rows={n_det}->{n_det2}")

# ===========================================================================
# S3-R2-07 (1): UNKNOWN occurrence must NOT satisfy every assignment
# period. (2) is a code-level lock discipline (see verify-r3c.md).
# (3): original basis unknown -> a resubmission cannot be presumed
# identical and must conflict.
# ===========================================================================
pU = h.clone_party("R3CU")
cU = h.clone_contract("R3CU", owner_party_id=pU)
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from, valid_to) "
      f"VALUES (1, {cU}, {unit1}, '2026-01-01', '2026-12-31')")
c = make_complaint("2026-05-10T01:00:00Z", f"R3C-07a-{tag}")
s, b = classify(c, management_contract_id=None, occurred_unknown=True,
                occurred_at=None)
assert s == 200, (s, b)
s, b = link(c, {"case_id": f"CASE-{tag}-UNK", "management_contract_id": cU,
                "basis": "同一建物のはず"})
h.check("R3C-07 UNKNOWN occurrence: building-assignment relation alone "
        "cannot establish a link (no valid-period evidence)",
        s >= 400, f"{s} {b}")

c = make_complaint("2026-05-10T01:00:00Z", f"R3C-07b-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
# Simulate a legacy link row that has NO creation-basis audit at all
# (inserted directly, as pre-audit-era data would exist).
h.sql("INSERT INTO complaint_case_links "
      "(tenant_id, case_id, complaint_id, management_contract_id) "
      f"VALUES (1, 'CASE-{tag}-NB', {c}, {cA})")
s, b = link(c, {"case_id": f"CASE-{tag}-NB", "management_contract_id": cA,
                "basis": "帰属契約そのもの"})
h.check("R3C-07 original basis unknown: identical-looking resubmission "
        "conflicts instead of being presumed the same request",
        s == 409, f"{s} {b}")

# ===========================================================================
# S3-R2-08: rejection audits -- all 12 frozen scenarios assert actor_id,
# object_type, object_id, reason content AND the response category.
# ===========================================================================
def last_reject(action):
    row = h.sql("SELECT actor_id, object_type, object_id, reason "
                "FROM audit_events WHERE result='REJECTED' "
                f"AND action='{action}' ORDER BY id DESC LIMIT 1")
    parts = row.split("\t")
    return {"actor_id": int(parts[0]), "object_type": parts[1],
            "object_id": int(parts[2]) if parts[2] not in ("NULL", "") else None,
            "reason": "\t".join(parts[3:])}


def expect_reject(name, action, fn, want_status, want_type, want_id,
                  want_actor, *reason_parts):
    n0 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
                   f"AND action='{action}'"))
    s, b = fn()
    n1 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
                   f"AND action='{action}'"))
    r = last_reject(action) if n1 > n0 else {}
    ok = (s == want_status and n1 == n0 + 1
          and r.get("actor_id") == want_actor
          and r.get("object_type") == want_type
          and r.get("object_id") == want_id
          and all(p in r.get("reason", "") for p in reason_parts))
    h.check(name, ok,
            f"status={s} count {n0}->{n1} audit={r} body={b}")
    return s, b


cmp_a = make_complaint("2026-05-10T01:00:00Z", f"R3C-08a-{tag}")
expect_reject("R3C-08 classify bad class: 422 + complaints/cid + actor",
              "g104.complaints.classify.rejected",
              lambda: classify(cmp_a, statutory_class="BOGUS"),
              422, "complaints", cmp_a, 2, "statutory_class")
expect_reject("R3C-08 classify occurred_unknown string: 422 + identity",
              "g104.complaints.classify.rejected",
              lambda: classify(cmp_a, occurred_unknown="false",
                               occurred_at="2026-05-10T00:00:00Z"),
              422, "complaints", cmp_a, 2, "occurred_unknown")
expect_reject("R3C-08 classify unknown+at mutual exclusion: 422",
              "g104.complaints.classify.rejected",
              lambda: classify(cmp_a, occurred_unknown=True,
                               occurred_at="2026-05-10T00:00:00Z"),
              422, "complaints", cmp_a, 2)
expect_reject("R3C-08 actions bad type: 422 + complaints/cid + actor",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "BOGUS",
                  "occurred_at": "2026-05-10T00:00:00Z", "summary": "x"}),
              422, "complaints", cmp_a, 2, "action_type")
expect_reject("R3C-08 actions CORRECTION without target: 422",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "CORRECTION",
                  "occurred_at": "2026-05-10T00:00:00Z", "summary": "x"}),
              422, "complaints", cmp_a, 2)
expect_reject("R3C-08 actions CORRECTION target missing: 422",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "CORRECTION",
                  "occurred_at": "2026-05-10T00:00:00Z", "summary": "x",
                  "corrects_action_id": 99999999}),
              422, "complaints", cmp_a, 2)
# case-link scenarios need a complaint with a known relation setup.
cmp_l = make_complaint("2026-05-10T01:00:00Z", f"R3C-08b-{tag}")
s, b = classify(cmp_l, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, row1 = link(cmp_l, {"case_id": f"CASE-{tag}-L1",
                       "management_contract_id": cA, "basis": "帰属契約"})
assert s == 201, (s, row1)
expect_reject("R3C-08 case-links missing basis: 422 + object is the "
              "complaint (real request target), not a link-table id",
              "g104.complaints.case_links.rejected",
              lambda: link(cmp_l, {"case_id": f"CASE-{tag}-NB2",
                                   "management_contract_id": cA}),
              422, "complaints", cmp_l, 2)
expect_reject("R3C-08 case-links basis mismatch: 409 + complaint identity "
              "+ proposed link identity in reason",
              "g104.complaints.case_links.rejected",
              lambda: link(cmp_l, {"case_id": f"CASE-{tag}-L1",
                                   "management_contract_id": cA,
                                   "basis": "別の根拠"}),
              409, "complaints", cmp_l, 2, f"CASE-{tag}-L1")
pO = h.clone_party("R3CO")
c_old = h.clone_contract("R3CO", owner_party_id=pO)
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from, valid_to) "
      f"VALUES (1, {c_old}, {unit1}, '2025-01-01', '2025-12-31')")
expect_reject("R3C-08 case-links expired relation: 422 + complaint identity",
              "g104.complaints.case_links.rejected",
              lambda: link(cmp_l, {"case_id": f"CASE-{tag}-OLD",
                                   "management_contract_id": c_old,
                                   "basis": "監査確認"}),
              422, "complaints", cmp_l, 2, f"CASE-{tag}-OLD")
expect_reject("R3C-08 exclude on classified complaint: 422 + identity",
              "g104.complaints.exclude.rejected",
              lambda: manager.call(
                  "POST", f"{G}/complaints/{cmp_l}/exclude-from-report",
                  {"contract_id": cA, "basis": "監査確認"}),
              422, "complaints", cmp_l, 2)
# R4 criterion adjustment (disclosed, S3-R3-08-B): the role-gate audit
# now records the requested complaint id as an UNVERIFIED request
# target instead of dropping it (object_id None -> cmp_a).
expect_reject("R3C-08 role gate classify by finance: 403 + actor=finance",
              "g104.complaints.access.rejected",
              lambda: classify(cmp_a, client=finance),
              403, "complaints", cmp_a, 3, "UNVERIFIED")
cmp_o = make_complaint("2026-05-10T01:00:00Z", f"R3C-08c-{tag}")
old_transition(cmp_o, "start")
n0 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
               "AND action='rental.complaints.transition.rejected'"))
s, b = old_transition(cmp_o, "resolve", client=finance,
                      extra={"resolution_summary": "財務側解決"})
n1 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
               "AND action='rental.complaints.transition.rejected'"))
row = h.sql("SELECT actor_id, object_type, object_id FROM audit_events "
            "WHERE result='REJECTED' "
            "AND action='rental.complaints.transition.rejected' "
            "ORDER BY id DESC LIMIT 1")
h.check("R3C-08 old-path role rejection: 403 + actor/object identity",
        s == 403 and n1 == n0 + 1 and row.split("\t")[:3] == ["3", "complaints", str(cmp_o)],
        f"status={s} count {n0}->{n1} audit={row}")

# ===========================================================================
# COV06-M02 supplementary: old detail consumption agrees with the new
# classify/report-set consumption on the same complaint (API-level
# operational equivalence; rental.jsx needs no change -- see verify).
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R3C-M02-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
s, b = append_action(c, {"action_type": "RESOLVED",
                         "occurred_at": "2026-05-20T00:00:00Z",
                         "summary": "解決"})
assert s == 201, (s, b)
d = detail(c)
a = actions_of(c)
rs = report_set(cA, MAY)
entry = [r for r in rs["population"] if r["id"] == c]
h.check("COV06-M02 old detail, actions view and report-set agree "
        "(RESOLVED / contract A / resolved in May)",
        d["status"] == "RESOLVED" and d["management_contract_id"] == cA
        and a["derived_status"] == "RESOLVED" and len(entry) == 1
        and entry[0].get("asof_contract") == cA,
        f"detail={d['status']}/{d['management_contract_id']} "
        f"derived={a['derived_status']} entry={entry}")

h.finish()
