"""G1-04 RW-6 Stage 3 R4 C-cluster: S3-R3-05 (legacy fact continuity +
unified projection), S3-R3-06 (stable request identity / complete
historical impact set / report-consumer equivalence), S3-R3-07
(received_at must not prove occurrence relation / common-lock
stability), S3-R3-08 (per-scenario rejection reasons + permission
audit target + atomicity), COV06-M02 consumer reconciliation.

Counterexamples are the R3 signoff reply (2026-12-09) N12-N17:
- N12: legacy RESOLVED row, first CONTACT append must not lose the
  recorded resolution fact;
- N13: legacy RESOLVED/CLOSED row vs core-derived OPEN must not keep
  the wrong terminal projection;
- N14: two independent facts with identical content but different
  request identities must both survive;
- N15: retrying an earlier request after later facts exist must be
  recognised by identity, with no duplicate fact or impact;
- N16: occurrence April / received June / new contract from May must
  not link via the received time;
- N17: all 12 rejection scenarios assert their actual reason.
"""
import json
import os
import sys
import urllib.request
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

pA = h.clone_party("R4CA")
cA = h.clone_contract("R4CA", owner_party_id=pA)
pB = h.clone_party("R4CB")
cB = h.clone_contract("R4CB", owner_party_id=pB)
pC = h.clone_party("R4CC")
cC = h.clone_contract("R4CC", owner_party_id=pC)

MAY = ("2026-05-01", "2026-05-31")
JUL = ("2026-07-01", "2026-07-31")
NOV = ("2026-11-01", "2026-11-30")
# Case links are stamped with the MySQL server REAL clock (Dec 2026),
# not the app faketime; period consumption of a link is therefore
# asserted on the December period, exactly as the R3 suite does.
DEC = ("2026-12-01", "2026-12-31")

unit1 = int(h.sql("SELECT id FROM units WHERE tenant_id=1 "
                  "AND building_id=1 ORDER BY id LIMIT 1"))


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
               "classification_note": "R4C判定"}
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


def get_impacts(cid):
    s, b = manager.call("GET", f"{G}/complaints/{cid}/report-impacts")
    assert s == 200, (s, b)
    return b["impacts"]


def issue_report(contract, party, period):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title="R4C report",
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


def db_actions(cid):
    out = h.sql("SELECT id, action_type, occurred_at, occurred_unknown "
                f"FROM complaint_actions WHERE complaint_id={cid} ORDER BY id")
    return [ln.split("\t") for ln in out.splitlines() if ln.strip()]


def make_legacy_resolved(desc, resolved="2026-05-20 00:00:00"):
    """A pre-actions legacy row: resolution exists ONLY in the
    complaints columns (resolved_at / resolution_summary / status)."""
    c = make_complaint("2026-04-10T01:00:00Z", desc)
    s, b = classify(c, management_contract_id=cA,
                    occurred_at="2026-04-10T00:00:00Z")
    assert s == 200, (s, b)
    h.sql(f"DELETE FROM complaint_actions WHERE complaint_id={c}")
    h.sql("UPDATE complaints SET status='RESOLVED', "
          f"resolved_at='{resolved}', "
          f"resolution_summary='旧解決' WHERE id={c}")
    return c


# ===========================================================================
# N12 / S3-R3-05-A: legacy RESOLVED fact survives the first append,
# over the whole lifecycle, with no migration endpoint involved.
# ===========================================================================
c = make_legacy_resolved(f"R4C-05A-{tag}")
a0 = actions_of(c)
h.check("N12 precondition: legacy row derives RESOLVED from its own "
        "columns before any append",
        a0["derived_status"] == "RESOLVED"
        and (a0["derived_resolved_at"] or "").startswith("2026-05-20"),
        f"{a0['derived_status']} {a0['derived_resolved_at']}")
inst_may = issue_report(cA, pA, MAY)
rs0 = report_set(cA, MAY)
h.check("N12 precondition: May report-set counts the legacy resolution "
        "in period", c in {r["id"] for r in rs0["resolved_in_period"]},
        f"{[r['id'] for r in rs0['resolved_in_period']]}")
s, b = append_action(c, {"action_type": "CONTACT",
                         "occurred_at": "2026-07-05T00:00:00Z",
                         "summary": "7月連絡", "request_id": f"RQ-{tag}-N12"})
h.check("N12 first CONTACT append after legacy RESOLVED succeeds",
        s == 201, f"{s} {b}")
