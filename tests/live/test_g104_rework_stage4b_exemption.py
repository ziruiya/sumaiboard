"""S4B (FIX-D-B) live suite: report-exemption lifecycle (COV03-M14/M15/M16).

Frozen rulings (SUMAIBOARD-G1-04-STAGE4-PRECONSTRUCTION-20261209):
- Q1=B: exemption eligibility is judged at the REAL renewal fact time;
  delivery+explanation must actually have completed by then. Late
  fulfillment completes the report obligation but never retroactively
  creates eligibility; determination-record time is independent.
- Q3=B: zero-schema structured binding in basis_evidence (real
  same-contract RENEWAL event id + participating reports + conditions);
  applicable_period is system-derived from the renewal fact.
- Q7: invalidation kinds ORIGINAL_ERROR (retroactive) /
  EXPIRY_NATURAL / FUTURE_REVOCATION (forward only); consumption-time
  revalidation, original rows preserved, no duplicate obligations.

Historical fact construction note: reports are issued through the API
and their delivery/explanation fact times are then back-registered to
their true past instants via SQL (delivery event + executor receipt +
explanation rows are moved together, keeping the receipt<->event
correspondence the trusted-event predicate requires). This mirrors
the codebase's own "honestly back-registered" fact discipline.
"""
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.BASE = os.environ.get("S4B_BASE", "http://127.0.0.1:18599")
h.APP_CONTAINER = os.environ.get("S4B_APP_CONTAINER", "g104s4b-app")
h.MYSQL_CONTAINER = os.environ.get("S4B_MYSQL_CONTAINER", "g104s4b-mysql")

_out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "printenv",
                       "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _out.stdout.strip() == os.environ.get("S4B_DEPLOYMENT_ID", "sumaiboard-g104s4b"), _out.stdout
assert h.sql("SELECT DATABASE()") == h.DB_NAME
print("s4b environment guard OK")

exec1 = h.guest()    # executive
manager = h.demo(2)  # manager

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")

# S4INT integration alignment (package A Q5, cf. verify-s4a s5): DONE items
# require a verifiable fact reference; propositions unchanged.
EV_FILE_ID, _ = h.make_stored_file("s4b-evidence")
EV_REF = f"stored_file:{EV_FILE_ID}"


def issue_report(cid, pid, ps, pe, completed_at=None):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"PERIODIC_REPORT ({ps}..{pe})",
        extra={"implementation_items": [
            {"item": "item1", "status": "DONE", "evidence_ref": EV_REF},
            {"item": "item2", "status": "DONE", "evidence_ref": EV_REF},
            {"item": "item3", "status": "DONE", "evidence_ref": EV_REF},
        ]})
    inst = h.create_and_issue_doc(
        manager, exec1, "PERIODIC_REPORT", rep_ver_id, cid, pid,
        content_snapshot=snap, subject_refs={"period_start": ps, "period_end": pe})
    _, d = manager.call("POST", f"{h.G104}/deliveries/execute", {
        "instance_id": inst["id"],
        "method": "HAND",
        "destination_snapshot": {"party_id": pid, "address": "手交"},
        "execution_idempotency_key": f"rep-{inst['id']}-{uuid.uuid4().hex[:8]}",
    })
    manager.call("POST", f"{h.G104}/explanations", {
        "instance_id": inst["id"],
        "delivery_id": d["id"],
        "party_id": pid,
        "method": "IN_PERSON",
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED",
        "understanding_confirmed": True,
    })
    if completed_at is not None:
        ts = completed_at.replace("T", " ").replace("Z", "")
        h.sql(f"UPDATE delivery_events SET occurred_at='{ts}' WHERE delivery_id={d['id']}")
        h.sql(f"UPDATE delivery_execution_receipts SET executed_at='{ts}' WHERE delivery_id={d['id']}")
        h.sql(f"UPDATE explanation_records SET started_at='{ts}', ended_at='{ts}' "
              f"WHERE instance_id={inst['id']}")
        # The instance's own issuance fact belongs to the same
        # back-registered history: materials validity requires
        # issued_at <= explanation start.
        h.sql(f"UPDATE document_instances SET issued_at='{ts}' WHERE id={inst['id']}")
    return inst


def cevent(cid, kind, fact_at, precision=None):
    payload = {"contract_id": cid, "event_kind": kind,
               "fact_at": fact_at, "source": "MANUAL"}
    if precision:
        payload["fact_precision"] = precision
    s, body = manager.call("POST", f"{h.G104}/conclusion-events", payload)
    assert s == 201, (s, body)
    return body


