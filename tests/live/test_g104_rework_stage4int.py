"""S4 integration suite (D-INT): cross-package A/B/C fact chains.

Verdict SUMAIBOARD-G1-04-STAGE4-PRECONSTRUCTION-20261209 section 5:
 D-INT-N01 invalid report (fund source / incomplete required items)
   -> B must not exempt, C keeps the actual obligation;
 D-INT-N02 (= D-C-N12 integration form) lawful coverage at renewal
   -> exemption stands, C removes only the actually-applicable
   obligation, other periods' gaps stay visible;
 D-INT-N03 late completion after renewal -> A accepts current
   fulfilment, B grants no retroactive exemption, C reflects the
   fulfilled task while the determination stays NOT_EXEMPT;
 D-INT-N04 basis report VOIDed for original error -> B revalidates
   (ORIGINAL_ERROR), C restores the actually-affected obligation;
 D-INT-N05 after actual termination A/B/C extend no periods
   indefinitely, while unfinished obligations and the final-report
   obligation (MISSING_FINAL_REPORT) are preserved.
Stack: g104s4int (app 18799 / mysql 13806), faketime 2026-11-30.
Reports carry Q5 fact references (stored_file) per package A.
Historical facts are back-registered exactly as in the S4B suite.
"""
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.BASE = os.environ.get("S4INT_BASE", "http://127.0.0.1:18799")
h.APP_CONTAINER = os.environ.get("S4INT_APP_CONTAINER", "g104s4int-app")
h.MYSQL_CONTAINER = os.environ.get("S4INT_MYSQL_CONTAINER", "g104s4int-mysql")

_out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "printenv",
                       "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _out.stdout.strip() == os.environ.get("S4INT_DEPLOYMENT_ID", "sumaiboard-g104s4int"), _out.stdout
assert h.sql("SELECT DATABASE()") == h.DB_NAME
print("s4int environment guard OK")

exec1 = h.guest()    # executive
manager = h.demo(2)  # manager

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")
EV_FILE_ID, _ = h.make_stored_file("s4int-evidence")
EV_REF = f"stored_file:{EV_FILE_ID}"


def done_items(extra=None):
    items = [{"item": f"item{i}", "status": "DONE", "evidence_ref": EV_REF}
             for i in (1, 2, 3)]
    if extra:
        items += extra
    return items


def issue_report(cid, pid, ps, pe, completed_at=None, items=None):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"PERIODIC_REPORT ({ps}..{pe})",
        extra={"implementation_items": items if items is not None else done_items()})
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


def determine(cid):
    s, body = exec1.call("POST", f"{h.G104}/report-exemptions/determine",
                         {"contract_id": cid, "basis_evidence": "S4INT判定"})
    assert s == 201, (s, body)
    return body


def reconcile(cid):
    s, body = manager.call("POST", f"{h.G104}/reconcile/obligations",
                           {"contract_id": cid})
    assert s == 200, (s, body)
    return body


def report_gaps(resp, cid):
    return [g for g in resp["gaps"]
            if g["kind"] == "REPORT_COVERAGE_GAP" and g["contract_id"] == cid]


def valid(iid):
    _, rv = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={iid}")
    return rv


def complete(cid, ps, pe):
    _, rc = manager.call(
        "GET", f"{h.G104}/criteria/report-complete?contract_id={cid}"
               f"&period_start={ps}&period_end={pe}")
    return rc


def mk(tag, start, extra=None):
    p = h.clone_party(tag)
    ov = {"start_date": f"'{start}'"}
    if extra:
        ov.update(extra)
    c = h.clone_contract(tag, owner_party_id=p, extra_overrides=ov)
    return p, c


def insert_settlement(cid, month, status, code):
    h.sql(
        "INSERT INTO owner_settlements "
        "(tenant_id, settlement_code, management_contract_id, "
        " settlement_month, settlement_kind, cutoff_date, "
        " opening_available_balance, collected_income, management_fee, "
        " approved_expenses, adjustment_amount, payable_amount, "
        " closing_available_balance, outstanding_expense_balance, "
        " calculation_snapshot, status) "
        f"VALUES (1, '{code}', {cid}, '{month}', 'REGULAR', "
        f"'{month}', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}', '{status}')")
    return int(h.sql(
        f"SELECT id FROM owner_settlements WHERE settlement_code='{code}'"))


def legit_exempt(tag):
    p, c = mk(tag, "2025-11-01")
    cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
    rep = issue_report(c, p, "2025-11-01", "2026-10-31",
                       completed_at="2026-10-15T01:00:00Z")
    ren = cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
    det = determine(c)
    return p, c, rep, ren, det


# --------------------------------------------------------------- D-INT-N01a
# FINALIZED settlement derives management.money; a report omitting it is
# Invalid (fund-source chain) -> no exemption, obligation kept.
p, c = mk("S4INTN01A", "2025-11-01")
cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
insert_settlement(c, "2026-05-01", "FINALIZED", "S4INT-N01A-STL")
rep = issue_report(c, p, "2025-11-01", "2026-10-31",
                   completed_at="2026-10-15T01:00:00Z")
rv = valid(rep["id"])
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c)
gaps = report_gaps(reconcile(c), c)
h.check("D-INT-N01a report Invalid via determined fund source (FINALIZED "
        "settlement derives management.money, report omits it): B grants no "
        "exemption and C keeps the actual obligation as REPORT_COVERAGE_GAP",
        rv["valid"] is False
        and any("management.money" in x for x in rv["reasons"])
        and det["determination"] == "NOT_EXEMPT"
        and len(gaps) == 1 and gaps[0]["period_start"] == "2025-11-01",
        f"rv={rv} det={det['determination']} gaps={gaps}")

