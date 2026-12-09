"""Stage 4 package C (FIX-D-C): obligation reconciliation rework.

GPT verdict SUMAIBOARD-G1-04-STAGE4-PRECONSTRUCTION-20261209 s4.3 / Q4:
 COV04-M11 population from management_contracts (not conclusion_events);
 COV04-M12 per-event-kind explanation duty, consuming change_determinations;
 COV04-M13 annual periods via report_periods anniversary algorithm +
 termination facts (end_date/status), final-report gap derived by reconcile;
 COV04-M14 single-contract NOT_FOUND / NOT_APPLICABLE / OK distinction.
 D-C-N12 (per-period exemption consumption) is NOT in this suite: it depends
 on package B's exemption-consumption rework and is verified by the
 coordinator's integration suite (D-INT) after merge.
Stack: g104s4c (app 18699 / mysql 13706), faketime 2026-11-30.
"""
import hashlib
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.BASE = os.environ.get("S4C_BASE", "http://127.0.0.1:18699")
h.APP_CONTAINER = os.environ.get("S4C_APP_CONTAINER", "g104s4c-app")
h.MYSQL_CONTAINER = os.environ.get("S4C_MYSQL_CONTAINER", "g104s4c-mysql")

_out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "printenv",
                       "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _out.stdout.strip() == os.environ.get("S4C_DEPLOYMENT_ID", "sumaiboard-g104s4c"), _out.stdout
assert h.sql("SELECT DATABASE()") == h.DB_NAME
print("s4c environment guard OK")

manager = h.demo(2)
executive = h.guest()
TODAY = "2026-11-30"


def tag():
    return "S4C-" + uuid.uuid4().hex[:10]


def post(path, payload, status=201, client=None, label=""):
    actual, body = (client or manager).call("POST", h.G104 + path, payload)
    h.check(f"{path} returns {status} {label}", actual == status,
            repr((actual, body)))
    return body


def reconcile(cid=None):
    payload = {} if cid is None else {"contract_id": cid}
    actual, body = manager.call("POST", h.G104 + "/reconcile/obligations", payload)
    assert actual == 200, (actual, body)
    return body


def gaps_for(body, cid, kinds=None):
    out = [g for g in body["gaps"] if g.get("contract_id") == cid]
    if kinds is not None:
        out = [g for g in out if g.get("kind") in kinds]
    return out


EXPL_KINDS = ("EXPLANATION_NON_COMPLIANT", "CHANGE_DETERMINATION_MISSING",
              "CHANGE_EXPLANATION_NON_COMPLIANT")


def contract(start=None, status="ACTIVE", end=None):
    party = h.clone_party(tag())
    overrides = {}
    if start is not None:
        overrides["start_date"] = f"'{start}'"
    if status != "ACTIVE":
        overrides["status"] = f"'{status}'"
    if end is not None:
        overrides["end_date"] = f"'{end}'"
    cid = h.clone_contract(tag(), owner_party_id=party,
                           extra_overrides=overrides or None)
    return cid, party


def event(cid, kind, fact_at, precision=None, source_ref=None, **kw):
    payload = dict(contract_id=cid, event_kind=kind, source="MANUAL",
                   fact_at=fact_at)
    if precision:
        payload["fact_precision"] = precision
    if source_ref:
        payload["source_ref"] = source_ref
    payload.update(kw)
    return post("/conclusion-events", payload, label=f"{kind} event")


# --------------------------------------------------------------- D-C-N01/N02
# Another contract's INITIAL event must not be counted for this contract.
c_other, _ = contract(start="2025-01-15")
ev_other = event(c_other, "INITIAL", "2025-01-15", precision="DATE")
c_a, _ = contract(start="2025-01-15")
rec = reconcile(c_a)
h.check("D-C-N01 contract with zero conclusion_events is discovered by "
        "reconciliation (contracts_checked=1, checked=0)",
        rec["contracts_checked"] == 1 and rec["checked"] == 0, repr(rec))
h.check("D-C-N02 missing INITIAL for a commenced contract is an explicit "
        "MISSING_INITIAL_CONCLUSION gap (other contract's event not counted)",
        any(g["kind"] == "MISSING_INITIAL_CONCLUSION"
            for g in gaps_for(rec, c_a))
        and not any(g.get("conclusion_event_id") == ev_other["id"]
                    for g in gaps_for(rec, c_a)), repr(rec["gaps"]))

# --------------------------------------------------------------- D-C-N03
c3, _ = contract(start="2026-01-01")
ref3 = tag()
ev3 = event(c3, "CHANGE", "2026-06-01", precision="DATE", source_ref=ref3,
            equivalence_evidence="signed:s4c-n03")
rec = reconcile(c3)
h.check("D-C-N03 CHANGE needing explanation does not escape via INITIAL-only "
        "check: explicit change-explanation gap",
        any(g.get("conclusion_event_id") == ev3["id"]
            for g in gaps_for(rec, c3, EXPL_KINDS)), repr(rec["gaps"]))
