"""RW-6 Stage 2 R4-01: JST DATE interval vs UTC instant unified comparison.

GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R3-20261207 (M27 PARTIAL, P1):
  _fact_interval() placed a DATE fact's day boundaries on the UTC axis
  (UTC midnight), but a Japanese statutory DATE denotes the JST natural
  day. On the UTC comparison axis a DATE fact D therefore spans
  [D-1 15:00Z, D 15:00Z), NOT [D 00:00Z, D+1 00:00Z).

  Frozen counterexample: explanation completed 2026-11-19 16:00 UTC
  (= 2026-11-20 01:00 JST); conclusion fact 2026-11-20 at DATE
  precision. Both belong to the same Japanese natural day, so strict
  precedence of the explanation cannot be proven and COMPLIANT must
  NOT be returned. The pre-fix code returned COMPLIANT.

  D-1 limited contract preserved: naive DATETIME = UTC. That contract
  must not be extended to statutory DATE day boundaries.

Coverage: DATE<->DATETIME cross-day counterexamples in both directions
(explanation/conclusion compliance), DATE-precision exemption
(branch B) whole-day coverage, DATE-precision consent/provision-gate
authorisation intervals, and DATE-precision LQ-02 (PHONE change
explanation) whole-day coverage.
"""
from datetime import date, timedelta

import g104harness as h
import test_g104_rework_stage2b as fixtures
import test_g104_rework_stage2c as s2c

PHONE_CONDS = {"identity_verified": True, "materials_delivered": True,
               "qa_possible": True, "understanding": True}


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def get(path):
    return fixtures.get(path)


# ---------------------------------------------------------------------------
# 1. Explanation vs conclusion: DATE <-> DATETIME both directions.
#    Fixture pattern follows stage2c precision_comparison (M19).
# ---------------------------------------------------------------------------
def compliant_case(material_at, conclusion_at, precision, expected, label):
    contract, party = fixtures.contract_fixture()
    terms, _, snapshot = fixtures.terms(contract, party, 2)
    ce = post("/conclusion-events", fixtures.event(
        contract, terms_version_id=terms, fact_at=conclusion_at,
        fact_precision=precision))
    payload = fixtures.draft("EXPLANATION_INITIAL", contract, party,
                             subject_refs={"conclusion_event_id": ce["id"]})
    payload["content_snapshot"]["explained_terms"] = snapshot
    inst = fixtures.issue(payload)
    h.sql(f"UPDATE document_instances SET issued_at='2026-11-18 00:00:00' "
          f"WHERE id={inst['id']}")
    # R5 fixture repair (R5-05-A ruling, assertions unchanged): when
    # the explanation end is a DATE fact, a delivery completed on
    # that same DATE cannot prove D <= E (left.upper <= right.lower
    # fails for two same-day DATE facts), so the bound delivery is
    # placed on the previous DATE, whose interval provably precedes
    # the explanation day. The explanation-vs-conclusion comparison
    # under test is untouched.
    delivery_at = material_at
    if len(material_at) == 10:
        delivery_at = (date.fromisoformat(material_at)
                       - timedelta(days=1)).isoformat()
    delivery = s2c.manual(inst, party, "HAND", "DELIVERED_BASIS",
                          at=delivery_at)
    s2c.verify(delivery, delivery["events"][0])
    post("/explanations", fixtures.explain(
        inst, party, delivery_id=delivery["id"], ended_at=material_at))
    actual = get(f"/criteria/expl-compliant?contract_id={contract}"
                 f"&conclusion_event_id={ce['id']}")
    h.check(label, actual["compliant"] is expected
            and (expected or actual.get("branch") is None),
            repr(actual))


