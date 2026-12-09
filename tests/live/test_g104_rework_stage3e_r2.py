"""G1-04 RW-6 Stage 3 R2 sub-batch E (FIX-E rework): S3-R1-06 (unified
write path + state derivation), S3-R1-07 (explicit history segments /
unknown action time / unified report consumption), S3-R1-08 (single
impact core, independent impact identity, D-S3-1 carrier conditions),
S3-R1-09 (case-link business fact + effective period + basis
consistency + real DB concurrency for case_id), S3-R1-10 (frozen
Sec.14.4 rejection-audit coverage, per-rejection assertions), plus
merged COV06-M02 (actual consumption consistency) and COV06-M06
(convert_complaint path) independent evidence.
"""
import os
import sys
import threading
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()     # executive
manager = h.demo(2)   # manager
finance = h.demo(3)   # hq_finance
G = h.G104
tag = uuid.uuid4().hex[:6]

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")

pA = h.clone_party("R2EA")
cA = h.clone_contract("R2EA", owner_party_id=pA)
pB = h.clone_party("R2EB")
cB = h.clone_contract("R2EB", owner_party_id=pB)

MAY = ("2026-05-01", "2026-05-31")
JUN = ("2026-06-01", "2026-06-30")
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
               "classification_note": "R2E判定"}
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


def bucket_ids(rs, key):
    return {r["id"] for r in rs.get(key, [])}


def get_impacts(cid):
    s, b = manager.call("GET", f"{G}/complaints/{cid}/report-impacts")
    assert s == 200, (s, b)
    return b["impacts"]


def issue_report(contract, party, period):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title="R2E report",
        extra={"implementation_items": [
            {"item": "item1", "status": "DONE"},
            {"item": "item2", "status": "DONE"},
            {"item": "item3", "status": "DONE"},
        ]})
    return h.create_and_issue_doc(
        manager, exec1, "PERIODIC_REPORT", rep_ver_id, contract, party,
        content_snapshot=snap,
        subject_refs={"period_start": period[0], "period_end": period[1]})


def rejected_count(action):
    out = h.sql(
        "SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
        f"AND action='{action}'")
    return int(out)


# ===========================================================================
# S3-R1-06: derived state -- non-state-changing actions never reopen;
# correction of the only RESOLVED restores a consistent OPEN state.
# ===========================================================================
c = make_complaint("2026-05-10T01:00:00Z", f"R2E-06a-{tag}")
s, b = append_action(c, {"action_type": "RESOLVED",
                         "occurred_at": "2026-05-20T00:00:00Z",
                         "summary": "解決"})
assert s == 201, (s, b)
s, b = append_action(c, {"action_type": "CONTACT",
                         "occurred_at": "2026-05-21T00:00:00Z",
                         "summary": "事後連絡"})
assert s == 201, (s, b)
a = actions_of(c)
d = detail(c)
h.check("R2E-06 CONTACT after RESOLVED keeps derived RESOLVED",
        a["derived_status"] == "RESOLVED", f"{a['derived_status']}")
h.check("R2E-06 status/resolved_at stay consistent after CONTACT "
        "(RESOLVED with resolved_at set)",
        d["status"] == "RESOLVED"
        and str(d["resolved_at"]).startswith("2026-05-20"),
        f"status={d['status']} resolved_at={d['resolved_at']}")

c = make_complaint("2026-04-01T01:00:00Z", f"R2E-06b-{tag}")
s, first = append_action(c, {"action_type": "RESOLVED",
                             "occurred_at": "2026-06-01T00:00:00Z",
                             "summary": "唯一の解決"})
assert s == 201, (s, first)
s, b = append_action(c, {
    "action_type": "CORRECTION", "occurred_at": "2026-07-02T00:00:00Z",
    "summary": "解決は誤記", "corrects_action_id": first["action"]["id"]})
assert s == 201, (s, b)
a = actions_of(c)
d = detail(c)
h.check("R2E-06 CORRECTION of the only RESOLVED re-derives OPEN",
        a["derived_status"] == "OPEN", f"{a['derived_status']}")
h.check("R2E-06 no RESOLVED-status/resolved_at contradiction after "
        "correction (operational status follows the valid fact set)",
        d["status"] == "OPEN" and d["resolved_at"] is None,
        f"status={d['status']} resolved_at={d['resolved_at']}")