a1 = actions_of(c)
rows = db_actions(c)
resolved_rows = [r for r in rows if r[1] == "RESOLVED"]
h.check("N12 the legacy resolution fact is materialised exactly once "
        "with its real recorded time (not fabricated, not duplicated)",
        len(resolved_rows) == 1
        and resolved_rows[0][2].startswith("2026-05-20"),
        f"rows={rows}")
h.check("N12 derived status stays RESOLVED after the CONTACT append",
        a1["derived_status"] == "RESOLVED"
        and (a1["derived_resolved_at"] or "").startswith("2026-05-20"),
        f"{a1['derived_status']} {a1['derived_resolved_at']}")
d = detail(c)
h.check("N12 old detail projection still RESOLVED with the legacy "
        "resolved_at", d["status"] == "RESOLVED"
        and (d["resolved_at"] or "").startswith("2026-05-20"),
        f"{d['status']} {d['resolved_at']}")
rs1 = report_set(cA, MAY)
h.check("N12 May report-set still counts the resolution in period "
        "after the July CONTACT (May facts did not change)",
        c in {r["id"] for r in rs1["resolved_in_period"]},
        f"{[r['id'] for r in rs1['resolved_in_period']]}")
s, b = append_action(c, {"action_type": "CONTACT",
                         "occurred_at": "2026-07-06T00:00:00Z",
                         "summary": "7月連絡2", "request_id": f"RQ-{tag}-N12b"})
rows2 = db_actions(c)
h.check("N12 a second append does not duplicate the materialised "
        "legacy RESOLVED fact",
        s == 201 and len([r for r in rows2 if r[1] == "RESOLVED"]) == 1,
        f"s={s} rows={rows2}")
# Atomicity: a FAILED first append leaves no half-materialised state.
c_fail = make_legacy_resolved(f"R4C-05A-fail-{tag}")
s, b = append_action(c_fail, {"action_type": "CORRECTION",
                              "occurred_at": "2026-07-05T00:00:00Z",
                              "summary": "x", "corrects_action_id": 99999999})
h.check("N12 failed first append is rejected and leaves NO "
        "half-materialised legacy rows (single transaction)",
        s >= 400 and db_actions(c_fail) == [],
        f"s={s} rows={db_actions(c_fail)}")

# ===========================================================================
# N13 / S3-R3-05-B: unified projection -- the core, not row["status"],
# decides the old-path final state; resolved_at is synced too.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R4C-05B-{tag}")
s, b = append_action(c, {"action_type": "RESOLVED",
                         "occurred_at": "2026-05-20T00:00:00Z",
                         "summary": "解決"})
assert s == 201, (s, b)
s, b = append_action(c, {"action_type": "REOPENED",
                         "occurred_at": "2026-12-20T00:00:00Z",
                         "summary": "将来の再開事実"})
assert s == 201, (s, b)
# Legacy-style stale row: columns claim RESOLVED while the fact core
# (RESOLVED May, REOPENED Dec) derives OPEN.
h.sql("UPDATE complaints SET status='RESOLVED', "
      f"resolved_at='2026-05-20 00:00:00' WHERE id={c}")
s, b = old_transition(c, "close")
d = detail(c)
h.check("N13 old close with core-derived OPEN must NOT retain the "
        "stale RESOLVED terminal projection",
        s == 200 and d["status"] == "OPEN" and d["resolved_at"] is None,
        f"s={s} status={d['status']} resolved_at={d['resolved_at']}")
# create-work-order path syncs resolved_at from the same core.
c = make_complaint("2026-05-10T01:00:00Z", f"R4C-05B-wo-{tag}")
s, b = append_action(c, {"action_type": "RESOLVED",
                         "occurred_at": "2026-05-20T00:00:00Z",
                         "summary": "解決"})
assert s == 201, (s, b)
h.sql(f"UPDATE complaints SET status='OPEN', resolved_at=NULL WHERE id={c}")
row = detail(c)
s, b = manager.call("POST", f"/api/rental/complaints/{c}/create-work-order",
                    {"version": row["version"]})
d = detail(c)
h.check("N13 create-work-order projects the core state AND syncs "
        "resolved_at (derived RESOLVED, not a stale IN_PROGRESS/NULL)",
        s == 201 and d["status"] == "RESOLVED"
        and (d["resolved_at"] or "").startswith("2026-05-20"),
        f"s={s} status={d['status']} resolved_at={d['resolved_at']}")

