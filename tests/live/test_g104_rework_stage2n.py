"""RW-6 Stage 2 R4-03 + R4-04: STAGE0-M20 LQ consumption chain and binding.

GPT R3 ruling (SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R3-20261207 s2.4):
  R3-M20-01 (P1): an ordinary confirmation must NOT retroactively
    upgrade history. Counterexample: a PHONE explanation on 2026-08-10
    sat in an unconfirmed period; on 2026-11-30 a CONFIRMED version is
    registered with effective_from backdated to 2026-08-01; re-registering
    the 2026-08-10 explanation then obtains a CONFIRMED judgement.
    Historical legitimisation is reserved to the dedicated historical
    review path.
  R3-M20-02 (P1): original-determination-error corrections and
    historical reviews must be CONSUMED by the unified qualification
    predicate (lq_status_at and the explanation completion /
    derived-qualification judgements). Keeping the original COMPLETED
    history row is correct; continuing to credit its compliance effect
    is not.
  R3-M20-03 (P2): corrections and historical reviews must be bound to
    their object: the affected-explanation scan must follow the actual
    LQ version association (not a fixed PHONE/EXPLANATION_CHANGE scan
    for any lq_id), and a historical review only takes effect for the
    corresponding LQ and explanation category.
"""
import json
import uuid
from datetime import datetime, timedelta, timezone

import g104harness as h

CHANGE = "EXPLANATION_CHANGE"
INITIAL = "EXPLANATION_INITIAL"
REPORT = "PERIODIC_REPORT"
PHONE_CONDS = {"identity_verified": True, "materials_delivered": True,
               "qa_possible": True, "understanding": True}


def post(path, payload, *, client=None):
    return (client or manager).call("POST", f"{h.G104}{path}", payload)


def get(path, *, client=None):
    return (client or manager).call("GET", f"{h.G104}{path}")


def is_client_error(status):
    return 400 <= status < 500


def tag():
    return "stage2n-" + uuid.uuid4().hex[:10]


def clone_pair(t):
    party = h.clone_party(t)
    contract = h.clone_contract(t, owner_party_id=party)
    return party, contract


def set_lq(status, effective_from, lq_id="LQ-02"):
    return post("/legal-confirmations", {
        "lq_id": lq_id, "status": status, "owner": "法務確認担当",
        "basis_ref": f"basis-{status}-{effective_from}",
        "scope": "変更説明の電話完了可否", "effective_from": effective_from,
    })


def make_instance(t, doc_type, ver_id):
    party, contract = clone_pair(t)
    inst = h.create_and_issue_doc(manager, executive, doc_type, ver_id,
                                  contract, party)
    return inst, contract, party


def explain(inst, party, ended_at, outcome="COMPLETED", method="PHONE",
            **extra):
    payload = {
        "instance_id": inst["id"], "party_id": party, "method": method,
        "method_conditions": PHONE_CONDS if method == "PHONE" else {},
        "started_at": ended_at, "ended_at": ended_at,
        "outcome": outcome, "understanding_confirmed": outcome == "COMPLETED",
    }
    if outcome != "COMPLETED":
        payload["incomplete_reason"] = "確認未了のため完了扱いにしない"
    payload.update(extra)
    return post("/explanations", payload)


def hand_delivery(inst, party):
    s, d = post("/deliveries/execute", {
        "instance_id": inst["id"], "method": "HAND",
        "destination_snapshot": {"party_id": party, "address": "手交"},
        "execution_idempotency_key": tag(),
    })
    assert s in (200, 201), (s, d)
    return d


def manual_delivery(inst, party, at):
    # R4-05 fixture correction (disclosed): a verified MANUAL delivery
    # whose fact time precedes the historical explanation it will be
    # bound to. The execute-time HAND delivery (2026-11-30T12:00Z)
    # postdated the Aug/Nov explanation facts below, which is exactly
    # the post-hoc splice R4-05 (R3-R2-02-01) closes; the LQ
    # consumption assertions using these deliveries are unchanged.
    s, d = post("/deliveries/register-manual", {
        "instance_id": inst["id"], "method": "HAND",
        "destination_snapshot": {"party_id": party, "address": "手交"},
        "execution_idempotency_key": tag(), "occurred_at": at,
        "events": [dict(event_type="DELIVERED_BASIS",
                        evidence_file_id=evf)],
    })
    assert s in (200, 201), (s, d)
    s2, b2 = post(f"/deliveries/{d['id']}/verifications", {
        "event_id": d["events"][0]["id"], "evidence_file_id": evf,
        "verification_result": "PASSED"})
    assert s2 in (200, 201), (s2, b2)
    return d


