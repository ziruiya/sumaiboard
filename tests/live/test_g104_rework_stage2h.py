"""RW-6 Stage 2 R3 sub-batch D: STAGE0-M20 LQ temporal intervals.

Frozen rule (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R2-20261207 s2.4):
  1. LQ confirmation records must be queryable at a specified fact time,
     returning the rule version effective then (basis / owner / scope /
     effective interval carried explicitly).
  2. A later revocation / new rule does NOT retroactively negate an
     explanation completed while a CONFIRMED version was effective;
     completion is judged at the explanation FACT time, not evaluation time.
  3. A PHONE explanation from an unconfirmed period is NOT upgraded by a
     later ordinary confirmation.
  4. A confirmed original-determination error is registered as its own
     correction fact and affected historical explanations are marked for
     verification (dedicated LQ correction tasks; the M13
     manual_verification_correction_tasks are verification-specific and
     are NOT reused).
  5. Historical re-legitimisation requires an independent, explicit,
     evidenced historical review -- never an ordinary LQ status switch.
  6. Legacy records keep their history; where rule version / effective
     time / scope cannot be proven, applicability is marked
     HISTORICAL_UNCONFIRMED and the latest CONFIRMED is never backfilled
     over all history.
  7. Guards: first explanations still forbid PHONE; the report PHONE
     path (s10.5) is judged independently of LQ-02.
"""
import uuid

import g104harness as h

CHANGE = "EXPLANATION_CHANGE"
INITIAL = "EXPLANATION_INITIAL"
REPORT = "PERIODIC_REPORT"
PHONE_CONDS = {"identity_verified": True, "materials_delivered": True,
               "qa_possible": True, "understanding": True}


def post(path, payload, *, client=None, raw_client=None):
    c = raw_client or client or manager
    return c.call("POST", f"{h.G104}{path}", payload)


def get(path, *, client=None):
    return (client or manager).call("GET", f"{h.G104}{path}")


def is_client_error(status):
    return 400 <= status < 500


def clone_pair(tag):
    party = h.clone_party(tag)
    contract = h.clone_contract(tag, owner_party_id=party)
    return party, contract


def set_lq(status, effective_from, lq_id="LQ-02"):
    """Upsert with an explicit effective_from; on the base tree the field
    is unknown and the upsert is rejected, so fall back to the plain
    current-state upsert (base behaviour) to keep the scenario moving."""
    s, b = post("/legal-confirmations", {
        "lq_id": lq_id, "status": status, "owner": "法務確認担当",
        "basis_ref": f"basis-{status}-{effective_from}",
        "scope": "変更説明の電話完了可否", "effective_from": effective_from,
    })
    if s in (200, 201):
        return s, b
    s2, b2 = post("/legal-confirmations", {
        "lq_id": lq_id, "status": status, "owner": "法務確認担当",
        "basis_ref": f"basis-{status}", "scope": "変更説明の電話完了可否",
    })
    return s2, b2


def make_instance(tag, doc_type, ver_id):
    party, contract = clone_pair(tag)
    inst = h.create_and_issue_doc(manager, executive, doc_type, ver_id,
                                  contract, party)
    return inst, party


def explain(inst, party, ended_at, outcome="COMPLETED", method="PHONE"):
    payload = {
        "instance_id": inst["id"], "party_id": party, "method": method,
        "method_conditions": PHONE_CONDS if method == "PHONE" else {},
        "started_at": ended_at, "ended_at": ended_at,
        "outcome": outcome, "understanding_confirmed": outcome == "COMPLETED",
    }
    if outcome != "COMPLETED":
        payload["incomplete_reason"] = "確認未了のため完了扱いにしない"
    return post("/explanations", payload)


def at_query(at, lq_id="LQ-02"):
    try:
        return get(f"/legal-confirmations/{lq_id}/at?at={at}")
    except Exception as exc:
        return 0, repr(exc)


def versions_of(lq_id="LQ-02"):
    try:
        s, body = get(f"/legal-confirmations/{lq_id}/versions")
    except Exception as exc:
        return 0, repr(exc)
    return s, body


h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive
finance = h.demo(3)      # user 3, hq_finance
anon = h.Client()