# Old path and new path produce the same result for the same facts:
# old-path resolve, then a new-path CONTACT must not reopen either.
c = make_complaint("2026-05-10T01:00:00Z", f"R2E-06c-{tag}")
s, b = old_transition(c, "start")
assert s == 200, (s, b)
s, b = old_transition(c, "resolve", extra={"resolution_summary": "旧画面で解決"})
assert s == 200, (s, b)
s, b = append_action(c, {"action_type": "CONTACT",
                         "occurred_at": "2026-11-29T00:00:00Z",
                         "summary": "新画面から事後連絡"})
assert s == 201, (s, b)
a = actions_of(c)
h.check("R2E-06 old-path RESOLVED fact + new-path CONTACT = RESOLVED "
        "(one derivation core for both paths)",
        a["derived_status"] == "RESOLVED", f"{a['derived_status']}")

# Legacy compatibility: a pre-upgrade complaint with NO action rows is
# migrated from its real legacy fields only -- resolved_at is never
# fabricated, and an unknown resolution time stays unknown.
legacy = make_complaint("2026-03-10T01:00:00Z", f"R2E-06d-{tag}")
h.sql(f"DELETE FROM complaint_actions WHERE complaint_id={legacy}")
h.sql("UPDATE complaints SET status='RESOLVED', "
      "resolved_at='2026-03-15 00:00:00', "
      f"resolution_summary='移行前の解決' WHERE id={legacy}")
legacy2 = make_complaint("2026-03-11T01:00:00Z", f"R2E-06e-{tag}")
h.sql(f"DELETE FROM complaint_actions WHERE complaint_id={legacy2}")
h.sql("UPDATE complaints SET status='RESOLVED', resolved_at=NULL, "
      f"resolution_summary='日時不明の解決' WHERE id={legacy2}")
s, b = manager.call("POST", f"{G}/complaints/migrate-actions", {})
assert s == 200, (s, b)
a = actions_of(legacy)
res = [x for x in a["actions"] if x["action_type"] == "RESOLVED"]
h.check("R2E-06 legacy RESOLVED complaint migrates with its real "
        "resolved_at as the action fact",
        len(res) == 1 and str(res[0]["occurred_at"]).startswith("2026-03-15")
        and a["derived_status"] == "RESOLVED",
        f"{a}")
a2 = actions_of(legacy2)
res2 = [x for x in a2["actions"] if x["action_type"] == "RESOLVED"]
d2 = detail(legacy2)
h.check("R2E-06 legacy unknown-time resolution stays unknown "
        "(no fabricated resolved_at)",
        len(res2) == 1 and int(res2[0]["occurred_unknown"]) == 1
        and res2[0]["occurred_at"] is None
        and a2["derived_status"] == "RESOLVED"
        and d2["resolved_at"] is None,
        f"{a2} resolved_at={d2['resolved_at']}")