def ready(contract, at):
    s, body = get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    assert s == 200, (s, body)
    return body.get("ready")


def at_status(at, lq_id="LQ-02"):
    s, body = get(f"/legal-confirmations/{lq_id}/at?at={at}")
    assert s == 200, (s, body)
    return body.get("status")


def correct(lq_id, affected_from, affected_to):
    return post(f"/legal-confirmations/{lq_id}/corrections", {
        "correction_kind": "ORIGINAL_DETERMINATION_ERROR",
        "reason": "当初の法務確認判定が誤りであったことが判明した",
        "evidence_file_id": evf,
        "affected_from": affected_from, "affected_to": affected_to,
    })


def tasks_of(lq_id):
    s, body = get(f"/legal-confirmations/{lq_id}/correction-tasks")
    assert s == 200 and isinstance(body, list), (s, body)
    return body


def review(lq_id, explanation_id, decision):
    return post(f"/legal-confirmations/{lq_id}/historical-reviews", {
        "explanation_id": explanation_id, "decision": decision,
        "evidence_file_id": evf, "reason": "証憑に基づく履歴審査",
    })


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive

_, _, chg_ver = h.ensure_active_template(manager, executive, CHANGE)
_, _, init_ver = h.ensure_active_template(manager, executive, INITIAL)
_, _, rep_ver = h.ensure_active_template(manager, executive, REPORT)
evf, ev_sha = h.make_stored_file("stage2n-evidence")

# ---------------------------------------------------------------------------
# R4-H fixture self-sufficiency (canonical-order landscape): earlier
# suites in the canonical sequence (stage2h, stage2l) already register
# LQ-02 versions whose latest effective_from is 2026-11-20T15:00:00Z,
# so this suite's original absolute timeline (CONFIRMED from
# 2026-09-01) is rejected by the product's monotonic version rule and
# its confirmed period no longer exists. The scenario is therefore
# re-anchored relative to the inherited landscape: read the current
# latest LQ-02 version, open a fresh UNRESOLVED (unconfirmed) period
# after it, and lay out every scenario instant as a day offset from
# that anchor, preserving the original relative layout (unconfirmed
# period opens at anchor+0d, historical fact at anchor+10d, backdate
# attempt at anchor+1d, CONFIRMED at anchor+32d, corrections and
# reviews at the same relative offsets as the original
# 2026-08/09..12 timeline). Check names keep their original date
# labels as scenario identifiers; assertions unchanged.
# ---------------------------------------------------------------------------
_s, _vers = get("/legal-confirmations/LQ-02/versions")
assert _s == 200 and isinstance(_vers, list), (_s, _vers)
_eff = [v["effective_from"] for v in _vers if v.get("effective_from")]
if _eff:
    _latest = datetime.fromisoformat(max(_eff).replace("Z", "+00:00"))
    _anchor = (_latest + timedelta(days=11)).replace(
        hour=0, minute=0, second=0, microsecond=0)
else:
    _anchor = datetime(2026, 7, 22, tzinfo=timezone.utc)