_, _, chg_ver = h.ensure_active_template(manager, executive, CHANGE)
_, _, init_ver = h.ensure_active_template(manager, executive, INITIAL)
_, _, rep_ver = h.ensure_active_template(manager, executive, REPORT)
evf, ev_sha = h.make_stored_file("stage2h-evidence")

# ---------------------------------------------------------------------------
# M20-03 (rule 3): PHONE explanation in an UNCONFIRMED period, then an
# ordinary later confirmation must NOT retroactively upgrade it.
# ---------------------------------------------------------------------------
# R5 fixture correction (R5-03-A ruling
# SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208; same disposition as
# sub-batch C applied to stage2n/stage2l/stage2s): this scenario
# originally registered the first LQ-02 CONFIRMED version effective
# 2026-09-01 -- an elapsed period at registration time (test-stack now
# is 2026-11-30) with no prior CONFIRMED coverage, i.e. exactly the
# retroactive new-coverage registration R5-03-A now forbids in the
# upsert itself (red trace on fb00511: the explicit upsert was refused,
# the set_lq fallback silently substituted a now-effective version, and
# M20-01/M20-02 plus the version-list checks failed downstream). The
# scenario is re-anchored into the window 2026-11-10..2026-12-17
# (unconfirmed facts 2026-11-10/12, CONFIRMED from 2026-12-01, inside
# facts 2026-12-03/05, revocation 2026-12-10, revoked fact
# 2026-12-15): the interval ORDER and every containment relation are
# unchanged and every assertion is unchanged, but the absolute spans
# are compressed -- a geometry-preserving shift is impossible here,
# because the CONFIRMED registration must be future-effective
# (>= 2026-11-30) while this suite runs BEFORE stage2l on the shared
# regression stack and stage2l's already-corrected anchor registers
# its first LQ-02 version at 2026-12-19T16:00Z, so every stage2h
# version must precede that instant (monotonic effective_from). No
# expectation in this suite depended on a LEGITIMATE review
# substituting completion/understanding facts (R5-03-B): M20-05 asserts
# review registration and that the reviewed row stays INCOMPLETE, which
# already conforms, so no expectation correction was needed.
inst_a, party_a = make_instance("M20-03a", CHANGE, chg_ver)
s, b = explain(inst_a, party_a, "2026-11-10T10:00:00Z")
h.check("M20-03 PHONE change explanation before any LQ-02 confirmation is rejected",
        is_client_error(s), repr((s, b)))
s, b = set_lq("CONFIRMED", "2026-12-01T00:00:00Z")
h.check("M20 setup LQ-02 CONFIRMED effective 2026-12-01 is registered",
        s in (200, 201), repr((s, b)))
if isinstance(b, dict):
    h.check("M20 setup upsert returns a version with effective interval",
            isinstance(b.get("current_version"), dict)
            and b["current_version"].get("effective_from") is not None
            and b["current_version"].get("status") == "CONFIRMED",
            repr(b))
s, b = explain(inst_a, party_a, "2026-11-10T10:00:00Z")
h.check("M20-03 later ordinary CONFIRMED does NOT upgrade the unconfirmed-period PHONE explanation",
        is_client_error(s), repr((s, b)))

# An INCOMPLETE record of that period stays the historical fact (used by
# the rule-5 historical review below).
s, inc_a = explain(inst_a, party_a, "2026-11-12T10:00:00Z", outcome="INCOMPLETE")
h.check("M20-03 PHONE explanation in unconfirmed period can be recorded INCOMPLETE",
        s == 201, repr((s, inc_a)))

# ---------------------------------------------------------------------------
# M20-01/02 (rules 1-2): completion inside the CONFIRMED interval; a later
# revocation does not negate it, and a backdated fact inside the interval
# is still judged by the version effective at the fact time.
# ---------------------------------------------------------------------------
inst_b, party_b = make_instance("M20-01a", CHANGE, chg_ver)
s, expl_b = explain(inst_b, party_b, "2026-12-03T10:00:00Z")
h.check("M20-01 PHONE change explanation inside CONFIRMED interval completes",
        s == 201 and expl_b.get("outcome") == "COMPLETED", repr((s, expl_b)))
s, b = set_lq("UNRESOLVED", "2026-12-10T00:00:00Z")
h.check("M20 setup LQ-02 revocation (UNRESOLVED) effective 2026-12-10 is registered",
        s in (200, 201), repr((s, b)))