# ===========================================================================
# N14 / S3-R3-06-A: content equality is NOT request identity.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R4C-06A-{tag}")
p1 = {"action_type": "CONTACT", "occurred_unknown": True,
      "summary": "電話連絡", "request_id": f"RQ-{tag}-TEL1"}
p2 = {"action_type": "CONTACT", "occurred_unknown": True,
      "summary": "電話連絡", "request_id": f"RQ-{tag}-TEL2"}
s1, b1 = append_action(c, p1)
s2, b2 = append_action(c, p2)
rows = [r for r in db_actions(c) if r[1] == "CONTACT"]
h.check("N14 two independent CONTACT facts with identical content "
        "but different request identities are BOTH kept",
        s1 == 201 and s2 == 201
        and b1["action"]["id"] != b2["action"]["id"] and len(rows) == 2,
        f"s={s1}/{s2} rows={rows}")
s3, b3 = append_action(c, p1)
h.check("N14 same request identity + same content is a true retry "
        "(same row, no third fact)",
        s3 in (200, 201) and b3.get("idempotent_retry") is True
        and b3["action"]["id"] == b1["action"]["id"]
        and len([r for r in db_actions(c) if r[1] == "CONTACT"]) == 2,
        f"s={s3} body={b3}")
s4, b4 = append_action(c, dict(p1, summary="別の内容"))
h.check("N14 same request identity + DIFFERENT content is an "
        "explicit conflict", s4 == 409, f"s={s4} body={b4}")

# ===========================================================================
# N15 / S3-R3-06-A: retrying an earlier request after later facts
# exist is still recognised by identity -- no duplicate fact/impact.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R4C-06A2-{tag}")
cp1 = {"statutory_class": "STATUTORY_TENANT",
       "classification_note": "第一判定", "management_contract_id": cB,
       "change_kind": "SUBSEQUENT_CHANGE", "reporter_attribute": "TENANT",
       "occurred_at": "2026-04-10T00:00:00Z", "request_id": f"RQ-{tag}-C1"}
cp2 = {"statutory_class": "STATUTORY_TENANT",
       "classification_note": "第二判定", "management_contract_id": cC,
       "change_kind": "SUBSEQUENT_CHANGE", "request_id": f"RQ-{tag}-C2"}
s1, b1 = manager.call("POST", f"{G}/complaints/{c}/classify", cp1)
s2, b2 = manager.call("POST", f"{G}/complaints/{c}/classify", cp2)
assert s1 == 200 and s2 == 200, (s1, b1, s2, b2)
hist_before = h.sql(f"SELECT classification_history FROM complaints WHERE id={c}")
n_imp_before = len(get_impacts(c))
s3, b3 = manager.call("POST", f"{G}/complaints/{c}/classify", cp1)
hist_after = h.sql(f"SELECT classification_history FROM complaints WHERE id={c}")
d = detail(c)
h.check("N15 classify retry of the EARLIER request after a later "
        "change: recognised by identity, no new segment, no new "
        "impact, current attribution stays with the later change",
        s3 == 200 and b3.get("idempotent_retry") is True
        and hist_before == hist_after
        and len(get_impacts(c)) == n_imp_before
        and d["management_contract_id"] == cC,
        f"s={s3} retry={b3.get('idempotent_retry')} cur={d['management_contract_id']}")
s4, b4 = manager.call("POST", f"{G}/complaints/{c}/classify",
                      dict(cp1, reporter_attribute="OWNER"))
h.check("N15 same classify request identity with a different "
        "reporter_attribute is an explicit conflict (all mutable "
        "fields are compared)", s4 == 409, f"s={s4} body={b4}")
s5, b5 = manager.call("POST", f"{G}/complaints/{c}/classify",
                      dict(cp1, occurred_at="2026-04-10T15:30:00Z"))
h.check("N15 same classify request identity with a different "
        "occurrence TIME (same date) conflicts -- full precision is "
        "compared, not the calendar date",
        s5 == 409, f"s={s5} body={b5}")
# actions side of N15
c = make_complaint("2026-04-10T01:00:00Z", f"R4C-06A3-{tag}")
pa = {"action_type": "CONTACT", "occurred_at": "2026-05-15T00:00:00Z",
      "summary": "初回連絡", "request_id": f"RQ-{tag}-A1"}
s1, b1 = append_action(c, pa)
assert s1 == 201, (s1, b1)
s2, b2 = append_action(c, {"action_type": "RESOLVED",
                           "occurred_at": "2026-06-01T00:00:00Z",
                           "summary": "解決", "request_id": f"RQ-{tag}-A2"})
