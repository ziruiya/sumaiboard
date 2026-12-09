"""G1-04 RW-6 Stage 3 sub-batch E (FIX-E report consumption):
COV04-M02 (classification/attribution resolved as of the report target
period; subsequent change vs original-error correction distinguished),
COV04-M03 (unknown occurrence time stays unknown -- never attributed to
a period via registration/receipt time), COV04-M05 (in-period /
period-end / current status kept distinct), COV04-M06 (unified issued-
report impact detection with a persistent, queryable disposition).
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()     # executive
manager = h.demo(2)   # manager
G = h.G104
tag = uuid.uuid4().hex[:6]

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")

pA = h.clone_party("S3EA")
cA = h.clone_contract("S3EA", owner_party_id=pA)
pB = h.clone_party("S3EB")
cB = h.clone_contract("S3EB", owner_party_id=pB)

MAY = ("2026-05-01", "2026-05-31")
NOV = ("2026-11-01", "2026-11-30")


def make_complaint(received_at, desc):
    s, b = manager.call("POST", "/api/rental/complaints", {
        "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
        "description": desc, "assigned_user_id": 2,
        "received_at": received_at,
    })
    assert s == 201, (s, b)
    return b["id"]


def classify(cid, **kw):
    payload = {"statutory_class": "STATUTORY_TENANT",
               "classification_note": "S3E判定"}
    payload.update(kw)
    return manager.call("POST", f"{G}/complaints/{cid}/classify", payload)


def report_set(contract, period):
    s, b = manager.call(
        "GET", f"{G}/complaints/report-set?contract_id={contract}"
               f"&period_start={period[0]}&period_end={period[1]}")
    assert s == 200, (s, b)
    return b


def pop_ids(rs):
    return {r["id"] for r in rs["population"]}


def find_entry(rs, cid):
    for key in ("population", "new_in_period", "carried_open",
                "continued", "resolved_in_period"):
        for row in rs.get(key, []):
            if row["id"] == cid:
                return row
    return None


# ---------------------------------------------------------------------------
# COV04-M02 subsequent change: re-attribution AFTER the May period must
# not rewrite May's historical set; it takes effect for current periods.
# ---------------------------------------------------------------------------
cmp1 = make_complaint("2026-05-10T01:00:00Z", f"S3E-M02-sub-{tag}")
s, b = classify(cmp1, management_contract_id=cA,
                occurred_at="2026-05-10T00:00:00Z")
assert s == 200, (s, b)
h.check("S3E-M02 setup: complaint in contract A May population",
        cmp1 in pop_ids(report_set(cA, MAY)))

s, b = classify(cmp1, management_contract_id=cB,
                classification_note="後続変更で契約Bへ",
                change_kind="SUBSEQUENT_CHANGE")
h.check("S3E-M02 subsequent-change classify is accepted (change_kind)",
        s == 200, f"{s} {b}")
h.check("S3E-M02 subsequent re-attribution keeps May set of A (as-of)",
        cmp1 in pop_ids(report_set(cA, MAY)))
h.check("S3E-M02 subsequent re-attribution does not backfill May set of B",
        cmp1 not in pop_ids(report_set(cB, MAY)))
h.check("S3E-M02 subsequent re-attribution applies to the current period of B",
        cmp1 in pop_ids(report_set(cB, NOV)))

# ---------------------------------------------------------------------------
# COV04-M02 error correction: an original-error correction DOES rewrite
# the historical attribution (it states the fact was always so).
# ---------------------------------------------------------------------------
cmp2 = make_complaint("2026-05-12T01:00:00Z", f"S3E-M02-cor-{tag}")
s, b = classify(cmp2, management_contract_id=cA,
                occurred_at="2026-05-12T00:00:00Z")
assert s == 200, (s, b)
s, b = classify(cmp2, management_contract_id=cB,
                classification_note="原帰属は誤記",
                change_kind="ERROR_CORRECTION")
h.check("S3E-M02 error-correction classify is accepted (change_kind)",
        s == 200, f"{s} {b}")
h.check("S3E-M02 error correction removes the complaint from A May set",
        cmp2 not in pop_ids(report_set(cA, MAY)))
h.check("S3E-M02 error correction places the complaint in B May set",
        cmp2 in pop_ids(report_set(cB, MAY)))

# ---------------------------------------------------------------------------
# COV04-M03: unknown occurrence time stays unknown. It must not be
# attributed to the May period (nor any period) via receipt time; it is
# surfaced separately as an unknown-time investigation item.
# ---------------------------------------------------------------------------
cmp3 = make_complaint("2026-05-15T01:00:00Z", f"S3E-M03-{tag}")
s, b = classify(cmp3, management_contract_id=cA, occurred_unknown=True)
assert s == 200, (s, b)
rs3 = report_set(cA, MAY)
h.check("S3E-M03 unknown-time complaint is not in the May period buckets",
        cmp3 not in pop_ids(rs3)
        and cmp3 not in {r["id"] for r in rs3["new_in_period"]}
        and cmp3 not in {r["id"] for r in rs3["carried_open"]},
        f"pop={pop_ids(rs3)}")
h.check("S3E-M03 unknown-time complaint is listed as unknown_occurred",
        cmp3 in {r["id"] for r in rs3.get("unknown_occurred", [])},
        f"keys={sorted(rs3.keys())}")

# ---------------------------------------------------------------------------
# COV04-M05: period-end status vs current status. Resolved inside May,
# reopened in June: the May set must show period-end RESOLVED while the
# current derived status is OPEN.
# ---------------------------------------------------------------------------
cmp4 = make_complaint("2026-04-10T01:00:00Z", f"S3E-M05-{tag}")
s, b = classify(cmp4, management_contract_id=cA,
                occurred_at="2026-04-10T00:00:00Z")
assert s == 200, (s, b)
s, b = manager.call("POST", f"{G}/complaints/{cmp4}/actions", {
    "action_type": "RESOLVED", "occurred_at": "2026-05-20T00:00:00Z",
    "summary": "5月に解決"})
assert s == 201, (s, b)
s, b = manager.call("POST", f"{G}/complaints/{cmp4}/actions", {
    "action_type": "REOPENED", "occurred_at": "2026-06-05T00:00:00Z",
    "summary": "6月に再燃"})
assert s == 201, (s, b)
rs5 = report_set(cA, MAY)
e5 = find_entry(rs5, cmp4)
h.check("S3E-M05 May entry separates period-end status (RESOLVED) from "
        "current derived status (OPEN)",
        e5 is not None
        and e5.get("status_at_period_end") == "RESOLVED"
        and e5.get("derived_status") == "OPEN",
        f"{e5}")
h.check("S3E-M05 complaint resolved inside May is in resolved_in_period",
        cmp4 in {r["id"] for r in rs5["resolved_in_period"]})

# ---------------------------------------------------------------------------
# COV04-M06: after a report for A/May is ISSUED, a classification change
# and a backdated action affecting its facts must each produce a
# persistent, queryable correction-candidate disposition.
# ---------------------------------------------------------------------------
cmp5 = make_complaint("2026-05-15T01:00:00Z", f"S3E-M06-{tag}")
s, b = classify(cmp5, management_contract_id=cA,
                occurred_at="2026-05-15T00:00:00Z")
assert s == 200, (s, b)
snap = h.build_snapshot_for_baseline(
    manager, "STATUTORY_REPORT", title="S3E M06 report",
    extra={"implementation_items": [
        {"item": "item1", "status": "DONE"},
        {"item": "item2", "status": "DONE"},
        {"item": "item3", "status": "DONE"},
    ]})
inst = h.create_and_issue_doc(
    manager, exec1, "PERIODIC_REPORT", rep_ver_id, cA, pA,
    content_snapshot=snap,
    subject_refs={"period_start": MAY[0], "period_end": MAY[1]})
s, b = classify(cmp5, statutory_class="OTHER_SERVICE",
                classification_note="法定対象外へ変更")
assert s == 200, (s, b)
def get_impacts(cid):
    try:
        return manager.call("GET", f"{G}/complaints/{cid}/report-impacts")
    except Exception as exc:  # endpoint absent on the pre-fix tree
        return 404, {"impacts": [], "error": str(exc)}


s_imp, impacts = get_impacts(cmp5)
h.check("S3E-M06 classification change after ISSUE persists a queryable "
        "correction candidate for the issued report",
        s_imp == 200
        and any(i["instance_id"] == inst["id"]
                and i["disposition"] == "CORRECTION_CANDIDATE"
                for i in impacts["impacts"]),
        f"{s_imp} {impacts}")
n_before = len(impacts["impacts"]) if s_imp == 200 else 0
s, b = manager.call("POST", f"{G}/complaints/{cmp5}/actions", {
    "action_type": "RESOLVED", "occurred_at": "2026-05-20T00:00:00Z",
    "summary": "発行後に遡及登録された解決"})
assert s == 201, (s, b)
s_imp2, impacts2 = get_impacts(cmp5)
h.check("S3E-M06 backdated action after ISSUE adds another persistent impact",
        s_imp2 == 200 and len(impacts2["impacts"]) > n_before,
        f"{s_imp2} {impacts2}")

h.finish()