inst_c, party_c = make_instance("M20-02a", CHANGE, chg_ver)
s, expl_c = explain(inst_c, party_c, "2026-12-05T10:00:00Z")
h.check("M20-02 fact inside the earlier CONFIRMED interval still completes after revocation (fact-time judgement)",
        s == 201 and expl_c.get("outcome") == "COMPLETED", repr((s, expl_c)))
s, b = explain(inst_c, party_c, "2026-12-15T10:00:00Z")
h.check("M20-02 fact inside the revoked interval does NOT complete",
        is_client_error(s), repr((s, b)))
s, rows = get(f"/explanations?instance_id={inst_b['id']}")
mine = [r for r in rows if r.get("id") == (expl_b.get("id") if isinstance(expl_b, dict) else None)] \
    if s == 200 and isinstance(rows, list) else []
h.check("M20-02 historical COMPLETED explanation is not retroactively negated by the revocation",
        len(mine) == 1 and mine[0]["outcome"] == "COMPLETED", repr((s, rows)))

# ---------------------------------------------------------------------------
# M20-01 (rule 1): point-in-time query returns the version effective then;
# outside every interval the answer is unconfirmed, never the latest state.
# ---------------------------------------------------------------------------
s, q = at_query("2026-12-05T00:00:00Z")
h.check("M20-01 at-query inside CONFIRMED interval returns CONFIRMED version with basis/owner/scope/interval",
        s == 200 and isinstance(q, dict) and q.get("status") == "CONFIRMED"
        and q.get("applicability") == "EFFECTIVE"
        and isinstance(q.get("version"), dict)
        and q["version"].get("basis_ref") and q["version"].get("owner")
        and q["version"].get("scope")
        and q["version"].get("effective_from") is not None,
        repr((s, q)))
s, q = at_query("2026-12-15T00:00:00Z")
h.check("M20-01 at-query inside revoked interval returns UNRESOLVED version",
        s == 200 and isinstance(q, dict) and q.get("status") == "UNRESOLVED"
        and q.get("applicability") == "EFFECTIVE", repr((s, q)))
s, q = at_query("2026-11-15T00:00:00Z")
h.check("M20-01 at-query before the first interval is UNCONFIRMED (not backfilled with a later CONFIRMED)",
        s == 200 and isinstance(q, dict) and q.get("status") != "CONFIRMED"
        and q.get("applicability") != "EFFECTIVE", repr((s, q)))
s, vers = versions_of()
h.check("M20-01 version list shows closed first interval and open second interval",
        s == 200 and isinstance(vers, list) and len(vers) == 2
        and vers[0].get("status") == "CONFIRMED"
        and (vers[0].get("effective_to") or "").startswith("2026-12-10")
        and vers[1].get("status") == "UNRESOLVED"
        and vers[1].get("effective_to") is None,
        repr((s, vers)))
s, b = post("/legal-confirmations", {
    "lq_id": "LQ-02", "status": "CONFIRMED", "owner": "法務確認担当",
    "basis_ref": "basis-out-of-order", "scope": "変更説明の電話完了可否",
    "effective_from": "2026-12-05T00:00:00Z",
})
h.check("M20-01 out-of-order effective_from (before the latest version) is rejected",
        is_client_error(s), repr((s, b)))

# ---------------------------------------------------------------------------
# M20-06 (rule 6): a legacy record inserted with only a history snapshot
# (no provable version interval) is never backfilled: point queries stay
# unconfirmed and the record is flagged HISTORICAL_UNCONFIRMED.
# ---------------------------------------------------------------------------
legacy_hist = ('[{"status":"CONFIRMED","owner":"旧担当","basis_ref":"旧根拠",'
               '"scope":"変更説明","decided_by":2,'
               '"decided_at":"2025-04-01T00:00:00Z"}]')
h.sql("INSERT INTO legal_confirmation_records (tenant_id, lq_id, status, owner, "
      "basis_ref, scope, decided_by, decided_at, history, created_by, updated_by) "
      "VALUES (1, 'LQ-99', 'CONFIRMED', '旧担当', '旧根拠', '変更説明', 2, "
      f"'2025-04-01 00:00:00', '{legacy_hist}', 2, 2)")