# ===========================================================================
# S3-R1-07: explicit history segments -- a correction targets ONE prior
# segment; later subsequent changes stand.
# ===========================================================================
cmp_seg = make_complaint("2026-05-10T01:00:00Z", f"R2E-07a-{tag}")
s, b = classify(cmp_seg, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(cmp_seg, management_contract_id=cB,
                classification_note="後続変更で契約Bへ",
                change_kind="SUBSEQUENT_CHANGE")
assert s == 200, (s, b)
pC = h.clone_party("R2EC")
cC = h.clone_contract("R2EC", owner_party_id=pC)
s, b = classify(cmp_seg, management_contract_id=cC,
                classification_note="原帰属Aは誤りで当初からC",
                change_kind="ERROR_CORRECTION", corrects_history_index=0)
h.check("R2E-07 correction with an explicit target segment is accepted",
        s == 200, f"{s} {b}")
h.check("R2E-07 corrected initial segment governs May (C, not A/B)",
        cmp_seg in pop_ids(report_set(cC, MAY))
        and cmp_seg not in pop_ids(report_set(cA, MAY))
        and cmp_seg not in pop_ids(report_set(cB, MAY)),
        "")
h.check("R2E-07 later subsequent change still governs Nov (B)",
        cmp_seg in pop_ids(report_set(cB, NOV)), "")

# Unknown-time ACTIONS: never bucketed by registration time, listed as
# uncertain, and never change a period-end projection.
cmp_u = make_complaint("2026-05-10T01:00:00Z", f"R2E-07b-{tag}")
s, b = classify(cmp_u, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, b = append_action(cmp_u, {"action_type": "RESOLVED",
                             "occurred_unknown": True,
                             "summary": "解決したが日時不明"})
assert s == 201, (s, b)
rs_may = report_set(cA, MAY)
entry = next((r for r in rs_may["population"] if r["id"] == cmp_u), None)
h.check("R2E-07 unknown-time action is single-listed as uncertain "
        "(unknown_actions bucket exists and names the complaint)",
        cmp_u in bucket_ids(rs_may, "unknown_actions"), f"keys={sorted(rs_may.keys())}")
h.check("R2E-07 unknown-time RESOLVED does not enter May resolved bucket "
        "and does not change May period-end status",
        cmp_u not in bucket_ids(rs_may, "resolved_in_period")
        and entry is not None and entry["status_at_period_end"] == "OPEN",
        f"{entry}")
rs_nov = report_set(cA, NOV)
h.check("R2E-07 unknown-time RESOLVED is not attributed to the "
        "registration month either (Nov buckets stay clean)",
        cmp_u not in bucket_ids(rs_nov, "resolved_in_period")
        and all(r["status_at_period_end"] == "OPEN"
                for r in rs_nov["population"] if r["id"] == cmp_u),
        "")

# Gate consumes the same as-of set: a complaint UNCLASSIFIED as of May
# (classified only later, in Nov) blocks May, not Nov.
cmp_g = make_complaint("2026-05-12T01:00:00Z", f"R2E-07c-{tag}")
s, b = classify(cmp_g, statutory_class="UNCLASSIFIED",
                management_contract_id=cA,
                occurred_at="2026-05-12T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(cmp_g, statutory_class="STATUTORY_TENANT",
                classification_note="11月に判定確定",
                change_kind="SUBSEQUENT_CHANGE")
assert s == 200, (s, b)
blk_may = report_set(cA, MAY)["gate_blockers"]
blk_nov = report_set(cA, NOV)["gate_blockers"]
h.check("R2E-07 gate uses as-of class: May blocked by then-UNCLASSIFIED "
        "complaint", any(f"complaint_id={cmp_g}" in x for x in blk_may),
        f"{blk_may}")
h.check("R2E-07 gate uses as-of class: Nov not blocked after later "
        "classification", not any(f"complaint_id={cmp_g}" in x for x in blk_nov),
        f"{blk_nov}")

# Derived report item consumes the same as-of set: a complaint that was
# STATUTORY_TENANT for contract A in May (later moved away by a
# subsequent change) still derives management.complaints for a May
# report; the current-value probe must not lose it.
cmp_p = make_complaint("2026-05-15T01:00:00Z", f"R2E-07d-{tag}")
s, b = classify(cmp_p, management_contract_id=cA,
                occurred_at="2026-05-15T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(cmp_p, statutory_class="OTHER_SERVICE",
                classification_note="後続変更で法定対象外",
                change_kind="SUBSEQUENT_CHANGE")
assert s == 200, (s, b)
inst_p = issue_report(cA, pA, MAY)
s, b = manager.call("GET", f"{G}/criteria/report-valid?instance_id={inst_p['id']}")
assert s == 200, (s, b)
h.check("R2E-07 report-valid derived set uses as-of facts "
        "(management.complaints required for May despite later change)",
        any("management.complaints" in r for r in b["reasons"]),
        f"{b['reasons']}")

# ===========================================================================
# S3-R1-08: single impact core -- before/after spans, corrected fact's
# own range, carried sets, in-period handling actions, exclusion, and
# an independent identity per fact change.
# ===========================================================================
rep_may = issue_report(cA, pA, MAY)
rep_jun = issue_report(cA, pA, JUN)

# (a) occurrence-date correction May -> June hits BOTH periods.
cmp_d = make_complaint("2026-05-15T01:00:00Z", f"R2E-08a-{tag}")
s, b = classify(cmp_d, management_contract_id=cA,
                occurred_at="2026-05-15T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(cmp_d, occurred_at="2026-06-15T00:00:00Z",
                classification_note="発生日訂正",
                change_kind="ERROR_CORRECTION")
assert s == 200, (s, b)
imp = get_impacts(cmp_d)
h.check("R2E-08 date correction impacts the OLD period report (May)",
        any(i["instance_id"] == rep_may["id"] for i in imp), f"{imp}")
h.check("R2E-08 date correction impacts the NEW period report (June)",
        any(i["instance_id"] == rep_jun["id"] for i in imp), f"{imp}")

# (b) CORRECTION of a May RESOLVED action (registered in Nov) impacts
# May via the corrected fact's range, with its own impact identity.
cmp_c = make_complaint("2026-04-10T01:00:00Z", f"R2E-08b-{tag}")
s, b = classify(cmp_c, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
s, res_act = append_action(cmp_c, {"action_type": "RESOLVED",
                                   "occurred_at": "2026-05-20T00:00:00Z",
                                   "summary": "5月に解決"})
assert s == 201, (s, res_act)
rep_may2 = issue_report(cA, pA, MAY)
s, corr = append_action(cmp_c, {
    "action_type": "CORRECTION", "occurred_at": "2026-11-25T00:00:00Z",
    "summary": "解決事実の訂正",
    "corrects_action_id": res_act["action"]["id"]})
assert s == 201, (s, corr)
imp = get_impacts(cmp_c)
corr_imp = [i for i in imp if i["instance_id"] == rep_may2["id"]
            and str(corr["action"]["id"]) in str(i.get("impact_key"))]
h.check("R2E-08 correction impacts May report via corrected fact range "
        "and carries the correction's own impact identity",
        len(corr_imp) >= 1, f"{imp}")

# (c) carried-open complaint: an in-period CONTACT after the June
# report was issued impacts June.
cmp_k = make_complaint("2026-04-10T01:00:00Z", f"R2E-08c-{tag}")
s, b = classify(cmp_k, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
rep_jun2 = issue_report(cA, pA, JUN)
s, b = append_action(cmp_k, {"action_type": "CONTACT",
                             "occurred_at": "2026-06-10T00:00:00Z",
                             "summary": "6月の対応継続"})
assert s == 201, (s, b)
imp = get_impacts(cmp_k)
h.check("R2E-08 in-period CONTACT on a carried complaint impacts the "
        "June report", any(i["instance_id"] == rep_jun2["id"] for i in imp),
        f"{imp}")

# (d) an exclusion decision after issue impacts the report.
cmp_x = make_complaint("2026-05-15T01:00:00Z", f"R2E-08d-{tag}")
s, b = classify(cmp_x, statutory_class="UNCLASSIFIED",
                management_contract_id=cA,
                occurred_at="2026-05-15T00:00:00Z")
assert s == 200, (s, b)
rep_may3 = issue_report(cA, pA, MAY)
s, b = manager.call("POST", f"{G}/complaints/{cmp_x}/exclude-from-report",
                    {"contract_id": cA, "basis": "法定対象外と判定"})
assert s == 201, (s, b)
imp = get_impacts(cmp_x)
h.check("R2E-08 exclusion decision impacts the issued May report",
        any(i["instance_id"] == rep_may3["id"] and i["operation"] == "EXCLUDE"
            for i in imp), f"{imp}")

# (e) two DISTINCT classify changes on one complaint produce two
# distinct impact identities for the same report (no operation-level
# dedupe swallowing).
cmp_i = make_complaint("2026-05-15T01:00:00Z", f"R2E-08e-{tag}")
s, b = classify(cmp_i, management_contract_id=cA,
                occurred_at="2026-05-15T00:00:00Z")
assert s == 200, (s, b)
rep_may4 = issue_report(cA, pA, MAY)
s, b = classify(cmp_i, statutory_class="OTHER_SERVICE",
                classification_note="一次目の変更")
assert s == 200, (s, b)
s, b = classify(cmp_i, statutory_class="STATUTORY_TENANT",
                classification_note="二次目の変更")
assert s == 200, (s, b)
imp = [i for i in get_impacts(cmp_i) if i["instance_id"] == rep_may4["id"]]
keys = {i.get("impact_key") for i in imp}
h.check("R2E-08 two distinct changes keep two distinct impact "
        "identities for the same report",
        len(imp) >= 2 and len(keys) >= 2, f"{imp}")

# ===========================================================================
# S3-R1-09: case links -- basis consistency, effective-period business
# relation, persisted basis, and real DB concurrency for case_id.
# ===========================================================================
unit20 = int(h.sql("SELECT id FROM units WHERE tenant_id=1 "
                   "AND building_id=20 ORDER BY id LIMIT 1"))
pL = h.clone_party("R2EL")
c_rel = h.clone_contract("R2EL", owner_party_id=pL)
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {c_rel}, {unit20}, '2026-01-01')")
pO = h.clone_party("R2EO")
c_old = h.clone_contract("R2EO", owner_party_id=pO)
h.sql("DELETE FROM management_contract_units "
      f"WHERE tenant_id=1 AND management_contract_id={c_old}")
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from, valid_to) "
      f"VALUES (1, {c_old}, {unit20}, '2025-01-01', '2025-12-31')")

cmp_l = make_complaint("2026-05-10T01:00:00Z", f"R2E-09a-{tag}", building=20)
s, b = classify(cmp_l, management_contract_id=None,
                occurred_at="2026-05-10T00:00:00Z")
assert s in (200,), (s, b)


def link(cid, payload, client=manager):
    return client.call("POST", f"{G}/complaints/{cid}/case-links", payload)


s, b = link(cmp_l, {"case_id": f"CASE-{tag}-OLD",
                    "management_contract_id": c_old,
                    "basis": "同一建物のはず"})
h.check("R2E-09 link rejected when the contract's building relation "
        "was NOT effective at the complaint occurrence (expired 2025)",
        s == 422, f"{s} {b}")

s, row1 = link(cmp_l, {"case_id": f"CASE-{tag}-1",
                       "management_contract_id": c_rel,
                       "basis": "同一建物の共用部事案"})
h.check("R2E-09 link created with effective relation; basis is "
        "persisted and returned for audit",
        s == 201 and row1.get("basis") == "同一建物の共用部事案",
        f"{s} {row1}")
s, b = link(cmp_l, {"case_id": f"CASE-{tag}-1",
                    "management_contract_id": c_rel,
                    "basis": "別の根拠で再提出"})
h.check("R2E-09 same link resubmitted with a DIFFERENT basis conflicts "
        "(409), never silently returns the old record",
        s == 409, f"{s} {b}")
n_imp_before = len(get_impacts(cmp_l))
s, row2 = link(cmp_l, {"case_id": f"CASE-{tag}-1",
                       "management_contract_id": c_rel,
                       "basis": "同一建物の共用部事案"})
h.check("R2E-09 identical resubmission is a true retry: same row, and "
        "no duplicate impact identity is recorded",
        s == 201 and row2["id"] == row1["id"]
        and len(get_impacts(cmp_l)) == n_imp_before,
        f"{s} {row2} impacts {n_imp_before}->{len(get_impacts(cmp_l))}")

# Real two-transaction concurrency: two different complaints race for
# the same not-yet-existing case_id; exactly one may succeed.
cmp_r1 = make_complaint("2026-05-10T01:00:00Z", f"R2E-09r1-{tag}", building=20)
cmp_r2 = make_complaint("2026-05-10T01:00:00Z", f"R2E-09r2-{tag}", building=20)
# R4 fixture alignment (S3-R3-07-A, disclosed): the race fixtures
# record a real occurrence time; the relation is proven at the
# occurrence, not via the received time.
for _rc in (cmp_r1, cmp_r2):
    h.sql("UPDATE complaints SET occurred_at='2026-05-10 00:00:00', "
          f"occurred_unknown=0 WHERE id={_rc}")
barrier = threading.Barrier(2)
results = {}


def race(key, cid):
    client = h.demo(2)
    barrier.wait(timeout=30)
    results[key] = client.call(
        "POST", f"{G}/complaints/{cid}/case-links",
        {"case_id": f"CASE-{tag}-RACE", "management_contract_id": c_rel,
         "basis": "並行提出"})


t1 = threading.Thread(target=race, args=("a", cmp_r1))
t2 = threading.Thread(target=race, args=("b", cmp_r2))
t1.start(); t2.start(); t1.join(60); t2.join(60)
statuses = sorted(v[0] for v in results.values())
rows = h.sql("SELECT COUNT(*) FROM complaint_case_links "
             f"WHERE tenant_id=1 AND case_id='CASE-{tag}-RACE'")
h.check("R2E-09 concurrent use of one fresh case_id: exactly one "
        "success, exactly one conflict, exactly one DB row",
        statuses == [201, 409] and int(rows) == 1,
        f"statuses={statuses} rows={rows} results={results}")

# ===========================================================================
# S3-R1-10: frozen rejection-audit coverage -- EVERY rejection leaves
# exactly one independent REJECTED record with accurate reason, and the
# business transaction leaves no trace.
# ===========================================================================
cmp_a = make_complaint("2026-05-10T01:00:00Z", f"R2E-10a-{tag}")


def expect_one_reject(name, action, fn, *reason_parts):
    n0 = rejected_count(action)
    s, b = fn()
    n1 = rejected_count(action)
    ok_reason = True
    if reason_parts:
        row = h.sql(
            "SELECT reason FROM audit_events WHERE result='REJECTED' "
            f"AND action='{action}' ORDER BY id DESC LIMIT 1")
        ok_reason = all(p in row for p in reason_parts)
    h.check(name, n1 == n0 + 1 and ok_reason,
            f"status={s} count {n0}->{n1} body={b}")
    return s, b


expect_one_reject(
    "R2E-10 classify bad statutory_class audited once",
    "g104.complaints.classify.rejected",
    lambda: classify(cmp_a, statutory_class="BOGUS"),
    "statutory_class")
expect_one_reject(
    "R2E-10 classify occurred_unknown string type error audited once",
    "g104.complaints.classify.rejected",
    lambda: classify(cmp_a, occurred_unknown="false",
                     occurred_at="2026-05-10T00:00:00Z"),
    "occurred_unknown")
expect_one_reject(
    "R2E-10 classify unknown+occurred_at mutual exclusion audited once",
    "g104.complaints.classify.rejected",
    lambda: classify(cmp_a, occurred_unknown=True,
                     occurred_at="2026-05-10T00:00:00Z"))
expect_one_reject(
    "R2E-10 actions bad action_type audited once",
    "g104.complaints.actions.rejected",
    lambda: append_action(cmp_a, {"action_type": "BOGUS",
                                  "occurred_at": "2026-05-10T00:00:00Z",
                                  "summary": "x"}),
    "action_type")
expect_one_reject(
    "R2E-10 actions CORRECTION without target audited once",
    "g104.complaints.actions.rejected",
    lambda: append_action(cmp_a, {"action_type": "CORRECTION",
                                  "occurred_at": "2026-05-10T00:00:00Z",
                                  "summary": "x"}))
expect_one_reject(
    "R2E-10 actions CORRECTION target-not-found audited once "
    "(rejection inside the rolled-back business transaction)",
    "g104.complaints.actions.rejected",
    lambda: append_action(cmp_a, {"action_type": "CORRECTION",
                                  "occurred_at": "2026-05-10T00:00:00Z",
                                  "summary": "x",
                                  "corrects_action_id": 99999999}))
expect_one_reject(
    "R2E-10 case-links missing basis (body validation) audited once",
    "g104.complaints.case_links.rejected",
    lambda: link(cmp_l, {"case_id": f"CASE-{tag}-NB",
                         "management_contract_id": c_rel}))
expect_one_reject(
    "R2E-10 case-links basis mismatch audited once",
    "g104.complaints.case_links.rejected",
    lambda: link(cmp_l, {"case_id": f"CASE-{tag}-1",
                         "management_contract_id": c_rel,
                         "basis": "監査確認用の別根拠"}))
links_before = int(h.sql(
    f"SELECT COUNT(*) FROM complaint_case_links WHERE complaint_id={cmp_l}"))
expect_one_reject(
    "R2E-10 case-links expired-relation rejection audited once",
    "g104.complaints.case_links.rejected",
    lambda: link(cmp_l, {"case_id": f"CASE-{tag}-OLD2",
                         "management_contract_id": c_old,
                         "basis": "監査確認"}))
links_after = int(h.sql(
    f"SELECT COUNT(*) FROM complaint_case_links WHERE complaint_id={cmp_l}"))
h.check("R2E-10 rejected link left no business row (rollback intact, "
        "audit survived)", links_after == links_before,
        f"{links_before}->{links_after}")
expect_one_reject(
    "R2E-10 exclude-from-report on a classified complaint audited once",
    "g104.complaints.exclude.rejected",
    lambda: manager.call(
        "POST", f"{G}/complaints/{cmp_seg}/exclude-from-report",
        {"contract_id": cB, "basis": "監査確認"}))
expect_one_reject(
    "R2E-10 role-gate rejection (finance classify) audited once",
    "g104.complaints.access.rejected",
    lambda: classify(cmp_a, client=finance))

# Old path discipline matches: finance resolve is rejected AND audited.
cmp_o = make_complaint("2026-05-10T01:00:00Z", f"R2E-10b-{tag}")
old_transition(cmp_o, "start")
n0 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
               "AND action='rental.complaints.transition.rejected'"))