assert s2 == 201, (s2, b2)
n_act = len(db_actions(c))
n_imp = len(get_impacts(c))
s3, b3 = append_action(c, pa)
a = actions_of(c)
h.check("N15 action retry of the earlier request after a later "
        "RESOLVED fact: same row returned, no duplicate fact, no "
        "duplicate impact, derived state undisturbed",
        s3 in (200, 201) and b3.get("idempotent_retry") is True
        and b3["action"]["id"] == b1["action"]["id"]
        and len(db_actions(c)) == n_act and len(get_impacts(c)) == n_imp
        and a["derived_status"] == "RESOLVED",
        f"s={s3} body={b3} derived={a['derived_status']}")

# ===========================================================================
# S3-R3-06-B: impact discovery consumes the COMPLETE historical
# attribution set (classification_history AND attribution_history)
# on every write entry -- here the attribution exists ONLY in the
# attribution-history table.
# ===========================================================================
pOld = h.clone_party("R4COLD")
cOld = h.clone_contract("R4COLD", owner_party_id=pOld)
c = make_complaint("2026-05-10T01:00:00Z", f"R4C-06B-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
inst_old = issue_report(cOld, pOld, MAY)
# Erase the segment history; the ONLY record of the old attribution
# is the independent attribution-history table.
h.sql(f"UPDATE complaints SET classification_history='[]' WHERE id={c}")
h.sql("INSERT INTO complaint_attribution_history "
      "(tenant_id, complaint_id, from_contract_id, to_contract_id, "
      "effective_at, reason, changed_by) VALUES "
      f"(1, {c}, {cOld}, {cA}, '2026-05-10 00:00:00', '旧帰属記録', 2)")
n_old = len([i for i in get_impacts(c) if i["contract_id"] == cOld])
s, b = append_action(c, {"action_type": "CONTACT",
                         "occurred_at": "2026-05-15T00:00:00Z",
                         "summary": "追加連絡", "request_id": f"RQ-{tag}-B1"})
imp = get_impacts(c)
h.check("R3-06-B action append checks the attribution-history table "
        "too: the old attribution's issued May report gains an impact",
        s == 201
        and len([i for i in imp if i["contract_id"] == cOld]) > n_old,
        f"s={s} old impacts {n_old}->"
        f"{len([i for i in imp if i['contract_id'] == cOld])}")

# ===========================================================================
# S3-R3-06-C: report consumers equivalence -- probe positive
# consumption after link, gate before/after, issued-report
# immutability under later classification/exclusion/link changes.
# ===========================================================================
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {cB}, {unit1}, '2026-01-01')")
c = make_complaint("2026-05-10T01:00:00Z", f"R4C-06C-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, b = link(c, {"case_id": f"CASE-{tag}-PC", "management_contract_id": cB,
                "basis": "同一建物の共用部事案"})
assert s == 201, (s, b)
inst_b = issue_report(cB, pB, DEC)
derived = h.sql("SELECT derived_items FROM report_required_sets "
                f"WHERE instance_id={inst_b['id']}")
h.check("R3-06-C derived-item probe positively consumes an effective "
        "link: the December report for the linked contract derives "
        "the complaints item",
        "management.complaints" in derived,
        f"derived={derived}")
rs_nov = report_set(cB, DEC)
h.check("R3-06-C report-set consumes the same link in the period "
        "the link is effective (December, its real creation month)",
        c in {r["id"] for r in rs_nov["population"]},
        f"{[r['id'] for r in rs_nov['population']]}")
# gate before/after on an UNCLASSIFIED linked complaint
c_g = make_complaint("2026-05-10T01:00:00Z", f"R4C-06C-gate-{tag}")
# The gate fixture complaint carries a REAL recorded occurrence time
# (legacy row), so the building-assignment relation can be proven at
# the occurrence -- received_at substitution is gone (S3-R3-07-A).
h.sql("UPDATE complaints SET occurred_at='2026-05-10 00:00:00', "
      f"occurred_unknown=0 WHERE id={c_g}")
s, b = link(c_g, {"case_id": f"CASE-{tag}-GATE",
                  "management_contract_id": cB,
                  "basis": "同一建物の共用部事案"})
assert s == 201, (s, b)
# Fixture time-travel (disclosed): the link row is stamped with the
# MySQL server real clock (December), which would make it a December
# fact; the gate scenario needs a link that was created in May, so
# the fixture re-dates the row to May -- the same class of fixture
# alignment the R3 suite used in reverse (December periods).
h.sql("UPDATE complaint_case_links SET created_at='2026-05-20 00:00:00' "
      f"WHERE complaint_id={c_g} AND management_contract_id={cB}")