def compliance_matrix():
    # GPT frozen counterexample: same JST natural day -> NOT compliant.
    compliant_case("2026-11-19T16:00:00Z", "2026-11-20", "DATE", False,
                   "R4-01-01 GPT counterexample: expl 2026-11-19T16:00Z "
                   "(JST 11-20 01:00) vs conclusion DATE 2026-11-20 "
                   "is NOT strictly before")
    # Instant exactly at the JST start of the conclusion DATE day.
    compliant_case("2026-11-19T15:00:00Z", "2026-11-20", "DATE", False,
                   "R4-01-02 expl at JST start of conclusion DATE day "
                   "(2026-11-19T15:00Z) is NOT strictly before")
    # Instant just before the JST day starts: genuinely previous day.
    compliant_case("2026-11-19T14:59:59Z", "2026-11-20", "DATE", True,
                   "R4-01-03 expl 2026-11-19T14:59:59Z (JST 11-19 23:59:59) "
                   "is strictly before DATE 2026-11-20")
    compliant_case("2026-11-19T14:00:00Z", "2026-11-20", "DATE", True,
                   "R4-01-04 expl 2026-11-19T14:00Z (JST 11-19) is strictly "
                   "before DATE 2026-11-20 (guard)")
    # Reverse direction: DATE explanation vs DATETIME conclusion.
    compliant_case("2026-11-19", "2026-11-19T15:00:00Z", "DATETIME", True,
                   "R4-01-05 DATE expl 2026-11-19 ends at JST day end "
                   "2026-11-19T15:00Z = conclusion instant: strictly before")
    compliant_case("2026-11-19", "2026-11-19T14:00:00Z", "DATETIME", False,
                   "R4-01-06 DATE expl 2026-11-19 vs conclusion instant "
                   "inside that JST day (14:00Z) cannot prove precedence")
    compliant_case("2026-11-20", "2026-11-19T16:00:00Z", "DATETIME", False,
                   "R4-01-07 DATE expl 2026-11-20 vs conclusion instant "
                   "2026-11-19T16:00Z (JST 11-20 01:00, inside expl day) "
                   "cannot prove precedence (guard)")
    compliant_case("2026-11-20", "2026-11-20T15:00:00Z", "DATETIME", True,
                   "R4-01-08 DATE expl 2026-11-20 fully precedes conclusion "
                   "at its JST day end 2026-11-20T15:00:00Z")
    # DATE vs DATE (both sides shift together; semantics unchanged).
    compliant_case("2026-11-19", "2026-11-20", "DATE", True,
                   "R4-01-09 DATE 2026-11-19 strictly before DATE 2026-11-20 "
                   "(guard)")
    compliant_case("2026-11-20", "2026-11-20", "DATE", False,
                   "R4-01-10 same DATE on both sides cannot prove strict "
                   "precedence (guard)")


# ---------------------------------------------------------------------------
# 2. Consent / provision-gate authorisation interval vs DATE fact.
# ---------------------------------------------------------------------------
def consent_case(valid_from, valid_to, fact_at, expected, label):
    inst, _, party = s2c.issued()
    auth = s2c.consent(party)
    vf = valid_from.replace("T", " ").replace("Z", "")
    to_sql = ("NULL" if valid_to is None
              else f"'{valid_to.replace('T', ' ').replace('Z', '')}'")
    h.sql(f"UPDATE electronic_consents SET valid_from='{vf}', "
          f"valid_to={to_sql} WHERE id={auth['id']}")
    h.sql(f"UPDATE consent_grants SET grant_valid_from='{vf}', "
          f"grant_valid_to={to_sql} WHERE consent_id={auth['id']}")
    row = s2c.manual(inst, party, "EMAIL_SEND", "RECORD_COMPLETED",
                     at=fact_at, record_format="PDF")
    s2c.verify(row, row["events"][0])
    s2c.completion(label, inst, row,
                   "LEGAL" if expected else "UNVERIFIED", expected)


def consent_matrix():
    consent_case("2026-11-19T16:00:00Z", None, "2026-11-20", False,
                 "R4-01-11 consent starting inside the JST day "
                 "(2026-11-19T16:00Z) does not authorise a DATE "
                 "2026-11-20 delivery")
    consent_case("2026-11-19T15:00:00Z", None, "2026-11-20", True,
                 "R4-01-12 consent from the exact JST day start "
                 "(2026-11-19T15:00:00Z) authorises DATE 2026-11-20")
    consent_case("2026-11-01T00:00:00Z", "2026-11-20T15:00:00Z",
                 "2026-11-20", True,
                 "R4-01-13 consent ending exactly at the JST day end "
                 "(2026-11-20T15:00:00Z) authorises DATE 2026-11-20")
    consent_case("2026-11-01T00:00:00Z", "2026-11-20T14:00:00Z",
                 "2026-11-20", False,
                 "R4-01-14 consent ending inside the JST day "
                 "(2026-11-20T14:00Z) does not authorise DATE 2026-11-20 "
                 "(guard)")
    consent_case("2026-11-19T16:00:00Z", None, "2026-11-19T17:00:00Z",
                 True,
                 "R4-01-15 DATETIME fact after consent start stays "
                 "authorised (point semantics unchanged, guard)")


# ---------------------------------------------------------------------------
# 3. DATE-precision exemption (branch B): whole JST day must be covered.
# ---------------------------------------------------------------------------
def exemption_case(valid_from, valid_to, fact_at, precision, expected, label):
    contract, party = fixtures.contract_fixture()
    row = post("/exemptions", dict(party_id=party, legal_basis="RULE30-1",
                                   qualification_evidence="proof"))
    post(f"/exemptions/{row['id']}/confirm",
         dict(valid_from=valid_from, valid_to=valid_to), 200,
         client=fixtures.executive)
    ce = post("/conclusion-events", fixtures.event(
        contract, fact_at=fact_at, fact_precision=precision))
    actual = get(f"/criteria/expl-compliant?contract_id={contract}"
                 f"&conclusion_event_id={ce['id']}")
    h.check(label, actual["compliant"] is expected
            and (not expected or actual.get("branch") == "B"),
            repr(actual))


