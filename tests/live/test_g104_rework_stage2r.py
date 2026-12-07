"""RW-6 Stage 2 R4 sub-batch G: R4-09 (R3-COV02-M06-01).

EXPIRY_NATURAL on an explanation exemption whose confirmed record has
valid_to=None must not accept a caller-supplied past valid_to in the
end call: a record with no pre-determined end was never confirmed to
expire at that instant, so back-filling the date retroactively marks
the qualification as naturally expired without any factual basis.

Natural expiry must rest on one of:
  (a) the valid_to predetermined at confirmation time (the end call
      may only confirm that already-fixed instant, in the past), or
  (b) a formally verified real expiry fact. The end endpoint carries
      no verification / evidence binding, so path (b) does not exist
      on this route and the call must be rejected with the legitimate
      alternatives named (predetermine valid_to at confirmation, or
      use FUTURE_REVOCATION / ORIGINAL_ERROR as applicable).

FUTURE_REVOCATION and ORIGINAL_ERROR are untouched.
"""
import g104harness as h
import test_g104_rework_stage2b as fixtures

BEFORE = "2026-11-19T10:00:00Z"
PAST_END = "2026-11-20T10:00:00Z"
OTHER_PAST = "2026-11-25T10:00:00Z"
AFTER_END = "2026-11-21T10:00:00Z"
NOT_YET = "2026-12-15T00:00:00Z"
FUTURE = "2027-01-01T00:00:00Z"
AFTER_FUTURE = "2027-01-02T00:00:00Z"
VALID_FROM = "2026-11-01T00:00:00Z"


def post(path, payload, status=201, reason=None, client=None):
    return fixtures.post(path, payload, status, reason, client)


def ready(contract, at, expected, label):
    actual = fixtures.get(f"/criteria/expl-ready?contract_id={contract}&at={at}")
    h.check(label, actual["ready"] is expected and (
        expected or (actual.get("branch") is None
                     and any("指定時点" in reason for reason in actual.get("reasons", [])))
    ), repr(actual))


def make_exemption(valid_to):
    contract, party = fixtures.contract_fixture()
    row = post("/exemptions", dict(party_id=party, legal_basis="RULE30-1",
                                   qualification_evidence="proof"))
    post(f"/exemptions/{row['id']}/confirm",
         dict(valid_from=VALID_FROM, valid_to=valid_to),
         200, client=fixtures.executive)
    return contract, party, row["id"]


def exemption_state(party, exemption_id):
    rows = fixtures.get(f"/exemptions?party_id={party}")
    return next(r for r in rows if r["id"] == exemption_id)


def retroactive_backfill_rejected():
    # GPT counterexample: valid_to=None at confirmation, caller fills a
    # past valid_to in the end call and claims natural expiry.
    contract, party, ex_id = make_exemption(None)
    path = f"/exemptions/{ex_id}/end"
    body = post(path, dict(end_kind="EXPIRY_NATURAL", valid_to=PAST_END,
                           end_reason="natural expiry"), 422, "valid_to")
    h.check("R4-09-01 rejection names the predetermined-valid_to basis",
            "既定された valid_to" in str(body.get("detail")), repr(body))
    post(path, dict(end_kind="EXPIRY_NATURAL", valid_to=OTHER_PAST,
                    end_reason="natural expiry"), 422, "valid_to")
    post(path, dict(end_kind="EXPIRY_NATURAL",
                    end_reason="natural expiry"), 422, "valid_to")
    state = exemption_state(party, ex_id)
    h.check("R4-09-02 rejected backfill leaves the exemption CONFIRMED and open",
            state["status"] == "CONFIRMED" and state["valid_to"] is None
            and state.get("end_kind") is None, repr(state))
    ready(contract, AFTER_END, True,
          "R4-09-03 qualification survives the rejected retroactive expiry")