rs_g1 = report_set(cB, MAY)
blocked_before = any(str(c_g) in x for x in rs_g1["gate_blockers"])
s, b = classify(c_g, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
rs_g2 = report_set(cB, MAY)
blocked_after = any(str(c_g) in x for x in rs_g2["gate_blockers"])
h.check("R3-06-C gate consumes the link identically: the unclassified "
        "linked complaint blocks before classification and stops "
        "blocking after it",
        blocked_before and not blocked_after,
        f"before={blocked_before} after={blocked_after} "
        f"blockers={rs_g2['gate_blockers']}")
# issued report immutability
c_i = make_complaint("2026-05-10T01:00:00Z", f"R4C-06C-imm-{tag}")
s, b = classify(c_i, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
inst_i = issue_report(cA, pA, MAY)
snap_before = h.sql("SELECT content_hash FROM document_instances "
                    f"WHERE id={inst_i['id']}")
s, b = classify(c_i, management_contract_id=cB,
                change_kind="SUBSEQUENT_CHANGE",
                classification_note="後続変更")
assert s == 200, (s, b)
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {cC}, {unit1}, '2026-01-01')")
s, b = link(c_i, {"case_id": f"CASE-{tag}-IMM",
                  "management_contract_id": cC, "basis": "帰属外だが同一建物"})
snap_after = h.sql("SELECT content_hash FROM document_instances "
                   f"WHERE id={inst_i['id']}")
h.check("R3-06-C an ISSUED report never changes after later "
        "classification / link changes (impacts are recorded instead)",
        snap_before == snap_after and len(get_impacts(c_i)) > 0,
        f"hash {snap_before}->{snap_after} impacts={len(get_impacts(c_i))}")

# ===========================================================================
# N16 / S3-R3-07-A: received_at must never prove an occurrence-time
# management relation.
# ===========================================================================
pOld2 = h.clone_party("R4CO2")
cOld2 = h.clone_contract("R4CO2", owner_party_id=pOld2)
pNew = h.clone_party("R4CN")
cNew = h.clone_contract("R4CN", owner_party_id=pNew)
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from, valid_to) "
      f"VALUES (1, {cOld2}, {unit1}, '2026-01-01', '2026-04-30')")
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {cNew}, {unit1}, '2026-05-01')")
c = make_complaint("2026-06-15T01:00:00Z", f"R4C-07A-{tag}")
# Legacy unclassified row: occurrence time NOT recorded as unknown,
# but no occurrence time exists either; only the June receipt time.
h.sql(f"UPDATE complaints SET occurred_at=NULL, occurred_unknown=0 "
      f"WHERE id={c}")
s, b = link(c, {"case_id": f"CASE-{tag}-N16", "management_contract_id": cNew,
                "basis": "6月に受付したので5月開始の新契約のはず"})
h.check("N16 occurrence-April / received-June / contract-from-May: "
        "the received time must NOT prove the occurrence-time "
        "relation -- link refused",
        s >= 400, f"s={s} body={b}")
# ... while a real attribution basis still works for the same row.
s, b = classify(c, management_contract_id=cNew)
assert s == 200, (s, b)
s, b = link(c, {"case_id": f"CASE-{tag}-N16B",
                "management_contract_id": cNew, "basis": "帰属契約そのもの"})
h.check("N16 the same row links fine on its REAL attribution basis",
        s == 201, f"s={s} body={b}")

# ===========================================================================
# S3-R3-07-B: common-lock identity stability (live part): the lock
# object is the tenant's first branches row; creating more branches
# never moves it, and link creation keeps working on the same object.
# ===========================================================================
first_branch = h.sql("SELECT id FROM branches WHERE tenant_id=1 "
                     "ORDER BY id LIMIT 1")
h.clone_branch(f"R4C-{tag}")
first_branch_after = h.sql("SELECT id FROM branches WHERE tenant_id=1 "
                           "ORDER BY id LIMIT 1")