def exemption_matrix():
    exemption_case("2026-11-19T16:00:00Z", None, "2026-11-20", "DATE",
                   False,
                   "R4-01-16 exemption starting inside the JST day "
                   "(2026-11-19T16:00Z) does not exempt DATE 2026-11-20")
    exemption_case("2026-11-19T15:00:00Z", None, "2026-11-20", "DATE",
                   True,
                   "R4-01-17 exemption from the exact JST day start "
                   "exempts DATE 2026-11-20 (guard)")
    exemption_case("2026-11-01T00:00:00Z", "2026-11-20T14:00:00Z",
                   "2026-11-20", "DATE", False,
                   "R4-01-18 exemption ending inside the JST day "
                   "(2026-11-20T14:00Z) does not exempt DATE 2026-11-20")
    exemption_case("2026-11-01T00:00:00Z", "2026-11-20T15:00:00Z",
                   "2026-11-20", "DATE", True,
                   "R4-01-19 exemption ending exactly at the JST day end "
                   "exempts DATE 2026-11-20 (guard)")
    exemption_case("2026-11-19T16:00:00Z", None, "2026-11-20T10:00:00Z",
                   "DATETIME", True,
                   "R4-01-20 DATETIME conclusion judged at its instant "
                   "against the exemption (point semantics unchanged, "
                   "guard)")


# ---------------------------------------------------------------------------
# 4. DATE-precision LQ-02 coverage for PHONE change explanations.
# ---------------------------------------------------------------------------
def set_lq(status, effective_from):
    s, b = fixtures.manager.call("POST", h.G104 + "/legal-confirmations", {
        "lq_id": "LQ-02", "status": status, "owner": "法務確認担当",
        "basis_ref": f"basis-{status}-{effective_from}",
        "scope": "変更説明の電話完了可否", "effective_from": effective_from,
    })
    h.check(f"LQ-02 {status} from {effective_from} registered",
            s in (200, 201), repr((s, b)))


def phone_explain(inst, party, ended_at):
    return fixtures.manager.call("POST", h.G104 + "/explanations", {
        "instance_id": inst["id"], "party_id": party, "method": "PHONE",
        "method_conditions": PHONE_CONDS,
        "started_at": ended_at,
        "ended_at": ended_at,
        "outcome": "COMPLETED", "understanding_confirmed": True,
    })


def lq_matrix():
    _, _, chg_ver = h.ensure_active_template(fixtures.manager,
                                             fixtures.executive,
                                             "EXPLANATION_CHANGE")
    # R5 fixture correction (R5-03-A ruling, assertions unchanged):
    # this scenario originally registered CONFIRMED versions
    # effective 2026-11-19/20 -- elapsed periods at registration
    # time (test-stack now is 2026-11-30) with no prior CONFIRMED
    # coverage, which is exactly the retroactive new-coverage
    # registration R5-03-A now forbids in the upsert itself. The
    # scenario is re-anchored to December 2026 with identical
    # relative geometry; every assertion is unchanged.
    # First LQ-02 version starts INSIDE the JST day of 2026-12-20
    # (day = [2026-12-19T15:00Z, 2026-12-20T15:00Z)).
    set_lq("CONFIRMED", "2026-12-19T16:00:00Z")
    party = h.clone_party(fixtures.tag())
    contract = h.clone_contract(fixtures.tag(), owner_party_id=party)
    inst = h.create_and_issue_doc(fixtures.manager, fixtures.executive,
                                  "EXPLANATION_CHANGE", chg_ver,
                                  contract, party)
    s, b = phone_explain(inst, party, "2026-12-20")
    h.check("R4-01-21 DATE 2026-12-20 PHONE completion is rejected when "
            "LQ-02 only became CONFIRMED inside that JST day "
            "(2026-12-19T16:00Z)", 400 <= s < 500, repr((s, b)))
    s, b = phone_explain(inst, party, "2026-12-19T17:00:00Z")
    h.check("R4-01-22 DATETIME PHONE completion after the CONFIRMED "
            "instant stays accepted (point semantics unchanged, guard)",
            s == 201, repr((s, b)))
    # A version effective from the exact JST start of 2026-12-21 covers
    # that whole DATE day.
    set_lq("CONFIRMED", "2026-12-20T15:00:00Z")
    s, b = phone_explain(inst, party, "2026-12-21")
    h.check("R4-01-23 DATE 2026-12-21 PHONE completion is accepted when "
            "LQ-02 covers the whole JST day from 2026-12-20T15:00:00Z",
            s == 201, repr((s, b)))


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive = h.demo(2), h.guest()
    s2c.evidence, _ = h.make_stored_file("stage2l")
    for section in (compliance_matrix, consent_matrix, exemption_matrix,
                    lq_matrix):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError,
                ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