# --------------------------------------------------------------- D-INT-N01b
# Incomplete required item (NI without explanation) -> Invalid -> same chain.
p, c = mk("S4INTN01B", "2025-11-01")
cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
items = done_items()
items[0] = {"item": "item1", "status": "NOT_IMPLEMENTED"}
rep = issue_report(c, p, "2025-11-01", "2026-10-31",
                   completed_at="2026-10-15T01:00:00Z", items=items)
rv = valid(rep["id"])
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c)
gaps = report_gaps(reconcile(c), c)
h.check("D-INT-N01b report Invalid via incomplete required item (NI without "
        "explanation): B grants no exemption and C keeps the actual obligation",
        rv["valid"] is False
        and det["determination"] == "NOT_EXEMPT"
        and len(gaps) == 1 and gaps[0]["period_start"] == "2025-11-01",
        f"rv={rv} det={det['determination']} gaps={gaps}")

# --------------------------------------------------------------- D-INT-N02
# (= D-C-N12 integration form) lawful exemption removes only its period.
p, c = mk("S4INTN02", "2023-11-01")
cevent(c, "INITIAL", "2023-11-01T00:00:00Z")
issue_report(c, p, "2023-11-01", "2024-10-31", completed_at="2024-10-15T01:00:00Z")
# 2024-11-01..2025-10-31 deliberately uncovered
issue_report(c, p, "2025-11-01", "2026-10-31", completed_at="2026-10-15T01:00:00Z")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c)
gaps = report_gaps(reconcile(c), c)
h.check("D-INT-N02 (D-C-N12 form) renewal-time complete lawful coverage makes "
        "the exemption stand; C eliminates only the actually-applicable "
        "obligation: covered periods gap-free, other period's gap retained",
        det["determination"] == "EXEMPT"
        and len(gaps) == 1 and gaps[0]["period_start"] == "2024-11-01",
        f"det={det['determination']} gaps={gaps}")

# --------------------------------------------------------------- D-INT-N03
p, c = mk("S4INTN03", "2025-11-01")
cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
rep = issue_report(c, p, "2025-11-01", "2026-10-31")  # completed 2026-11-30, after renewal
rc = complete(c, "2025-11-01", "2026-10-31")
det = determine(c)
gaps = report_gaps(reconcile(c), c)
h.check("D-INT-N03 report completed only after renewal: A accepts current "
        "fulfilment (complete, late report is the contributor), B grants no "
        "retroactive exemption, C shows the existing task fulfilled (no "
        "coverage gap) while no exemption was created",
        rc["complete"] is True
        and rc["contributing_report_ids"] == [rep["id"]]
        and det["determination"] == "NOT_EXEMPT"
        and gaps == [],
        f"rc={rc} det={det['determination']} gaps={gaps}")

# --------------------------------------------------------------- D-INT-N04
p, c, rep, ren, det = legit_exempt("S4INTN04")
assert det["determination"] == "EXEMPT", det
assert report_gaps(reconcile(c), c) == []
s, inv = manager.call("POST", f"{h.G104}/report-exemptions/{det['id']}/invalidate",
                      {"invalidation_reason": "免除根拠報告の原始的錯誤",
                       "invalidation_kind": "ORIGINAL_ERROR"})
inv_kind = None
try:
    inv_kind = json.loads(inv["invalidation_reason"])["s4b_invalidation"]["kind"]
except Exception:
    pass
s2, _ = exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
                   {"void_reason": "原始錯誤の確定"})
det2 = determine(c)
gaps = report_gaps(reconcile(c), c)
_, rows = manager.call("GET", f"{h.G104}/report-exemptions?contract_id={c}")
orig = [r for r in rows if r["id"] == det["id"]]
h.check("D-INT-N04 basis report VOIDed for original error: B revalidates "
        "(ORIGINAL_ERROR recorded, re-determination NOT_EXEMPT, original "
        "determination history preserved) and C restores the actually-"
        "affected obligation",
        s == 200 and inv_kind == "ORIGINAL_ERROR" and s2 == 200
        and det2["determination"] == "NOT_EXEMPT"
        and len(orig) == 1 and orig[0]["determination"] == "EXEMPT"
        and orig[0]["invalidated_at"] is not None
        and len(gaps) == 1 and gaps[0]["period_start"] == "2025-11-01",
        f"inv_kind={inv_kind} det2={det2['determination']} gaps={gaps} orig={orig}")

# --------------------------------------------------------------- D-INT-N05
p, c = mk("S4INTN05", "2024-07-01",
          extra={"status": "'ENDED'", "end_date": "'2025-06-30'"})
cevent(c, "INITIAL", "2024-07-01", precision="DATE")
rc = complete(c, "2024-07-01", "2025-06-30")
det = determine(c)
rec = reconcile(c)
cov = report_gaps(rec, c)
fin = [g for g in rec["gaps"] if g["kind"] == "MISSING_FINAL_REPORT"
       and g["contract_id"] == c]
h.check("D-INT-N05 after actual termination: no period is extended "
        "indefinitely (no coverage gap starting on/after 2025-07-01), the "
        "unfinished historical obligation is kept, the final-report "
        "obligation is derived (MISSING_FINAL_REPORT), A reports the "
        "historical period incomplete and B grants no exemption",
        rc["complete"] is False
        and det["determination"] == "NOT_EXEMPT"
        and any(g["period_start"] == "2024-07-01" for g in cov)
        and not any(g["period_start"] >= "2025-07-01" for g in cov)
        and len(fin) == 1,
        f"rc={rc} det={det['determination']} cov={cov} fin={fin}")

h.finish()