h.check("D-C-N03b CHANGE with no determination at all is distinguishable as "
        "determination-missing",
        any(g["kind"] == "CHANGE_DETERMINATION_MISSING"
            and g.get("conclusion_event_id") == ev3["id"]
            for g in gaps_for(rec, c3)), repr(rec["gaps"]))

# --------------------------------------------------------------- D-C-N04
c4, _ = contract(start="2026-01-01")
ref4 = tag()
ev4 = event(c4, "CHANGE", "2026-06-01", precision="DATE", source_ref=ref4,
            equivalence_evidence="signed:s4c-n04")
det4 = post("/change-determinations", dict(
    contract_id=c4, amendment_ref=ref4, mode="NONE", changed_items=[],
    basis="No changed disclosure terms"))
post(f"/change-determinations/{det4['id']}/confirm", {}, 200,
     client=executive, label="confirm NONE")
rec = reconcile(c4)
h.check("D-C-N04 confirmed lawful NONE determination produces no "
        "change-explanation gap",
        not any(g.get("conclusion_event_id") == ev4["id"]
                for g in gaps_for(rec, c4, EXPL_KINDS)), repr(rec["gaps"]))

# --------------------------------------------------------------- D-C-N05
c5, _ = contract(start="2026-01-01")
ref5 = tag()
ev5 = event(c5, "CHANGE", "2026-06-01", precision="DATE", source_ref=ref5,
            equivalence_evidence="signed:s4c-n05")
post("/change-determinations", dict(
    contract_id=c5, amendment_ref=ref5, mode="NONE", changed_items=[],
    basis="Unconfirmed NONE claim"))
rec = reconcile(c5)
h.check("D-C-N05 unconfirmed NONE does not suppress the explanation duty",
        any(g.get("conclusion_event_id") == ev5["id"]
            for g in gaps_for(rec, c5, EXPL_KINDS)), repr(rec["gaps"]))

c5b, _ = contract(start="2026-01-01")
ref5b = tag()
ev5b = event(c5b, "CHANGE", "2026-06-01", precision="DATE", source_ref=ref5b,
             equivalence_evidence="signed:s4c-n05b")
det5b = post("/change-determinations", dict(
    contract_id=c5b, amendment_ref=tag() + "-OTHER", mode="NONE",
    changed_items=[], basis="NONE for a different amendment"))
post(f"/change-determinations/{det5b['id']}/confirm", {}, 200,
     client=executive, label="confirm foreign NONE")
rec = reconcile(c5b)
h.check("D-C-N05b confirmed NONE bound to another amendment_ref does not "
        "suppress this CHANGE's explanation duty",
        any(g.get("conclusion_event_id") == ev5b["id"]
            for g in gaps_for(rec, c5b, EXPL_KINDS)), repr(rec["gaps"]))

# FULL determination without any explanation fact -> gap (distinguishable
# from determination-missing).
c5c, _ = contract(start="2026-01-01")
ref5c = tag()
ev5c = event(c5c, "CHANGE", "2026-06-01", precision="DATE", source_ref=ref5c,
             equivalence_evidence="signed:s4c-n05c")
post("/change-determinations", dict(
    contract_id=c5c, amendment_ref=ref5c, mode="FULL", changed_items=["fee"],
    basis="Full explanation required"))
rec = reconcile(c5c)
h.check("D-C-N05c FULL determination with no explanation fact yields an "
        "explanation gap (not determination-missing)",
        any(g["kind"] == "EXPLANATION_NON_COMPLIANT"
            and g.get("conclusion_event_id") == ev5c["id"]
            for g in gaps_for(rec, c5c))
        and not any(g["kind"] == "CHANGE_DETERMINATION_MISSING"
                    and g.get("conclusion_event_id") == ev5c["id"]
                    for g in gaps_for(rec, c5c)), repr(rec["gaps"]))

# --------------------------------------------------------------- D-C-N06
c6, _ = contract(start="2024-02-29")
rec = reconcile(c6)
cov6 = sorted((g["period_start"], g["period_end"])
              for g in gaps_for(rec, c6, ("REPORT_COVERAGE_GAP",)))
h.check("D-C-N06 annual periods use the report_periods anniversary "
        "algorithm (leap start): P1 2024-02-29..2025-02-27, "
        "P2 2025-02-28..2026-02-27",
        cov6 == [("2024-02-29", "2025-02-27"), ("2025-02-28", "2026-02-27")],
        repr(cov6))
_, per = manager.call("GET", h.G104 + "/reports/periods?start_date=2024-02-29&count=2")
h.check("D-C-N06b reconcile periods match /reports/periods exactly",
        [(p["period_start"], p["period_end"]) for p in per["periods"]] == cov6,
        repr(per))

# ----------------------------------------------------- D-C-N07 / N08 / N09
c7, _ = contract(start="2024-07-01", status="ENDED", end="2025-06-30")
event(c7, "INITIAL", "2024-07-01", precision="DATE")
rec = reconcile(c7)
cov7 = gaps_for(rec, c7, ("REPORT_COVERAGE_GAP",))
h.check("D-C-N08 historical annual obligation before termination is kept "
        "(P1 2024-07-01..2025-06-30 gap present)",
        any(g["period_start"] == "2024-07-01" and g["period_end"] == "2025-06-30"
            for g in cov7), repr(cov7))