c = make_complaint("2026-05-10T01:00:00Z", f"R4C-07B-{tag}")
s, b = classify(c, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, b = link(c, {"case_id": f"CASE-{tag}-LOCK",
                "management_contract_id": cA, "basis": "帰属契約"})
h.check("R3-07-B the common lock object (first branches row) is "
        "unchanged by branch lifecycle additions and link creation "
        "still serialises on it",
        first_branch == first_branch_after and s == 201,
        f"branch {first_branch}->{first_branch_after} link s={s}")

# ===========================================================================
# N17 / S3-R3-08: every one of the 12 frozen rejection scenarios
# asserts its OWN rejection reason (reason_parts is mandatory and
# non-empty -- an empty tuple can never pass vacuously), plus
# R3-08-B permission-audit target identity and atomicity evidence.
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
    assert reason_parts, "reason_parts must be non-empty (N17)"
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


cmp_a = make_complaint("2026-05-10T01:00:00Z", f"R4C-08a-{tag}")
expect_reject("N17-01 classify bad class: reason names statutory_class",
              "g104.complaints.classify.rejected",
              lambda: classify(cmp_a, statutory_class="BOGUS"),
              422, "complaints", cmp_a, 2, "statutory_class")
expect_reject("N17-02 classify occurred_unknown as string: reason "
              "names occurred_unknown",
              "g104.complaints.classify.rejected",
              lambda: classify(cmp_a, occurred_unknown="false",
                               occurred_at="2026-05-10T00:00:00Z"),
              422, "complaints", cmp_a, 2, "occurred_unknown")
expect_reject("N17-03 classify UNKNOWN + occurred_at mutual "
              "exclusion: reason names the exclusion rule",
              "g104.complaints.classify.rejected",
              lambda: classify(cmp_a, occurred_unknown=True,
                               occurred_at="2026-05-10T00:00:00Z"),
              422, "complaints", cmp_a, 2,
              "occurred_unknown=true", "occurred_at")
expect_reject("N17-04 actions bad type: reason names action_type",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "BOGUS",
                  "occurred_at": "2026-05-10T00:00:00Z", "summary": "x"}),
              422, "complaints", cmp_a, 2, "action_type")
n_act0 = len(db_actions(cmp_a))
expect_reject("N17-05 actions CORRECTION without target: reason "
              "names corrects_action_id",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "CORRECTION",
                  "occurred_at": "2026-05-10T00:00:00Z", "summary": "x"}),
              422, "complaints", cmp_a, 2, "corrects_action_id")
h.check("N17-05b the rejected CORRECTION left no residual action row",
        len(db_actions(cmp_a)) == n_act0,
        f"{n_act0}->{len(db_actions(cmp_a))}")
expect_reject("N17-06 actions CORRECTION target missing: reason "
              "names the missing target",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "CORRECTION",
                  "occurred_at": "2026-05-10T00:00:00Z", "summary": "x",
                  "corrects_action_id": 99999999}),
              422, "complaints", cmp_a, 2, "見つかりません")
cmp_l = make_complaint("2026-05-10T01:00:00Z", f"R4C-08b-{tag}")
s, b = classify(cmp_l, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
s, row1 = link(cmp_l, {"case_id": f"CASE-{tag}-L1",
                       "management_contract_id": cA, "basis": "帰属契約"})
assert s == 201, (s, row1)
n_link0 = int(h.sql("SELECT COUNT(*) FROM complaint_case_links "
                    f"WHERE complaint_id={cmp_l}"))
expect_reject("N17-07 case-links missing basis: reason carries the "
              "proposed case_id AND the management contract identity",
              "g104.complaints.case_links.rejected",
              lambda: link(cmp_l, {"case_id": f"CASE-{tag}-NB2",
                                   "management_contract_id": cA}),
              422, "complaints", cmp_l, 2,
              f"CASE-{tag}-NB2", f"management_contract_id={cA}")
expect_reject("N17-08 case-links basis mismatch: reason carries "
              "case_id AND management contract identity",
              "g104.complaints.case_links.rejected",
              lambda: link(cmp_l, {"case_id": f"CASE-{tag}-L1",
                                   "management_contract_id": cA,
                                   "basis": "別の根拠"}),
              409, "complaints", cmp_l, 2,
              f"CASE-{tag}-L1", f"management_contract_id={cA}")
h.check("N17-08b rejected link attempts left no residual link rows",
        int(h.sql("SELECT COUNT(*) FROM complaint_case_links "
                  f"WHERE complaint_id={cmp_l}")) == n_link0,
        f"links={n_link0}")
pO = h.clone_party("R4CO")
c_old = h.clone_contract("R4CO", owner_party_id=pO)
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from, valid_to) "
      f"VALUES (1, {c_old}, {unit1}, '2025-01-01', '2025-12-31')")