s, b = old_transition(cmp_o, "resolve", client=finance,
                      extra={"resolution_summary": "財務側解決"})
n1 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
               "AND action='rental.complaints.transition.rejected'"))
h.check("R2E-10 old-path role rejection audited once (same discipline)",
        s == 403 and n1 == n0 + 1, f"status={s} count {n0}->{n1}")

# ===========================================================================
# COV06-M02 (merged, independent evidence): cross-path consumption is
# consistent at the API consumption contract (old detail, new timeline,
# report-set all read the same facts). No frontend claim is made.
# ===========================================================================
cmp_v = make_complaint("2026-05-10T01:00:00Z", f"R2E-M02-{tag}")
s, b = classify(cmp_v, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
d = detail(cmp_v)
h.check("COV06-M02 new-path classification is visible on the old detail "
        "consumption surface",
        d["statutory_class"] == "STATUTORY_TENANT"
        and int(d["management_contract_id"]) == cA, f"{d}")
s, b = old_transition(cmp_v, "start")
assert s == 200, (s, b)
s, b = old_transition(cmp_v, "resolve",
                      extra={"resolution_summary": "旧画面で解決"})
assert s == 200, (s, b)
rs = report_set(cA, NOV)
h.check("COV06-M02 old-path resolution is consumed by the new "
        "report-set (resolved_in_period + population in the month the "
        "old path actually resolved it)",
        cmp_v in bucket_ids(rs, "resolved_in_period")
        and cmp_v in pop_ids(rs), "")

# ===========================================================================
# COV06-M06 (merged, independent evidence): the convert_complaint path
# itself writes its action fact and follows the operational/derived
# mapping (OPEN/IN_PROGRESS -> RESOLVED -> CLOSED operational, derived
# stays RESOLVED after operational close).
# ===========================================================================
cmp_w = make_complaint("2026-05-10T01:00:00Z", f"R2E-M06-{tag}")
row = detail(cmp_w)
s, wo = manager.call("POST", f"/api/rental/complaints/{cmp_w}/create-work-order",
                     {"version": row["version"]})
h.check("COV06-M06 convert_complaint creates the work order",
        s == 201, f"{s} {wo}")
a = actions_of(cmp_w)
d = detail(cmp_w)
h.check("COV06-M06 convert path appends its INVESTIGATION action fact "
        "and maps operational status to IN_PROGRESS (derived OPEN)",
        any(x["action_type"] == "INVESTIGATION" for x in a["actions"])
        and d["status"] == "IN_PROGRESS"
        and a["derived_status"] == "OPEN", f"{a} status={d['status']}")
s, b = append_action(cmp_w, {"action_type": "RESOLVED",
                             "occurred_at": "2026-05-20T00:00:00Z",
                             "summary": "解決"})
assert s == 201, (s, b)
s, b = old_transition(cmp_w, "close")
h.check("COV06-M06 old-path close succeeds after resolution",
        s == 200, f"{s} {b}")
a = actions_of(cmp_w)
d = detail(cmp_w)
h.check("COV06-M06 operational CLOSED keeps derived statutory RESOLVED",
        d["status"] == "CLOSED" and a["derived_status"] == "RESOLVED",
        f"status={d['status']} derived={a['derived_status']}")

h.finish()