h.check("D-C-N07 no annual obligation is generated after confirmed "
        "termination (no period starting on/after 2025-07-01)",
        not any(g["period_start"] >= "2025-07-01" for g in cov7), repr(cov7))
h.check("D-C-N09 missing final report after termination is derived by "
        "reconcile as an identifiable MISSING_FINAL_REPORT gap",
        any(g["kind"] == "MISSING_FINAL_REPORT" for g in gaps_for(rec, c7)),
        repr(rec["gaps"]))

# Uncertain termination: ENDED without end_date -> explicit uncertain gap,
# no presumed termination date / no annual derivation.
c7u, _ = contract(start="2024-07-01", status="ENDED")
h.sql(f"UPDATE management_contracts SET end_date=NULL WHERE id={c7u}")
event(c7u, "INITIAL", "2024-07-01", precision="DATE")
rec = reconcile(c7u)
h.check("D-C-N07b ENDED with no end_date yields TERMINATION_DATE_UNCERTAIN "
        "and no derived annual coverage gaps (no presumed termination date)",
        any(g["kind"] == "TERMINATION_DATE_UNCERTAIN"
            for g in gaps_for(rec, c7u))
        and not gaps_for(rec, c7u, ("REPORT_COVERAGE_GAP",)), repr(rec["gaps"]))

# --------------------------------------------------------------- D-C-N10
rec = reconcile(99999999)
h.check("D-C-N10 nonexistent contract_id returns explicit NOT_FOUND "
        "(not a no-gap result)",
        rec.get("status") == "NOT_FOUND" and rec["gaps"] == []
        and rec["contracts_checked"] == 0, repr(rec))

# --------------------------------------------------------------- D-C-N11
c_na, _ = contract(start="2027-03-01")
rec_na = reconcile(c_na)
h.check("D-C-N11a existing but not-yet-applicable contract (first period "
        "not reached, not commenced) is NOT_APPLICABLE with no gaps",
        rec_na.get("status") == "NOT_APPLICABLE" and rec_na["gaps"] == [],
        repr(rec_na))

# OK contract: INITIAL fully discharged (conclusion instance issued +
# delivered; explanation instance issued + delivered + explained before
# the conclusion fact), first annual period not yet due.
c_ok, p_ok = contract(start="2026-01-01")
terms_snapshot = {"owner_party_id": p_ok, "fee": 1}
snap_json = json.dumps(terms_snapshot, sort_keys=True)
h.sql("INSERT INTO contract_terms_versions "
      "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from,effective_to) "
      f"VALUES (1,{c_ok},1,'{h.sql_escape(snap_json)}','2026-01-01',NULL)")
tv_ok = int(h.sql(f"SELECT id FROM contract_terms_versions WHERE contract_id={c_ok} "
                  "AND terms_version=1"))
ev_ok = event(c_ok, "INITIAL", "2026-12-15T00:00:00Z", terms_version_id=tv_ok)


def draft(doc_type, **overrides):
    _, _, version = h.ensure_active_template(manager, executive, doc_type)
    snap = h.build_snapshot_for_baseline(
        manager, h.LEGAL_CLASS_BY_DOC_TYPE[doc_type])
    payload = dict(document_type=doc_type, template_version_id=version,
                   management_contract_id=c_ok, recipient_party_id=p_ok,
                   business_root_key=tag(), content_snapshot=snap,
                   applicability_mode="FULL")
    payload.update(overrides)
    return payload


def issue(payload):
    row = post("/instances", payload)
    post(f"/instances/{row['id']}/second-confirm", {}, 200, client=executive)
    return post(f"/instances/{row['id']}/issue", {}, 200)


def hand(instance):
    return post("/deliveries/execute", {
        "instance_id": instance["id"], "method": "HAND",
        "destination_snapshot": {"party_id": p_ok, "address": "手交"},
        "execution_idempotency_key": tag()})


expl_payload = draft("EXPLANATION_INITIAL",
                     subject_refs={"conclusion_event_id": ev_ok["id"]})
expl_payload["content_snapshot"]["explained_terms"] = terms_snapshot
expl_inst = issue(expl_payload)
expl_delivery = hand(expl_inst)
post("/explanations", dict(
    instance_id=expl_inst["id"], party_id=p_ok, outcome="COMPLETED",
    understanding_confirmed=True, method="IN_PERSON",
    delivery_id=expl_delivery["id"],
    ended_at=expl_delivery["events"][0]["occurred_at"]))
concl_inst = issue(draft("CONCLUSION_INITIAL", source_event_id=str(ev_ok["id"])))
hand(concl_inst)
rec_ok = reconcile(c_ok)
h.check("D-C-N11b applicable contract with all obligations fulfilled is "
        "OK with empty gaps (distinguishable from NOT_APPLICABLE)",
        rec_ok.get("status") == "OK" and rec_ok["gaps"] == [], repr(rec_ok))

h.finish()