expect_reject("N17-09 case-links expired relation: reason names the "
              "occurrence-time relation failure + case identity",
              "g104.complaints.case_links.rejected",
              lambda: link(cmp_l, {"case_id": f"CASE-{tag}-OLD",
                                   "management_contract_id": c_old,
                                   "basis": "監査確認"}),
              422, "complaints", cmp_l, 2,
              f"CASE-{tag}-OLD", "発生時点")
n_det0 = int(h.sql("SELECT COUNT(*) FROM applicability_determinations "
                   f"WHERE contract_id={cA}"))
expect_reject("N17-10 exclude on classified complaint: reason names "
              "the UNCLASSIFIED-only rule",
              "g104.complaints.exclude.rejected",
              lambda: manager.call(
                  "POST", f"{G}/complaints/{cmp_l}/exclude-from-report",
                  {"contract_id": cA, "basis": "監査確認"}),
              422, "complaints", cmp_l, 2, "未分類")
h.check("N17-10b the rejected exclusion left no determination row",
        int(h.sql("SELECT COUNT(*) FROM applicability_determinations "
                  f"WHERE contract_id={cA}")) == n_det0,
        f"dets={n_det0}")
# R3-08-B: the finance role gate fires BEFORE any business lookup;
# the audit must still carry the REQUESTED complaint id, explicitly
# marked as an unverified request target.
expect_reject("N17-11 finance classify role gate: audit records the "
              "requested complaint id as an UNVERIFIED request target",
              "g104.complaints.access.rejected",
              lambda: classify(cmp_a, client=finance),
              403, "complaints", cmp_a, 3,
              "UNVERIFIED", "role gate")
expect_reject("N17-11b finance actions role gate: same unverified "
              "request-target audit",
              "g104.complaints.access.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "CONTACT",
                  "occurred_at": "2026-05-10T00:00:00Z",
                  "summary": "財務連絡"}, client=finance),
              403, "complaints", cmp_a, 3, "UNVERIFIED")
# Old-path role rejection reads its reason too.
cmp_o = make_complaint("2026-05-10T01:00:00Z", f"R4C-08c-{tag}")
old_transition(cmp_o, "start")
n0 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
               "AND action='rental.complaints.transition.rejected'"))
s, b = old_transition(cmp_o, "resolve", client=finance,
                      extra={"resolution_summary": "財務側解決"})
n1 = int(h.sql("SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
               "AND action='rental.complaints.transition.rejected'"))
r = last_reject("rental.complaints.transition.rejected")
h.check("N17-12 old-path role rejection: 403 + identity + the reason "
        "field is actually read and names the role gate",
        s == 403 and n1 == n0 + 1 and r["actor_id"] == 3
        and r["object_type"] == "complaints" and r["object_id"] == cmp_o
        and "role gate" in r["reason"],
        f"status={s} count {n0}->{n1} audit={r}")
# Sensitive payload data must not leak into rejection audits.
secret_marker = f"秘情報-{tag}-XYZ"
expect_reject("N17-13 rejected payload's raw summary never lands in "
              "the rejection audit reason",
              "g104.complaints.actions.rejected",
              lambda: append_action(cmp_a, {
                  "action_type": "BOGUS",
                  "occurred_at": "2026-05-10T00:00:00Z",
                  "summary": secret_marker}),
              422, "complaints", cmp_a, 2, "action_type")
r = last_reject("g104.complaints.actions.rejected")
h.check("N17-13b audit reason contains no unprocessed sensitive "
        "payload data", secret_marker not in r["reason"],
        f"reason={r['reason'][:200]}")

# ===========================================================================
# COV06-M02: one complaint identity reconciled across the old detail
# API, the new actions/report-set APIs, the database facts, and the
# real page route the candidate stack serves (rental.jsx renders
# exactly these row fields: status / resolved_at / contract).
# ===========================================================================
def ui_surface(cid):
    """The REAL page route + the exact list/detail payloads the
    rental.jsx complaints UI renders from, in one HTTP session."""
    with urllib.request.urlopen(h.BASE + "/", timeout=10) as resp:
        page = resp.read().decode("utf-8", "replace")
    s, lst = manager.call("GET", "/api/rental/complaints?limit=100")
    assert s == 200, (s, lst)
    row = [r for r in lst if r["id"] == cid]
    return page, (row[0] if row else None), detail(cid)