def determine(cid, period=None, basis="S4B判定", corrects=None):
    payload = {"contract_id": cid, "basis_evidence": basis}
    if period is not None:
        payload["applicable_period"] = period
    if corrects is not None:
        payload["corrects_exemption_id"] = corrects
    s, body = exec1.call("POST", f"{h.G104}/report-exemptions/determine", payload)
    assert s == 201, (s, body)
    return body


def binding_of(row):
    try:
        return json.loads(row["basis_evidence"])
    except Exception:
        return {}


def reconcile(cid):
    s, body = manager.call("POST", f"{h.G104}/reconcile/obligations",
                           {"contract_id": cid})
    assert s == 200, (s, body)
    return body


def report_gaps(resp, cid):
    return [g for g in resp["gaps"]
            if g["kind"] == "REPORT_COVERAGE_GAP" and g["contract_id"] == cid]


def complete(cid, ps, pe):
    _, rc = manager.call(
        "GET", f"{h.G104}/criteria/report-complete?contract_id={cid}"
               f"&period_start={ps}&period_end={pe}")
    return rc


def mk(tag, start):
    p = h.clone_party(tag)
    c = h.clone_contract(tag, owner_party_id=p,
                         extra_overrides={"start_date": f"'{start}'"})
    return p, c


def legit_exempt(tag):
    """Report completed 2026-10-15 (before renewal), renewal
    2026-11-01T00:00:00Z, window 2025-11-01..2026-10-31."""
    p, c = mk(tag, "2025-11-01")
    cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
    rep = issue_report(c, p, "2025-11-01", "2026-10-31",
                       completed_at="2026-10-15T01:00:00Z")
    ren = cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
    det = determine(c, period="2025-11-01..2026-10-31")
    return p, c, rep, ren, det


# --------------------------------------------------------------- N03 + binding
p, c, rep, ren, det = legit_exempt("S4N03")
b = binding_of(det)
h.check("D-B-N03 renewal-time eligibility already established, determination "
        "record made later (2026-11-30) still EXEMPT; structured binding "
        "records renewal event id, contributing report, derived period",
        det["determination"] == "EXEMPT"
        and b.get("renewal_event_id") == ren["id"]
        and [r["instance_id"] for r in b.get("contributing_reports", [])] == [rep["id"]]
        and det["applicable_period"] == "2025-11-01..2026-10-31"
        and b.get("applicable_period") == "2025-11-01..2026-10-31",
        f"det={det} binding={b}")
h.check("D-B-POS legit contract reconcile has no REPORT_COVERAGE_GAP",
        report_gaps(reconcile(c), c) == [], str(reconcile(c)))

# --------------------------------------------------------------- N01 + N05
p, c = mk("S4N01", "2025-11-01")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
rep = issue_report(c, p, "2025-11-01", "2026-10-31")  # completed at faketime 2026-11-30, AFTER renewal
det = determine(c)
rc = complete(c, "2025-11-01", "2026-10-31")
det2 = determine(c)
h.check("D-B-N01 report delivered+explained only after renewal must NOT "
        "retroactively become EXEMPT",
        det["determination"] == "NOT_EXEMPT", f"det={det}")
h.check("D-B-N05 late fulfillment completes the existing report obligation "
        "(report-complete=true) but exemption stays NOT_EXEMPT on re-determination "
        "(overdue history not erased)",
        rc["complete"] is True and det2["determination"] == "NOT_EXEMPT",
        f"rc={rc} det2={det2}")

# --------------------------------------------------------------- N02
p, c = mk("S4N02", "2025-11-01")
issue_report(c, p, "2025-11-01", "2026-10-31", completed_at="2026-10-15T01:00:00Z")
ren = cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
h.sql(f"UPDATE conclusion_events SET fact_precision='UNKNOWN', fact_at=NULL, fact_date=NULL WHERE id={ren['id']}")
det = determine(c)
h.check("D-B-N02 coverage period complete but renewal fact time precision "
        "unknown -> completion time unprovable -> NOT_EXEMPT",
        det["determination"] == "NOT_EXEMPT", f"det={det}")