def predetermined_natural_expiry():
    contract, party, ex_id = make_exemption(PAST_END)
    done = post(f"/exemptions/{ex_id}/end",
                dict(end_kind="EXPIRY_NATURAL", end_reason="term reached"),
                200)
    h.check("R4-09-04 predetermined natural expiry ends at the fixed instant",
            done["status"] == "ENDED" and done["end_kind"] == "EXPIRY_NATURAL"
            and done["valid_to"] is not None
            and done["valid_to"].startswith("2026-11-20"), repr(done))
    ready(contract, BEFORE, True, "R4-09-05 valid before the predetermined end")
    ready(contract, AFTER_END, False, "R4-09-06 not valid after the predetermined end")

    # Restating the same predetermined instant explicitly is also fine.
    contract, party, ex_id = make_exemption(PAST_END)
    done = post(f"/exemptions/{ex_id}/end",
                dict(end_kind="EXPIRY_NATURAL", valid_to=PAST_END,
                     end_reason="term reached"), 200)
    h.check("R4-09-07 explicit restatement of the predetermined end is accepted",
            done["status"] == "ENDED" and done["end_kind"] == "EXPIRY_NATURAL",
            repr(done))


def predetermined_guards():
    # A different instant than the predetermined one is not natural expiry.
    contract, party, ex_id = make_exemption(PAST_END)
    post(f"/exemptions/{ex_id}/end",
         dict(end_kind="EXPIRY_NATURAL", valid_to=OTHER_PAST,
              end_reason="term reached"), 422, "valid_to")
    state = exemption_state(party, ex_id)
    h.check("R4-09-08 mismatched end leaves the exemption CONFIRMED",
            state["status"] == "CONFIRMED", repr(state))

    # A predetermined end that has not yet been reached is not expired.
    contract, party, ex_id = make_exemption(NOT_YET)
    post(f"/exemptions/{ex_id}/end",
         dict(end_kind="EXPIRY_NATURAL", end_reason="term reached"),
         422, "valid_to")
    ready(contract, AFTER_END, True,
          "R4-09-09 unreached predetermined end still qualifies")


def other_end_kinds_unaffected():
    # FUTURE_REVOCATION on an open-ended exemption still works, and a
    # past revocation instant is still refused.
    contract, party, ex_id = make_exemption(None)
    path = f"/exemptions/{ex_id}/end"
    post(path, dict(end_kind="FUTURE_REVOCATION", valid_to=BEFORE,
                    end_reason="revoked"), 422, "valid_to")
    done = post(path, dict(end_kind="FUTURE_REVOCATION", valid_to=FUTURE,
                           end_reason="revoked"), 200)
    h.check("R4-09-10 future revocation of an open-ended exemption still works",
            done["status"] == "ENDED" and done["end_kind"] == "FUTURE_REVOCATION",
            repr(done))
    ready(contract, BEFORE, True, "R4-09-11 valid before the revocation instant")
    ready(contract, AFTER_FUTURE, False, "R4-09-12 not valid after revocation")

    # ORIGINAL_ERROR on an open-ended exemption still works and never
    # qualified; supplying valid_to there is still refused.
    contract, party, ex_id = make_exemption(None)
    path = f"/exemptions/{ex_id}/end"
    post(path, dict(end_kind="ORIGINAL_ERROR", valid_to=PAST_END,
                    end_reason="wrong determination"), 422, "valid_to")
    done = post(path, dict(end_kind="ORIGINAL_ERROR",
                           end_reason="wrong determination"), 200)
    h.check("R4-09-13 original-error ending of an open-ended exemption still works",
            done["status"] == "ENDED" and done["end_kind"] == "ORIGINAL_ERROR",
            repr(done))
    ready(contract, BEFORE, False, "R4-09-14 original error never qualified (before)")
    ready(contract, AFTER_END, False, "R4-09-15 original error never qualified (after)")


if __name__ == "__main__":
    h.guard_environment()
    fixtures.manager, fixtures.executive = h.demo(2), h.guest()
    for section in (retroactive_backfill_rejected, predetermined_natural_expiry,
                    predetermined_guards, other_end_kinds_unaffected):
        try:
            section()
        except (AssertionError, KeyError, RuntimeError, TypeError, ValueError, OSError) as error:
            h.check(section.__name__ + " fixture", False, repr(error))
    h.finish()
