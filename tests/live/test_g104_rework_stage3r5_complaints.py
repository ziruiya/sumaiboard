"""G1-04 RW-6 Stage 3 R5 B-cluster: S3-R4-04 / R4-06-A -- classify
request identity must bind the fields the request ACTUALLY provided
(and their provided status), never values re-derived from the
complaint's current mutable state at retry time.

Counterexample R5-N11 (R4 signoff reply, Sec. IV S3-R3-06 / Sec. VI
disclosure 4):
- first classify omits the contract field and follows the then-current
  attribution (contract A);
- the attribution later legally moves to contract B;
- re-sending the SAME request_id with the ORIGINAL payload must be
  recognised as the original request's legitimate retry (consistent
  with A's historical segment), not misjudged as a conflict because
  the current derivation now yields B;
- the same request_id with DIFFERENT business content (including an
  attribution_reason change, or a change in which fields were
  provided) must be judged a conflict;
- request_id=None keeps its accepted compatibility behaviour: each
  call is a new fact, never deduplicated.
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()     # executive
manager = h.demo(2)   # manager (user id 2)
G = h.G104
tag = uuid.uuid4().hex[:6]

pA = h.clone_party("R5BA")
cA = h.clone_contract("R5BA", owner_party_id=pA)
pB = h.clone_party("R5BB")
cB = h.clone_contract("R5BB", owner_party_id=pB)


def make_complaint(received_at, desc):
    s, b = manager.call("POST", "/api/rental/complaints", {
        "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
        "description": desc, "assigned_user_id": 2,
        "received_at": received_at,
    })
    assert s == 201, (s, b)
    return b["id"]


def detail(cid):
    s, b = manager.call("GET", f"/api/rental/complaints/{cid}")
    assert s == 200, (s, b)
    return b


def classify_raw(cid, payload):
    return manager.call("POST", f"{G}/complaints/{cid}/classify", payload)


def get_impacts(cid):
    s, b = manager.call("GET", f"{G}/complaints/{cid}/report-impacts")
    assert s == 200, (s, b)
    return b["impacts"]


def hist_raw(cid):
    return h.sql(f"SELECT classification_history FROM complaints "
                 f"WHERE id={cid}")


def hist_segments(cid):
    raw = hist_raw(cid)
    segs = json.loads(raw) if raw and raw != "NULL" else []
    return segs if isinstance(segs, list) else []


# ===========================================================================
# R5-N11 main scenario: omitted contract field, attribution moves
# A -> B afterwards, original payload retry must stay legitimate.
# ===========================================================================
c = make_complaint("2026-04-10T01:00:00Z", f"R5B-N11-{tag}")
s, b = classify_raw(c, {"statutory_class": "STATUTORY_TENANT",
                        "classification_note": "契約Aへ分類",
                        "management_contract_id": cA,
                        "occurred_at": "2026-04-10T00:00:00Z"})
assert s == 200, (s, b)
h.check("R5-N11-01 precondition: complaint attribution is contract A "
        "before the identity request",
        detail(c)["management_contract_id"] == cA,
        f"cur={detail(c)['management_contract_id']} cA={cA}")

RID = f"RQ-{tag}-N11"
P1 = {"statutory_class": "STATUTORY_TENANT",
      "classification_note": "初回判定（契約未指定）",
      "reporter_attribute": "TENANT",
      "occurred_at": "2026-04-10T00:00:00Z",
      "attribution_reason": "初期帰属理由",
      "request_id": RID}
# NOTE: P1 deliberately OMITS management_contract_id and change_kind.
s, b = classify_raw(c, P1)
assert s == 200, (s, b)

seg = next((e for e in hist_segments(c)
            if isinstance(e, dict) and e.get("request_id") == RID), None)
h.check("R5-N11-02 identity segment records the PROVIDED status and "
        "the provided values: contract field marked NOT provided "
        "(recorded value null) while the business effect followed A, "
        "and attribution_reason is part of the recorded identity",
        seg is not None
        and (seg.get("request_provided") or {}).get(
            "management_contract_id") is False
        and seg.get("request_contract_id") is None
        and seg.get("attribution_reason") == "初期帰属理由"
        and seg.get("to_contract_id") == cA,
        f"seg={seg}")

s, b = classify_raw(c, dict(P1, attribution_reason="変更された理由"))
h.check("R5-N11-03 same request_id + different attribution_reason "
        "is a conflict (attribution_reason is an identity field)",
        s == 409, f"s={s} body={b}")

s, b = classify_raw(c, dict(P1, management_contract_id=cA))
h.check("R5-N11-04 same request_id + contract field now EXPLICITLY "
        "provided (same effective value A) is a conflict: provided "
        "status itself is bound to the identity",
        s == 409, f"s={s} body={b}")

p_no_rep = {k: v for k, v in P1.items() if k != "reporter_attribute"}
s, b = classify_raw(c, p_no_rep)
h.check("R5-N11-05 same request_id + reporter_attribute no longer "
        "provided is a conflict (provided status of every mutable "
        "field is compared)", s == 409, f"s={s} body={b}")

# Legal subsequent change of attribution: A -> B (a different request).
s, b = classify_raw(c, {"statutory_class": "STATUTORY_TENANT",
                        "classification_note": "契約Bへ変更",
                        "management_contract_id": cB,
                        "request_id": f"RQ-{tag}-MOVE"})
assert s == 200, (s, b)
assert detail(c)["management_contract_id"] == cB

hist_before = hist_raw(c)
n_imp_before = len(get_impacts(c))
s, b = classify_raw(c, P1)
h.check("R5-N11-06 after the attribution moved to B, re-sending the "
        "ORIGINAL payload with the same request_id is recognised as "
        "the original request's legitimate retry: no conflict, no "
        "new segment, no new impact, current attribution stays B",
        s == 200 and b.get("idempotent_retry") is True
        and hist_raw(c) == hist_before
        and len(get_impacts(c)) == n_imp_before
        and detail(c)["management_contract_id"] == cB,
        f"s={s} body={b}")

s, b = classify_raw(c, dict(P1, classification_note="別の判定"))
h.check("R5-N11-07 after the move to B, same request_id + different "
        "classification_note is still a conflict (content comparison "
        "is not weakened by the provided-status binding)",
        s == 409, f"s={s} body={b}")

s, b = classify_raw(c, dict(P1, attribution_reason="事後の理由"))
h.check("R5-N11-08 after the move to B, same request_id + different "
        "attribution_reason is still a conflict",
        s == 409, f"s={s} body={b}")

# ===========================================================================
# R5-N11 explicit-contract guard: the pre-existing N15 semantics for
# explicitly provided contracts must not regress under the new
# identity format.
# ===========================================================================
c2 = make_complaint("2026-04-10T01:00:00Z", f"R5B-N11X-{tag}")
cp1 = {"statutory_class": "STATUTORY_TENANT",
       "classification_note": "明示A判定", "management_contract_id": cA,
       "change_kind": "SUBSEQUENT_CHANGE",
       "request_id": f"RQ-{tag}-X1"}
cp2 = {"statutory_class": "STATUTORY_TENANT",
       "classification_note": "明示B判定", "management_contract_id": cB,
       "change_kind": "SUBSEQUENT_CHANGE",
       "request_id": f"RQ-{tag}-X2"}
s1, b1 = classify_raw(c2, cp1)
s2, b2 = classify_raw(c2, cp2)
assert s1 == 200 and s2 == 200, (s1, b1, s2, b2)
h_before = hist_raw(c2)
s3, b3 = classify_raw(c2, cp1)
h.check("R5-N11-09 explicit-contract retry of the earlier request "
        "after a later change is still recognised by identity "
        "(no regression of the N15 semantics)",
        s3 == 200 and b3.get("idempotent_retry") is True
        and hist_raw(c2) == h_before
        and detail(c2)["management_contract_id"] == cB,
        f"s={s3} body={b3}")
s4, b4 = classify_raw(c2, dict(cp1, management_contract_id=cB))
h.check("R5-N11-10 explicit-contract request retried with a "
        "different provided contract value is a conflict",
        s4 == 409, f"s={s4} body={b4}")

# ===========================================================================
# request_id=None compatibility contract (accepted behaviour, kept):
# no identity means every call is a NEW fact; identical content is
# never deduplicated. Callers that need retry idempotence MUST
# supply a request_id.
# ===========================================================================
c3 = make_complaint("2026-04-10T01:00:00Z", f"R5B-N11N-{tag}")
s, b = classify_raw(c3, {"statutory_class": "STATUTORY_TENANT",
                         "classification_note": "契約Aへ分類",
                         "management_contract_id": cA,
                         "occurred_at": "2026-04-10T00:00:00Z"})
assert s == 200, (s, b)
n0 = len(hist_segments(c3))
pn = {"statutory_class": "STATUTORY_TENANT",
      "classification_note": "無ID判定"}
s1, b1 = classify_raw(c3, pn)
s2, b2 = classify_raw(c3, pn)
h.check("R5-N11-11 request_id=None: two identical classify calls "
        "are two new facts (no deduplication, no idempotent_retry "
        "flag) -- idempotence requires the caller to supply "
        "request_id",
        s1 == 200 and s2 == 200
        and b1.get("idempotent_retry") is not True
        and b2.get("idempotent_retry") is not True
        and len(hist_segments(c3)) == n0 + 2,
        f"s={s1}/{s2} segs {n0}->{len(hist_segments(c3))}")

pa = {"action_type": "CONTACT", "occurred_at": "2026-05-15T00:00:00Z",
      "summary": "無ID連絡"}
s1, b1 = manager.call("POST", f"{G}/complaints/{c3}/actions", pa)
s2, b2 = manager.call("POST", f"{G}/complaints/{c3}/actions", pa)
n_rows = int(h.sql("SELECT COUNT(*) FROM complaint_actions "
                   f"WHERE complaint_id={c3} AND action_type='CONTACT'"))
h.check("R5-N11-12 request_id=None on actions: two identical "
        "appends are two new action rows (same compatibility "
        "contract as classify)",
        s1 == 201 and s2 == 201
        and b1["action"]["id"] != b2["action"]["id"] and n_rows == 2,
        f"s={s1}/{s2} rows={n_rows}")

print(f"FAILURES: {len(h.FAILURES)}")
if h.FAILURES:
    print("FAILED: " + ", ".join(h.FAILURES))
    sys.exit(1)
print("ALL PASS")