# --------------------------------------------------------------- N04
p, c = mk("S4N04", "2025-11-30")
cevent(c, "RENEWAL", "2026-11-30", precision="DATE")
issue_report(c, p, "2025-11-30", "2026-11-29")  # completed 2026-11-30 (same JST day as DATE renewal)
det = determine(c)
h.check("D-B-N04 DATE-precision renewal on the same day as completion: "
        "same-day order unprovable, report must NOT be auto-assumed first -> NOT_EXEMPT",
        det["determination"] == "NOT_EXEMPT", f"det={det}")

# --------------------------------------------------------------- N06
pa, ca, repa, rena, deta = legit_exempt("S4N06A")
pb, cb = mk("S4N06B", "2025-11-01")
detb = determine(cb)
h.check("D-B-N06 contract A's RENEWAL/reports must not exempt contract B "
        "(B has no renewal fact of its own) -> NOT_EXEMPT",
        deta["determination"] == "EXEMPT" and detb["determination"] == "NOT_EXEMPT",
        f"deta={deta['determination']} detb={detb}")

# --------------------------------------------------------------- N07 (M15-OBS)
p, c = mk("S4N07", "2023-11-01")
cevent(c, "INITIAL", "2023-11-01T00:00:00Z")
issue_report(c, p, "2023-11-01", "2024-10-31", completed_at="2024-10-15T01:00:00Z")
# 2024-11-01..2025-10-31 deliberately left uncovered
issue_report(c, p, "2025-11-01", "2026-10-31", completed_at="2026-10-15T01:00:00Z")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c)
gaps = report_gaps(reconcile(c), c)
h.check("D-B-N07 EXEMPT for the renewal window must not swallow an unrelated "
        "historical period: 2024-11-01..2025-10-31 gap still reported, and it is "
        "the only report gap",
        det["determination"] == "EXEMPT"
        and len(gaps) == 1 and gaps[0]["period_start"] == "2024-11-01",
        f"det={det['determination']} gaps={gaps}")

# --------------------------------------------------------------- N08
p, c = mk("S4N08", "2025-11-01")
issue_report(c, p, "2025-11-01", "2026-10-31", completed_at="2026-10-15T01:00:00Z")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c, period="2020-01-01..2030-12-31", basis="人工拡大期間")
b = binding_of(det)
h.check("D-B-N08 caller-forged enlarged applicable_period is overridden by "
        "the system-derived period, with the override left on record",
        det["determination"] == "EXEMPT"
        and det["applicable_period"] == "2025-11-01..2026-10-31"
        and b.get("caller_applicable_period") == "2020-01-01..2030-12-31"
        and b.get("applicable_period_overridden") is True,
        f"det={det} binding={b}")

# --------------------------------------------------------------- N11 + N12
p, c, rep, ren, det = legit_exempt("S4N11")
assert det["determination"] == "EXEMPT"
assert report_gaps(reconcile(c), c) == []
s, _ = exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
                  {"void_reason": "原報告誤り判明"})
assert s == 200, s
g1 = report_gaps(reconcile(c), c)
g2 = report_gaps(reconcile(c), c)
_, rows = manager.call("GET", f"{h.G104}/report-exemptions?contract_id={c}")
orig = [r for r in rows if r["id"] == det["id"]]
h.check("D-B-N11 after the covering report is VOIDed, consumption-time "
        "revalidation revives the obligation: window period gap reported",
        len(g1) == 1 and g1[0]["period_start"] == "2025-11-01", f"gaps={g1}")
h.check("D-B-N12 repeated revalidation produces no duplicate obligations and "
        "the original determination history is preserved unmutated",
        len(g2) == 1 and len(orig) == 1
        and orig[0]["determination"] == "EXEMPT"
        and orig[0]["invalidated_at"] is None,
        f"g2={g2} orig={orig}")

# --------------------------------------------------------------- N09
p, c, rep, ren, det = legit_exempt("S4N09")
assert det["determination"] == "EXEMPT"
s, inv = manager.call("POST", f"{h.G104}/report-exemptions/{det['id']}/invalidate",
                      {"invalidation_reason": "当初判定の基礎事実に原始的錯誤",
                       "invalidation_kind": "ORIGINAL_ERROR"})
inv_kind = None
try:
    inv_kind = json.loads(inv["invalidation_reason"])["s4b_invalidation"]["kind"]
except Exception:
    pass
no_gap_yet = report_gaps(reconcile(c), c)
exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
           {"void_reason": "原始錯誤の確定"})