s, q = at_query("2025-06-01T00:00:00Z", lq_id="LQ-99")
h.check("M20-06 legacy LQ-99 at-query is not backfilled CONFIRMED from the current row",
        s == 200 and isinstance(q, dict) and q.get("status") != "CONFIRMED"
        and q.get("applicability") == "HISTORICAL_UNCONFIRMED", repr((s, q)))
s, rows = get("/legal-confirmations")
mine = [r for r in rows if r.get("lq_id") == "LQ-99"] if s == 200 and isinstance(rows, list) else []
h.check("M20-06 legacy LQ-99 record is flagged HISTORICAL_UNCONFIRMED in the list view",
        len(mine) == 1 and mine[0].get("historical_applicability") == "HISTORICAL_UNCONFIRMED",
        repr((s, mine)))
h.check("M20-06 legacy LQ-99 original history snapshot is preserved",
        len(mine) == 1 and isinstance(mine[0].get("history"), list)
        and len(mine[0]["history"]) == 1
        and mine[0]["history"][0].get("basis_ref") == "旧根拠",
        repr(mine))

# ---------------------------------------------------------------------------
# M20-04 (rule 4): a confirmed original-determination error is registered
# as its own correction fact; affected historical explanations (PHONE /
# EXPLANATION_CHANGE / COMPLETED with fact time in the affected interval)
# are marked with dedicated LQ correction review tasks.
# ---------------------------------------------------------------------------
def correct_lq(**overrides):
    payload = {"correction_kind": "ORIGINAL_DETERMINATION_ERROR",
               "reason": "当初の法務確認判定が誤りであったことが判明した",
               "evidence_file_id": evf,
               "affected_from": "2026-12-01T00:00:00Z",
               "affected_to": "2026-12-10T00:00:00Z"}
    payload.update(overrides)
    return post("/legal-confirmations/LQ-02/corrections", payload)


s, b = post("/legal-confirmations/LQ-02/corrections",
            {"correction_kind": "ORIGINAL_DETERMINATION_ERROR",
             "evidence_file_id": evf,
             "affected_from": "2026-12-01T00:00:00Z",
             "affected_to": "2026-12-10T00:00:00Z"})
h.check("M20-04 correction without reason is rejected", is_client_error(s), repr((s, b)))
s, b = post("/legal-confirmations/LQ-02/corrections",
            {"correction_kind": "ORIGINAL_DETERMINATION_ERROR", "reason": "理由あり",
             "affected_from": "2026-12-01T00:00:00Z",
             "affected_to": "2026-12-10T00:00:00Z"})
h.check("M20-04 correction without evidence is rejected", is_client_error(s), repr((s, b)))
s, b = correct_lq()
h.check("M20-04 correction fact is registered (201) with evidence hash and actor",
        s == 201 and isinstance(b, dict) and b.get("evidence_sha256") == ev_sha
        and b.get("corrected_by") is not None and b.get("corrected_at") is not None,
        repr((s, b)))
corr = b if isinstance(b, dict) else {}
try:
    s, tasks = get("/legal-confirmations/LQ-02/correction-tasks")
except Exception as exc:
    s, tasks = 0, repr(exc)
task_expl_ids = {int(t["explanation_record_id"]) for t in tasks} \
    if s == 200 and isinstance(tasks, list) else set()
expected_ids = {int(e["id"]) for e in (expl_b, expl_c)
                if isinstance(e, dict) and e.get("outcome") == "COMPLETED"}
h.check("M20-04 correction tasks mark exactly the affected completed PHONE explanations for verification",
        s == 200 and task_expl_ids == expected_ids
        and all(t.get("status") == "OPEN" for t in tasks)
        and all(int(t.get("correction_id") or 0) == int(corr.get("id") or -1) for t in tasks),
        repr((s, tasks)))
s, rows = get(f"/explanations?instance_id={inst_b['id']}")
mine = [r for r in rows if r.get("id") == (expl_b.get("id") if isinstance(expl_b, dict) else None)] \
    if s == 200 and isinstance(rows, list) else []
h.check("M20-04 correction registration does not itself rewrite the historical explanation outcome",
        len(mine) == 1 and mine[0]["outcome"] == "COMPLETED", repr((s, rows)))
