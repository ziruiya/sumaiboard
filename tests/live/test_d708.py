"""D7-08 live suite: EXPIRY / TERMINATION conclusion event kinds.

Implements the acceptance form of the D7-08 implementation-batch
contract (sumaiboard-g107-d708-event-kind-impl-batch-contract-
20261220.md section 6) as fixed by the pre-confirmation verdict
(review-packages/sumaiboard-g107-d708-impl-batch-contract-REVIEW-
VERDICT-20261220.md, PASS_WITH_FILING):

  (i)   EXPIRY / TERMINATION added to the two constant sites
        (backend domain_g104.py + frontend g104.jsx copy);
  (ii)  B: the two new kinds are out of scope for both
        _check_conclusion_duty and _check_expl_compliant, inside the
        functions themselves, so no reach path falls into
        CONCLUSION_INITIAL / EXPLANATION_INITIAL (verdict P3-1);
  (iii)-1 verdict candidate (b): registration of EXPIRY /
        TERMINATION is fail-closed on the contract row's confirmed
        end state -- status ENDED and end_date set and not in the
        future; CANCELLED is not in the premise set; NULL / future
        end_date is rejected with 422.  The canonical end operation
        is W4 (rental end transition); the check itself is state
        based (verdict issue 3).  The premise applies to EXPIRY as
        well (verdict issue 4).  W4's "today" fallback is untouched
        (verdict issue 5);
  (iii)-2 new scan finding CONCLUSION_END_DATE_MISMATCH: fires in
        reconcile_obligations only when the event fact date and the
        contract row end_date both exist and differ; payload carries
        both values; no new persistence (verdict issue 6).

Modes (env D708_MODE):
  red   -- D708-R1..R2 on the baseline (6cab0d9 / V3.21.0, the
           re-fixed baseline after the FIX-R landing; the original
           contract baseline 3033fff8 has byte-identical consumption
           files): both new kinds are refused 422 by the
           value-domain check.
  green -- D708-G1..G6 on the candidate (default).

Premise forms: the positive path is built with the canonical W4
operation (clone an ACTIVE seed contract, then POST
/api/rental/management-contracts/{id}/end).  Negative state premises
that no product operation can produce (ENDED with end_date NULL,
ENDED with a future end_date) are built as seed-row clones with
status/end_date overrides -- the established FIX-series premise form;
the (iii)-1 check is state based, so provenance does not change what
is being verified.  CANCELLED is reached only via the W5 cancel of a
DRAFT clone (the only product path to CANCELLED).

Date premise: the harness FAKETIME is 2026-11-30 12:00:00, so the
app-side "today" (JST) is 2026-11-30.  Past dates are <= 2026-11-29,
future dates are >= 2026-12-01.

Coverage note: the mismatch finding's "one side missing" non-firing
case is structurally unreachable for registered events (registration
requires a fact date, and (iii)-1 requires a determined end_date);
the reachable non-firing cases (dates equal) are covered in G1.
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

G104 = h.G104
RENTAL_MC = "/api/rental/management-contracts"
MODE = os.environ.get("D708_MODE", "green")

_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once

h.guard_environment()
manager = h.demo(2)   # store_manager -> g104 manager, rental staff
advisor = h.demo(1)   # advisor -> NOT a g104 manager
anon = h.Client()

PAST = "2026-11-29"        # <= FAKETIME today (2026-11-30)
PAST_2 = "2026-11-25"
FUTURE = "2026-12-15"      # > FAKETIME today
START = "2025-04-01"


def rk(tag):
    return f"D708-{tag}-{uuid.uuid4().hex[:8]}"


def new_contract(tag, status="ACTIVE", end_date=None):
    end_expr = f"'{end_date}'" if end_date else "NULL"
    return h.clone_contract(rk(tag), extra_overrides={
        "status": f"'{status}'",
        "start_date": f"'{START}'",
        "end_date": end_expr,
    })


def row_of(cid):
    out = h.sql(
        "SELECT CONCAT(status, '|', IFNULL(DATE_FORMAT(end_date,"
        "'%Y-%m-%d'),'~'), '|', version) FROM management_contracts "
        f"WHERE tenant_id=1 AND id={cid}")
    status, end_date, version = out.split("|")
    return status, (None if end_date == "~" else end_date), int(version)


def end_via_w4(cid, end_date):
    _, _, version = row_of(cid)
    return manager.call("POST", f"{RENTAL_MC}/{cid}/end", {
        "version": version,
        "end_date": end_date,
        "termination_reason": "D7-08 suite premise (W4 canonical end)",
    })


def cancel_via_w5(cid):
    _, _, version = row_of(cid)
    return manager.call("POST", f"{RENTAL_MC}/{cid}/cancel", {
        "version": version,
    })


def register(cid, kind, client=None, fact_date=None, fact_at=None,
             precision="DATE"):
    payload = {
        "contract_id": cid,
        "event_kind": kind,
        "source": "MANUAL",
        "source_ref": rk("ref"),
        "fact_precision": precision,
    }
    if fact_date is not None:
        payload["fact_date"] = fact_date
    if fact_at is not None:
        payload["fact_at"] = fact_at
    return (client or manager).call(
        "POST", f"{G104}/conclusion-events", payload)


def scan_gaps(cid):
    s, body = manager.call(
        "POST", f"{G104}/reconcile/obligations", {"contract_id": cid})
    assert s == 200, (s, body)
    return body.get("gaps", [])


def gaps_of(cid, kind):
    return [g for g in scan_gaps(cid) if g.get("kind") == kind]


def event_count(cid):
    return int(h.sql(
        "SELECT COUNT(*) FROM conclusion_events "
        f"WHERE tenant_id=1 AND contract_id={cid}"))


# ---------------------------------------------------------------------------
# RED (baseline): both new kinds refused 422 by the value-domain check
# ---------------------------------------------------------------------------
if MODE == "red":
    c = new_contract("red")
    s1, b1 = register(c, "EXPIRY", fact_date=PAST)
    h.check("D708-R1 baseline refuses EXPIRY registration (422)",
            s1 == 422, f"{s1} {b1}")
    s2, b2 = register(c, "TERMINATION", fact_date=PAST)
    h.check("D708-R2 baseline refuses TERMINATION registration (422)",
            s2 == 422, f"{s2} {b2}")
    h.check("D708-R3 baseline wrote no conclusion events",
            event_count(c) == 0, f"count={event_count(c)}")
    h.finish()

# ---------------------------------------------------------------------------
# GREEN G1: canonical W4 path, EXPIRY registration, audit, idempotency,
# B form, derivation stays contract-row based (verdict 6.1 items 1-2)
# ---------------------------------------------------------------------------
c1 = new_contract("g1")
s_end, b_end = end_via_w4(c1, PAST)
h.require("D708-G0 W4 end transition succeeds on the cloned contract",
          s_end == 200, f"{s_end} {b_end}")
st, ed, _ = row_of(c1)
h.check("D708-G1a W4 end fixed status=ENDED and end_date=2026-11-29",
        st == "ENDED" and ed == PAST, f"status={st} end_date={ed}")

pre_gaps = gaps_of(c1, "MISSING_FINAL_REPORT")
h.check("D708-G1b MISSING_FINAL_REPORT is derived from the contract "
        "row BEFORE any event registration (A: derivation is not "
        "event driven)",
        len(pre_gaps) == 1
        and pre_gaps[0].get("termination_date") == PAST,
        f"{pre_gaps}")

s, ce = register(c1, "EXPIRY", fact_date=PAST)
h.check("D708-G1c EXPIRY registration succeeds on the W4-ended "
        "contract (201, full field form)",
        s == 201 and ce.get("event_kind") == "EXPIRY"
        and int(ce.get("contract_id", 0)) == c1
        and str(ce.get("fact_date"))[:10] == PAST
        and ce.get("fact_precision") == "DATE",
        f"{s} {ce}")
ce1_id = int(ce["id"])

aud = h.sql(
    "SELECT reason FROM audit_events "
    "WHERE action='g104.conclusion_events.create' "
    "AND object_type='conclusion_events' "
    f"AND object_id={ce1_id} ORDER BY id DESC LIMIT 1")
h.check("D708-G1d audit g104.conclusion_events.create recorded with "
        "the ref form contract:{id}:EXPIRY",
        f'"ref": "contract:{c1}:EXPIRY"' in (aud or ""), f"{aud}")

s2, ce2 = manager.call("POST", f"{G104}/conclusion-events", {
    "contract_id": c1, "event_kind": "EXPIRY", "source": "MANUAL",
    "source_ref": ce.get("source_ref"), "fact_precision": "DATE",
    "fact_date": PAST,
})
h.check("D708-G1e identical re-registration is idempotent "
        "(returns the existing row)",
        s2 == 201 and int(ce2.get("id", 0)) == ce1_id, f"{s2} {ce2}")

s3, b3 = register(c1, "EXPIRY", fact_at="2026-11-29T00:00:00Z",
                  precision="DATETIME")
h.check("D708-G1f same fact reposted with a different precision "
        "conflicts (409)", s3 == 409, f"{s3} {b3}")

post_gaps = scan_gaps(c1)
kinds_for_event = [g["kind"] for g in post_gaps
                   if g.get("conclusion_event_id") == ce1_id]
h.check("D708-G1g scan after registration: no MISSING/UNISSUED/"
        "UNDELIVERED conclusion-instance gap for the EXPIRY event "
        "(B form: no duty instance is fabricated)",
        not any(k in kinds_for_event for k in (
            "MISSING_CONCLUSION_INSTANCE",
            "UNISSUED_CONCLUSION_INSTANCE",
            "UNDELIVERED_CONCLUSION_INSTANCE")),
        f"{kinds_for_event}")
fin = [g for g in post_gaps if g.get("kind") == "MISSING_FINAL_REPORT"]
h.check("D708-G1h MISSING_FINAL_REPORT still derived with the "
        "contract-row termination_date after registration",
        len(fin) == 1 and fin[0].get("termination_date") == PAST,
        f"{fin}")
h.check("D708-G1i no CONCLUSION_END_DATE_MISMATCH when the event "
        "fact date equals the contract end_date",
        not any(g.get("kind") == "CONCLUSION_END_DATE_MISMATCH"
                for g in post_gaps), f"{post_gaps}")

s, duty = manager.call(
    "GET", f"{G104}/criteria/conclusion-duty?conclusion_event_id={ce1_id}")
h.check("D708-G1j criteria/conclusion-duty reports the EXPIRY event "
        "out of scope (complete, applicable=false)",
        s == 200 and duty.get("complete") is True
        and duty.get("applicable") is False, f"{s} {duty}")
s, comp = manager.call(
    "GET", f"{G104}/criteria/expl-compliant?contract_id={c1}"
           f"&conclusion_event_id={ce1_id}")
h.check("D708-G1k criteria/expl-compliant reports the EXPIRY event "
        "out of scope (compliant, applicable=false)",
        s == 200 and comp.get("compliant") is True
        and comp.get("applicable") is False, f"{s} {comp}")

# ---------------------------------------------------------------------------
# GREEN G2: TERMINATION with a divergent fact date -> mismatch finding;
# derivation supply source stays the contract row (C)
# ---------------------------------------------------------------------------
c2 = new_contract("g2")
s_end, b_end = end_via_w4(c2, PAST)
h.require("D708-G2 premise: W4 end succeeds", s_end == 200,
          f"{s_end} {b_end}")
s, ce = register(c2, "TERMINATION", fact_date=PAST_2)
h.check("D708-G2a TERMINATION registration succeeds (201)",
        s == 201 and ce.get("event_kind") == "TERMINATION", f"{s} {ce}")
ce2_id = int(ce["id"])
mm = gaps_of(c2, "CONCLUSION_END_DATE_MISMATCH")
h.check("D708-G2b CONCLUSION_END_DATE_MISMATCH fires with both "
        "dates when fact date != contract end_date",
        len(mm) == 1
        and mm[0].get("conclusion_event_id") == ce2_id
        and mm[0].get("event_kind") == "TERMINATION"
        and mm[0].get("event_fact_date") == PAST_2
        and mm[0].get("contract_end_date") == PAST
        and mm[0].get("contract_status") == "ENDED",
        f"{mm}")
fin2 = gaps_of(c2, "MISSING_FINAL_REPORT")
h.check("D708-G2c final-report derivation still reads the contract "
        "row end_date (2026-11-29), not the event fact date "
        "(2026-11-25) (C: supply source is the contract row)",
        len(fin2) == 1 and fin2[0].get("termination_date") == PAST,
        f"{fin2}")

# G2b: DATETIME-precision fact is converted to its JST date for the
# mismatch comparison (2026-11-24T15:00:00Z == 2026-11-25 JST).
c2b = new_contract("g2b")
s_end, b_end = end_via_w4(c2b, PAST)
h.require("D708-G2b premise: W4 end succeeds", s_end == 200,
          f"{s_end} {b_end}")
s, ce = register(c2b, "TERMINATION", fact_at="2026-11-24T15:00:00Z",
                 precision="DATETIME")
h.check("D708-G2d TERMINATION registration with DATETIME fact "
        "succeeds (201)",
        s == 201 and ce.get("event_kind") == "TERMINATION", f"{s} {ce}")
mm2 = gaps_of(c2b, "CONCLUSION_END_DATE_MISMATCH")
h.check("D708-G2e mismatch fires with the JST date of the DATETIME "
        "fact (2026-11-25)",
        len(mm2) == 1 and mm2[0].get("event_fact_date") == PAST_2
        and mm2[0].get("contract_end_date") == PAST, f"{mm2}")

# ---------------------------------------------------------------------------
# GREEN G3: premise failures are all refused 422 (verdict 6.1 item 1)
# ---------------------------------------------------------------------------
c_active = new_contract("g3active")
s, b = register(c_active, "EXPIRY", fact_date=PAST)
h.check("D708-G3a EXPIRY on an ACTIVE contract refused (422)",
        s == 422, f"{s} {b}")
s, b = register(c_active, "TERMINATION", fact_date=PAST)
h.check("D708-G3b TERMINATION on an ACTIVE contract refused (422)",
        s == 422, f"{s} {b}")

c_draft = new_contract("g3draft", status="DRAFT")
s, b = register(c_draft, "EXPIRY", fact_date=PAST)
h.check("D708-G3c EXPIRY on a DRAFT contract refused (422)",
        s == 422, f"{s} {b}")

c_cancel = new_contract("g3cancel", status="DRAFT")
s_cx, b_cx = cancel_via_w5(c_cancel)
h.require("D708-G3 premise: W5 cancel of the DRAFT clone succeeds",
          s_cx == 200, f"{s_cx} {b_cx}")
st, _, _ = row_of(c_cancel)
h.require("D708-G3 premise: contract is CANCELLED after W5",
          st == "CANCELLED", f"status={st}")
s, b = register(c_cancel, "TERMINATION", fact_date=PAST)
h.check("D708-G3d TERMINATION on a CANCELLED contract refused (422) "
        "(CANCELLED is not in the premise set)",
        s == 422, f"{s} {b}")

c_null = new_contract("g3null", status="ENDED", end_date=None)
s, b = register(c_null, "EXPIRY", fact_date=PAST)
h.check("D708-G3e EXPIRY on an ENDED contract with end_date NULL "
        "refused (422)", s == 422, f"{s} {b}")

c_future = new_contract("g3future", status="ENDED", end_date=FUTURE)
s, b = register(c_future, "TERMINATION", fact_date=PAST)
h.check("D708-G3f TERMINATION on an ENDED contract with a future "
        "end_date refused (422)", s == 422, f"{s} {b}")
contra = gaps_of(c_future, "TERMINATION_DATE_CONTRADICTION")
h.check("D708-G3g existing TERMINATION_DATE_CONTRADICTION finding "
        "is unchanged (fires for the future end_date row, payload "
        "carries the contract end_date)",
        len(contra) == 1 and contra[0].get("end_date") == FUTURE,
        f"{contra}")

h.check("D708-G3h refused registrations wrote no conclusion events",
        all(event_count(c) == 0 for c in
            (c_active, c_draft, c_cancel, c_null, c_future)),
        "counts=" + ",".join(str(event_count(c)) for c in
                             (c_active, c_draft, c_cancel, c_null,
                              c_future)))

# ---------------------------------------------------------------------------
# GREEN G4: registration permission is manager/executive only
# ---------------------------------------------------------------------------
c4 = new_contract("g4")
s_end, b_end = end_via_w4(c4, PAST)
h.require("D708-G4 premise: W4 end succeeds", s_end == 200,
          f"{s_end} {b_end}")
s, b = register(c4, "EXPIRY", client=advisor, fact_date=PAST)
h.check("D708-G4a EXPIRY registration by a non-manager (advisor) "
        "is refused (403)", s == 403, f"{s} {b}")
s, b = register(c4, "EXPIRY", client=anon, fact_date=PAST)
h.check("D708-G4b EXPIRY registration without a session is refused "
        "(401/403)", s in (401, 403), f"{s} {b}")
h.check("D708-G4c refused registrations wrote no conclusion events",
        event_count(c4) == 0, f"count={event_count(c4)}")

# ---------------------------------------------------------------------------
# GREEN G5: existing kinds are unaffected by the precondition
# (verdict 6.1 item 4)
# ---------------------------------------------------------------------------
c5 = new_contract("g5")
s, ce = register(c5, "INITIAL", fact_at="2026-11-30T01:00:00Z",
                 precision="DATETIME")
h.check("D708-G5a INITIAL registration on an ACTIVE contract still "
        "succeeds (precondition applies to the new kinds only)",
        s == 201 and ce.get("event_kind") == "INITIAL", f"{s} {ce}")
s, ce = register(c5, "RENEWAL", fact_at="2026-11-30T02:00:00Z",
                 precision="DATETIME")
h.check("D708-G5b RENEWAL registration on an ACTIVE contract still "
        "succeeds", s == 201 and ce.get("event_kind") == "RENEWAL",
        f"{s} {ce}")
s, ce = register(c5, "CHANGE", fact_at="2026-11-30T03:00:00Z",
                 precision="DATETIME")
h.check("D708-G5c CHANGE registration on an ACTIVE contract still "
        "succeeds", s == 201 and ce.get("event_kind") == "CHANGE",
        f"{s} {ce}")

h.finish()