def D(days, hh=0):
    """Scenario instant `days` (+hh hours) after the R4-H anchor."""
    return (_anchor + timedelta(days=days, hours=hh)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def DS(days, hh=0):
    """D() in the naive 'YYYY-MM-DD HH:MM:SS' SQL literal shape."""
    return (_anchor + timedelta(days=days, hours=hh)).strftime(
        "%Y-%m-%d %H:%M:%S")


s, b = set_lq("UNRESOLVED", D(0))
assert s in (200, 201), (s, b)

# ---------------------------------------------------------------------------
# R4-03-01 (R3-M20-01): GPT retroactivity counterexample. The 2026-08-10
# PHONE explanation sat in an unconfirmed period (recorded INCOMPLETE --
# the only form such a historical explanation can take). An ordinary
# CONFIRMED registered later must not be backdated over that recorded
# fact, and the historical explanation must not obtain CONFIRMED.
# ---------------------------------------------------------------------------
inst1, _c1, party1 = make_instance("R403-01", CHANGE, chg_ver)
s, b = explain(inst1, party1, D(10, 10))
h.check("R4-03-01 PHONE change explanation before any LQ-02 confirmation "
        "is rejected (guard)", is_client_error(s), repr((s, b)))
s, inc1 = explain(inst1, party1, D(10, 10), outcome="INCOMPLETE")
h.check("R4-03-01 unconfirmed-period PHONE explanation is recorded "
        "INCOMPLETE (guard)", s == 201, repr((s, inc1)))
s, b = set_lq("CONFIRMED", D(1))
h.check("R4-03-01 ordinary CONFIRMED backdated over an already-recorded "
        "unconfirmed historical fact is rejected",
        is_client_error(s), repr((s, b)))
s, b = set_lq("CONFIRMED", D(32))
h.check("R4-03-01 CONFIRMED effective after the recorded historical fact "
        "is registered (guard)", s in (200, 201), repr((s, b)))
h.check("R4-03-01 at-query 2026-08-15 is not upgraded to CONFIRMED by "
        "the later ordinary confirmation",
        at_status(D(15)) != "CONFIRMED",
        repr(at_status(D(15))))
s, b = explain(inst1, party1, D(10, 10))
h.check("R4-03-01 re-registering the 2026-08-10 historical explanation "
        "does not obtain COMPLETED", is_client_error(s), repr((s, b)))

# ---------------------------------------------------------------------------
# R4-03-02 (R3-M20-02): once an original-determination error is
# confirmed for an interval, the erroneous version no longer supports
# NEW historical COMPLETED registrations inside that interval, while
# facts outside the corrected interval keep their judgement.
# ---------------------------------------------------------------------------
s, b = correct("LQ-02", D(32), D(93))
h.check("R4-03-02 correction fact for 2026-09-01..2026-11-01 is "
        "registered (guard)", s == 201, repr((s, b)))
h.check("R4-03-02 at-query inside the corrected interval no longer "
        "returns CONFIRMED",
        at_status(D(76)) != "CONFIRMED",
        repr(at_status(D(76))))
inst2, _c2, party2 = make_instance("R403-02", CHANGE, chg_ver)
s, b = explain(inst2, party2, D(71, 10))
h.check("R4-03-02 new historical COMPLETED inside the corrected "
        "interval is rejected", is_client_error(s), repr((s, b)))
s, b = explain(inst2, party2, D(107, 10))
h.check("R4-03-02 COMPLETED outside the corrected interval still "
        "completes under the CONFIRMED version (guard)",
        s == 201 and b.get("outcome") == "COMPLETED", repr((s, b)))

# ---------------------------------------------------------------------------
# R4-03-03 (R3-M20-02): an explanation with an OPEN LQ correction task
# no longer participates in derived compliance qualification, although
# its historical COMPLETED row itself is preserved.
# ---------------------------------------------------------------------------
inst3, contract3, party3 = make_instance("R403-03", CHANGE, chg_ver)
d3 = manual_delivery(inst3, party3, D(107, 9))
mat_file3, _ = h.make_stored_file(
    "stage2n-materials-03",
    json.dumps(inst3["content_snapshot"], sort_keys=True,
               ensure_ascii=False).encode(), "application/json")
s, expl3 = explain(inst3, party3, D(107, 10),
                   delivery_id=d3["id"],
                   materials_content_hash=inst3["content_hash"],
                   materials_evidence_file_id=mat_file3)
h.check("R4-03-03 setup bound PHONE explanation completes",
        s == 201 and expl3.get("outcome") == "COMPLETED", repr((s, expl3)))
h.check("R4-03-03 derived qualification holds before the correction "
        "(guard)", ready(contract3, D(123)) is True,
        repr(ready(contract3, D(123))))
s, b = correct("LQ-02", D(102), D(112))
h.check("R4-03-03 correction covering the explanation is registered "
        "(guard)", s == 201, repr((s, b)))
mine = [t for t in tasks_of("LQ-02")
        if int(t["explanation_record_id"]) == int(expl3["id"])]
h.check("R4-03-03 an OPEN correction task is produced for the "
        "explanation (guard)",
        len(mine) == 1 and mine[0]["status"] == "OPEN", repr(mine))
h.check("R4-03-03 explanation with an OPEN correction task no longer "
        "participates in derived qualification",
        ready(contract3, D(123)) is False,
        repr(ready(contract3, D(123))))
s, rows = get(f"/explanations?instance_id={inst3['id']}")
kept = [r for r in rows if r.get("id") == expl3["id"]] \
    if s == 200 and isinstance(rows, list) else []
h.check("R4-03-03 the historical COMPLETED row itself is preserved "
        "(guard)", len(kept) == 1 and kept[0]["outcome"] == "COMPLETED",
        repr((s, rows)))

# ---------------------------------------------------------------------------
# R4-03-04 (R3-M20-02): a historical review decision changes derived
# qualification in BOTH directions: LEGITIMATE legitimises a historical
# explanation from an unconfirmed period; NOT_LEGITIMATE withdraws the
# compliance effect of a completed one.
# R5 CORRECTION (R5-03-B, GPT ruling
# SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): the 04a positive
# expectation below was WRONG under the R5 ruling -- a LEGITIMATE
# review resolves only the historical legal-qualification dimension
# and must NOT substitute for the record's own outcome == COMPLETED
# and understanding_confirmed == True. The INCOMPLETE, understanding-
# unconfirmed record in 04a therefore stays NOT ready after a
# LEGITIMATE review; the assertion is corrected (True -> False) and
# the scenario itself is unchanged.
# ---------------------------------------------------------------------------
inst4, contract4, party4 = make_instance("R403-04a", CHANGE, chg_ver)
d4 = manual_delivery(inst4, party4, D(12, 9))
mat_file, _ = h.make_stored_file(
    "stage2n-materials",
    json.dumps(inst4["content_snapshot"], sort_keys=True,
               ensure_ascii=False).encode(), "application/json")
s, inc4 = explain(inst4, party4, D(12, 10),
                  outcome="INCOMPLETE", delivery_id=d4["id"],
                  materials_content_hash=inst4["content_hash"],
                  materials_evidence_file_id=mat_file)
h.check("R4-03-04 setup historical INCOMPLETE bound to its delivery is "
        "recorded (guard)", s == 201, repr((s, inc4)))
h.check("R4-03-04 unconfirmed-period explanation does not qualify "
        "before review (guard)",
        ready(contract4, D(123)) is False,
        repr(ready(contract4, D(123))))
s, b = review("LQ-02", inc4["id"], "LEGITIMATE")
h.check("R4-03-04 LEGITIMATE historical review is registered (guard)",
        s == 201, repr((s, b)))
h.check("R4-03-04 CORRECTED by R5-03-B: LEGITIMATE historical review "
        "does NOT legitimise an INCOMPLETE explanation without "
        "confirmed understanding for derived qualification (READY "
        "stays False; the review cures qualification only, never the "
        "record's own completion/understanding facts)",
        ready(contract4, D(123)) is False,
        repr(ready(contract4, D(123))))

inst5, contract5, party5 = make_instance("R403-04b", CHANGE, chg_ver)
d5 = hand_delivery(inst5, party5)
s, expl5 = explain(inst5, party5, D(127, 10),
                   delivery_id=d5["id"])
h.check("R4-03-04 setup bound PHONE explanation completes in the "
        "CONFIRMED interval (guard)",
        s == 201 and expl5.get("outcome") == "COMPLETED", repr((s, expl5)))
h.check("R4-03-04 derived qualification holds before the adverse "
        "review (guard)", ready(contract5, D(132)) is True,
        repr(ready(contract5, D(132))))
s, b = review("LQ-02", expl5["id"], "NOT_LEGITIMATE")
h.check("R4-03-04 NOT_LEGITIMATE historical review is registered "
        "(guard)", s == 201, repr((s, b)))
h.check("R4-03-04 NOT_LEGITIMATE review withdraws the explanation's "
        "derived qualification",
        ready(contract5, D(132)) is False,
        repr(ready(contract5, D(132))))

# ---------------------------------------------------------------------------
# R4-04-05 (R3-M20-03): the correction affected-scan is bound by the
# actual LQ association. (a) A correction filed under a different LQ
# must not sweep LQ-02-governed explanations into its tasks.
# (b) An explanation whose fact time has no association with any
# EFFECTIVE CONFIRMED version of the corrected LQ (legacy row from a
# period the LQ never covered) is not swept either, while a genuinely
# version-associated explanation in the same correction flow is.
# ---------------------------------------------------------------------------
before_lq02 = {int(t["explanation_record_id"]) for t in tasks_of("LQ-02")}
s, b = correct("LQ-77", D(32), D(153))
h.check("R4-04-05 correction fact under another LQ is registered "
        "(guard)", s == 201, repr((s, b)))
h.check("R4-04-05 correction under LQ-77 creates no tasks at all",
        tasks_of("LQ-77") == [], repr(tasks_of("LQ-77")))
after_lq02 = {int(t["explanation_record_id"]) for t in tasks_of("LQ-02")}
h.check("R4-04-05 correction under LQ-77 does not sweep LQ-02 tasks "
        "either", after_lq02 == before_lq02,
        repr((before_lq02, after_lq02)))

inst6, _c6, party6 = make_instance("R404-05", CHANGE, chg_ver)
conds_json = json.dumps(PHONE_CONDS, sort_keys=True)
h.sql("INSERT INTO explanation_records (tenant_id, instance_id, "
      "party_id, explainer_user_id, method, method_conditions, "
      "started_at, ended_at, outcome, understanding_confirmed, "
      "recorded_by, created_by, updated_by) VALUES (1, "
      f"{int(inst6['id'])}, {int(party6)}, 2, 'PHONE', "
      f"'{h.sql_escape(conds_json)}', '{DS(20, 10)}', "
      f"'{DS(20, 10)}', 'COMPLETED', 1, 2, 2, 2)")
legacy_id = int(h.sql(
    "SELECT id FROM explanation_records WHERE tenant_id=1 AND "
    f"instance_id={int(inst6['id'])} AND outcome='COMPLETED'"))
s, b = correct("LQ-02", D(15), D(25))
h.check("R4-04-05 correction over the legacy period is registered "
        "(guard)", s == 201, repr((s, b)))
swept = [t for t in tasks_of("LQ-02")
         if int(t["explanation_record_id"]) == legacy_id]
h.check("R4-04-05 legacy explanation with no LQ version association "
        "is not swept into correction tasks", swept == [], repr(swept))
s, b = correct("LQ-02", D(123), D(153))
h.check("R4-04-05 correction over the version-associated period is "
        "registered (guard)", s == 201, repr((s, b)))
swept5 = [t for t in tasks_of("LQ-02")
          if int(t["explanation_record_id"]) == int(expl5["id"])]
h.check("R4-04-05 version-associated explanation is swept into an "
        "LQ-02 correction task (guard)",
        len(swept5) == 1 and swept5[0]["lq_id"] == "LQ-02", repr(swept5))

# ---------------------------------------------------------------------------
# R4-04-06 (R3-M20-03): a historical review is bound to the
# corresponding LQ and the governed explanation category (PHONE
# explanation of an EXPLANATION_CHANGE document). Reviews filed under
# another LQ, or against explanations of another category, are refused
# and take no effect; a correctly bound review still registers.
# ---------------------------------------------------------------------------
inst7, _c7, party7 = make_instance("R404-06a", CHANGE, chg_ver)
s, inc7 = explain(inst7, party7, D(18, 10),
                  outcome="INCOMPLETE")
h.check("R4-04-06 setup governed historical INCOMPLETE is recorded "
        "(guard)", s == 201, repr((s, inc7)))
s, b = review("LQ-77", inc7["id"], "LEGITIMATE")
h.check("R4-04-06 historical review under a non-governing LQ is "
        "refused", is_client_error(s), repr((s, b)))

inst8, _c8, party8 = make_instance("R404-06b", REPORT, rep_ver)
s, expl8 = explain(inst8, party8, D(107, 10))
h.check("R4-04-06 setup report PHONE explanation completes (guard)",
        s == 201, repr((s, expl8)))
s, b = review("LQ-02", expl8["id"], "LEGITIMATE")
h.check("R4-04-06 historical review of a non-governed category "
        "(report explanation) is refused", is_client_error(s),
        repr((s, b)))

inst9, _c9, party9 = make_instance("R404-06c", INITIAL, init_ver)
s, expl9 = explain(inst9, party9, D(107, 10),
                   method="IN_PERSON")
h.check("R4-04-06 setup in-person initial explanation completes "
        "(guard)", s == 201, repr((s, expl9)))
s, b = review("LQ-02", expl9["id"], "LEGITIMATE")
h.check("R4-04-06 historical review of a non-governed category "
        "(in-person initial explanation) is refused",
        is_client_error(s), repr((s, b)))

inst10, _c10, party10 = make_instance("R404-06d", CHANGE, chg_ver)
s, inc10 = explain(inst10, party10, D(19, 10),
                   outcome="INCOMPLETE")
h.check("R4-04-06 setup governed historical INCOMPLETE is recorded "
        "(guard)", s == 201, repr((s, inc10)))
s, b = review("LQ-02", inc10["id"], "LEGITIMATE")
h.check("R4-04-06 correctly bound historical review still registers "
        "(guard)", s == 201 and b.get("decision") == "LEGITIMATE",
        repr((s, b)))

h.finish()