s, b = correct_lq()
try:
    s2, tasks2 = get("/legal-confirmations/LQ-02/correction-tasks")
    n_tasks2 = len(tasks2) if s2 == 200 and isinstance(tasks2, list) else -1
except Exception:
    n_tasks2 = -1
h.check("M20-04 a second correction does not duplicate tasks for the same explanations",
        n_tasks2 == len(expected_ids), repr((s, n_tasks2)))
s, b = post("/legal-confirmations/LQ-02/corrections",
            {"correction_kind": "ORIGINAL_DETERMINATION_ERROR", "reason": "理由",
             "evidence_file_id": evf,
             "affected_from": "2026-12-01T00:00:00Z",
             "affected_to": "2026-12-10T00:00:00Z"}, raw_client=finance)
h.check("M20-04 hq_finance cannot register an LQ correction", s == 403, repr((s, b)))

# ---------------------------------------------------------------------------
# M20-05 (rule 5): historical re-legitimisation only via an independent,
# explicit, evidenced historical review bound to the specific explanation.
# ---------------------------------------------------------------------------
def review(payload, client=None):
    return post("/legal-confirmations/LQ-02/historical-reviews", payload,
                raw_client=client) if client else post(
                    "/legal-confirmations/LQ-02/historical-reviews", payload)


inc_id = inc_a.get("id") if isinstance(inc_a, dict) else None
s, b = review({"explanation_id": inc_id, "decision": "LEGITIMATE"})
h.check("M20-05 historical review without evidence is rejected",
        is_client_error(s), repr((s, b)))
s, b = review({"explanation_id": 99999999, "decision": "LEGITIMATE",
               "evidence_file_id": evf, "reason": "証憑確認済み"})
h.check("M20-05 historical review for a nonexistent explanation is rejected",
        is_client_error(s), repr((s, b)))
s, rev = review({"explanation_id": inc_id, "decision": "LEGITIMATE",
                 "evidence_file_id": evf, "reason": "当時の通話記録と資料送付証憑を確認した"})
h.check("M20-05 evidenced historical review is registered (201) bound to the explanation",
        s == 201 and isinstance(rev, dict)
        and int(rev.get("explanation_record_id") or 0) == int(inc_id or -1)
        and rev.get("decision") == "LEGITIMATE"
        and rev.get("evidence_sha256") == ev_sha
        and rev.get("reviewed_by") is not None,
        repr((s, rev)))
s, b = review({"explanation_id": inc_id, "decision": "LEGITIMATE",
               "evidence_file_id": evf, "reason": "二重登録の試行"})
h.check("M20-05 second historical review of the same explanation is refused",
        is_client_error(s), repr((s, b)))
try:
    s, revs = get("/legal-confirmations/LQ-02/historical-reviews")
except Exception as exc:
    s, revs = 0, repr(exc)
h.check("M20-05 historical reviews are listable and the stored explanation outcome itself is not rewritten by the review",
        s == 200 and isinstance(revs, list) and len(revs) == 1,
        repr((s, revs)))
s, rows = get(f"/explanations?instance_id={inst_a['id']}")
mine = [r for r in rows if r.get("id") == inc_id] if s == 200 and isinstance(rows, list) else []
h.check("M20-05 reviewed INCOMPLETE explanation row remains INCOMPLETE (review is a separate fact)",
        len(mine) == 1 and mine[0]["outcome"] == "INCOMPLETE", repr((s, rows)))

# ---------------------------------------------------------------------------
# Guards (rule 7): first explanations still forbid PHONE; the report PHONE
# path (s10.5) is independent of LQ-02.
# ---------------------------------------------------------------------------
inst_g1, party_g1 = make_instance("M20-G1", INITIAL, init_ver)
s, b = explain(inst_g1, party_g1, "2026-12-04T10:00:00Z")
h.check("M20-GUARD initial explanation PHONE COMPLETED is still forbidden even inside a CONFIRMED interval",
        is_client_error(s), repr((s, b)))
inst_g2, party_g2 = make_instance("M20-G2", REPORT, rep_ver)
s, b = explain(inst_g2, party_g2, "2026-12-17T10:00:00Z")
h.check("M20-GUARD report PHONE completion (s10.5) still succeeds in a non-CONFIRMED LQ-02 period",
        s == 201 and b.get("outcome") == "COMPLETED", repr((s, b)))

h.finish()