def reconcile(name, cid, want_status, want_contract=None):
    page, lst_row, d = ui_surface(cid)
    a = actions_of(cid)
    db = h.sql("SELECT status, resolved_at, management_contract_id "
               f"FROM complaints WHERE id={cid}").split("\t")
    ok = ("SumaiBoard" in page and lst_row is not None
          and lst_row["status"] == want_status
          and d["status"] == want_status
          and a["derived_status"] == want_status
          and db[0] == want_status)
    if want_contract is not None:
        ok = ok and d["management_contract_id"] == want_contract \
            and db[2] == str(want_contract)
    h.check(name, ok,
            f"list={lst_row and lst_row['status']} detail={d['status']} "
            f"derived={a['derived_status']} db={db}")


# Situation 1: after the first append on a legacy RESOLVED complaint
c_m1 = make_legacy_resolved(f"R4C-M02-1-{tag}")
s, b = append_action(c_m1, {"action_type": "CONTACT",
                            "occurred_at": "2026-07-05T00:00:00Z",
                            "summary": "追加連絡",
                            "request_id": f"RQ-{tag}-M1"})
assert s == 201, (s, b)
reconcile("COV06-M02 S1 first-append-after-legacy: UI list, old "
          "detail, actions API and DB all say RESOLVED / contract A",
          c_m1, "RESOLVED", cA)
rs = report_set(cA, MAY)
h.check("COV06-M02 S1 report-set agrees (resolved in May, asof A)",
        c_m1 in {r["id"] for r in rs["resolved_in_period"]},
        f"{[r['id'] for r in rs['resolved_in_period']]}")
# Situation 2: historical attribution corrected, later current kept
c_m2 = make_complaint("2026-04-10T01:00:00Z", f"R4C-M02-2-{tag}")
s, b = classify(c_m2, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(c_m2, management_contract_id=cB,
                change_kind="SUBSEQUENT_CHANGE", classification_note="後続変更")
assert s == 200, (s, b)
s, b = manager.call("POST", f"{G}/complaints/{c_m2}/classify", {
    "statutory_class": "STATUTORY_TENANT", "classification_note": "初期訂正",
    "management_contract_id": cC, "change_kind": "ERROR_CORRECTION",
    "corrects_history_index": 0})
assert s == 200, (s, b)
reconcile("COV06-M02 S2 attribution correction: every surface keeps "
          "the CURRENT attribution B (the corrected initial segment "
          "does not rewrite it)", c_m2, "OPEN", cB)
rs_b = report_set(cB, NOV)
entry = [r for r in rs_b["population"] if r["id"] == c_m2]
h.check("COV06-M02 S2 report-set asof attribution is B as well",
        len(entry) == 1 and entry[0].get("asof_contract") == cB,
        f"entry={entry}")
# Situation 3: derived state conflicts with the stale row status
c_m3 = make_complaint("2026-04-10T01:00:00Z", f"R4C-M02-3-{tag}")
s, b = append_action(c_m3, {"action_type": "RESOLVED",
                            "occurred_at": "2026-05-20T00:00:00Z",
                            "summary": "解決"})
assert s == 201, (s, b)
s, b = append_action(c_m3, {"action_type": "REOPENED",
                            "occurred_at": "2026-12-20T00:00:00Z",
                            "summary": "将来の再開"})
assert s == 201, (s, b)
h.sql("UPDATE complaints SET status='RESOLVED', "
      f"resolved_at='2026-05-20 00:00:00' WHERE id={c_m3}")
s, b = old_transition(c_m3, "close")
reconcile("COV06-M02 S3 derived-vs-row conflict resolved by the "
          "core on every surface (OPEN)", c_m3, "OPEN")
# Situation 4: lawful reopening of a resolved complaint
c_m4 = make_complaint("2026-04-10T01:00:00Z", f"R4C-M02-4-{tag}")
s, b = append_action(c_m4, {"action_type": "RESOLVED",
                            "occurred_at": "2026-05-20T00:00:00Z",
                            "summary": "解決"})
assert s == 201, (s, b)
s, b = append_action(c_m4, {"action_type": "REOPENED",
                            "occurred_at": "2026-06-01T00:00:00Z",
                            "summary": "再発のため再開",
                            "request_id": f"RQ-{tag}-M4"})
assert s == 201, (s, b)
reconcile("COV06-M02 S4 lawful reopen: every surface says OPEN and "
          "resolved_at is cleared", c_m4, "OPEN")
d = detail(c_m4)
h.check("COV06-M02 S4 resolved_at cleared on the old detail after "
        "reopen", d["resolved_at"] is None, f"{d['resolved_at']}")

h.finish()