gaps = report_gaps(reconcile(c), c)
h.check("D-B-N09 ORIGINAL_ERROR invalidation is recorded structurally; while "
        "the reports themselves still fulfil the obligation no gap is fabricated, "
        "and once the erroneous report is voided the truly affected historical "
        "obligation is restored",
        s == 200 and inv_kind == "ORIGINAL_ERROR"
        and no_gap_yet == []
        and len(gaps) == 1 and gaps[0]["period_start"] == "2025-11-01",
        f"inv={inv} gaps={gaps}")

# correction determination explicitly linked to the original (M16)
det_corr = determine(c, basis="更正判定", corrects=det["id"])
b_corr = binding_of(det_corr)
h.check("D-B-N09b correction determination explicitly links the original "
        "determination (corrects_exemption_id) and the original row is retained",
        b_corr.get("corrects_exemption_id") == det["id"], f"binding={b_corr}")

# --------------------------------------------------------------- N10
p, c, rep, ren, det = legit_exempt("S4N10")
assert det["determination"] == "EXEMPT"
cevent(c, "RENEWAL", "2026-12-01T00:00:00Z")  # later legitimate change: re-renewal
det_new = determine(c)  # new window 2025-12-01..2026-11-30 not covered
_, rows = manager.call("GET", f"{h.G104}/report-exemptions?contract_id={c}")
orig = [r for r in rows if r["id"] == det["id"]][0]
gaps = report_gaps(reconcile(c), c)
h.check("D-B-N10 a later legitimate change (second renewal) does not "
        "retroactively destroy the earlier lawful exemption: original row "
        "unchanged, its period still gap-free; the new renewal is judged on "
        "its own facts (NOT_EXEMPT)",
        det_new["determination"] == "NOT_EXEMPT"
        and orig["determination"] == "EXEMPT" and orig["invalidated_at"] is None
        and gaps == [],
        f"det_new={det_new['determination']} orig={orig} gaps={gaps}")

# FUTURE_REVOCATION forward-only: period ending before effective date keeps effect
p, c, rep, ren, det = legit_exempt("S4N10B")
s, inv = manager.call("POST", f"{h.G104}/report-exemptions/{det['id']}/invalidate",
                      {"invalidation_reason": "将来条件変化",
                       "invalidation_kind": "FUTURE_REVOCATION",
                       "effective_at": "2027-01-01T00:00:00Z"})
gaps = report_gaps(reconcile(c), c)
h.check("D-B-N10b FUTURE_REVOCATION effective 2027-01-01 does not disturb "
        "the lawfully exempted period ending 2026-10-31",
        s == 200 and gaps == [], f"inv={s} gaps={gaps}")

# --------------------------------------------------------------- N13
p, c, rep, ren, det = legit_exempt("S4N13")
assert det["determination"] == "EXEMPT"
s, inv = manager.call("POST", f"{h.G104}/report-exemptions/{det['id']}/invalidate",
                      {"invalidation_reason": "適用期間満了",
                       "invalidation_kind": "EXPIRY_NATURAL"})
eff = None
try:
    eff = json.loads(inv["invalidation_reason"])["s4b_invalidation"]["effective_at"]
except Exception:
    pass
rc = complete(c, "2025-11-01", "2026-10-31")
cevent(c, "RENEWAL", "2026-12-01T00:00:00Z")
det_after = determine(c)
h.check("D-B-N13 EXPIRY_NATURAL takes effect the day after the derived "
        "period ends (2026-11-01); already lawfully completed obligations stay "
        "complete, and obligations after expiry are live again (next renewal "
        "judged NOT_EXEMPT on uncovered November)",
        s == 200 and eff == "2026-11-01" and rc["complete"] is True
        and det_after["determination"] == "NOT_EXEMPT",
        f"inv={inv} rc={rc} det_after={det_after['determination']}")

# renewal-event correction (fact time changed) must trigger revalidation
p, c, rep, ren, det = legit_exempt("S4N11B")
assert det["determination"] == "EXEMPT"
h.sql(f"UPDATE conclusion_events SET fact_at='2026-09-01 00:00:00' WHERE id={ren['id']}")
det2 = determine(c)
h.check("D-B-N11b renewal fact corrected to an earlier time (window shifts, "
        "coverage at the corrected cutoff incomplete) -> NOT_EXEMPT on re-determination",
        det2["determination"] == "NOT_EXEMPT", f"det2={det2}")

h.finish()
