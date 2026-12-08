"""G1-04 RW-6 Stage 3 sub-batch E (FIX-E actions): COV04-M01 (single
authoritative complaint-action fact source across old/new write paths),
COV04-M04 (status + resolved_at derived from the same valid action set),
COV04-M17 (consistent version increments), COV04-M15 merged item
(cross-role / old-path bypass), COV06-M02 merged item (old/new page
cross-operation), COV06-M06 merged item (operational vs statutory
derived status mapping).
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()     # executive
manager = h.demo(2)   # manager
finance = h.demo(3)   # hq_finance
G = h.G104
tag = uuid.uuid4().hex[:6]


def make_complaint(received_at, desc):
    s, b = manager.call("POST", "/api/rental/complaints", {
        "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
        "description": desc, "assigned_user_id": 2,
        "received_at": received_at,
    })
    assert s == 201, (s, b)
    return b


def detail(cid, client=manager):
    s, b = client.call("GET", f"/api/rental/complaints/{cid}")
    assert s == 200, (s, b)
    return b


def actions_of(cid):
    s, b = manager.call("GET", f"{G}/complaints/{cid}/actions")
    assert s == 200, (s, b)
    return b


def append_action(cid, payload, client=manager):
    return client.call("POST", f"{G}/complaints/{cid}/actions", payload)


def old_transition(cid, action, client=manager, extra=None):
    row = detail(cid, client)
    payload = {"version": row["version"]}
    if extra:
        payload.update(extra)
    return client.call("POST", f"/api/rental/complaints/{cid}/{action}", payload)


# ---------------------------------------------------------------------------
# COV04-M01 + COV06-M02: old-path creation must write the authoritative
# RECEIVED action fact; old-path resolution must be visible through the
# new action timeline with the same derived status.
# ---------------------------------------------------------------------------
c1 = make_complaint("2026-11-25T01:00:00Z", f"S3E-M01-{tag}")
a1 = actions_of(c1["id"])
recv = [a for a in a1["actions"] if a["action_type"] == "RECEIVED"]
h.check("S3E-M01 old-path create writes authoritative RECEIVED action",
        len(recv) == 1 and str(recv[0]["occurred_at"]).startswith("2026-11-25"),
        f"{a1}")

s_start, b_start = old_transition(c1["id"], "start")
h.check("S3E-M01 setup old start succeeds", s_start == 200, f"{s_start} {b_start}")
s_res, b_res = old_transition(c1["id"], "resolve",
                               extra={"resolution_summary": "対応完了"})
h.check("S3E-M01 setup old resolve succeeds", s_res == 200, f"{s_res} {b_res}")
a1b = actions_of(c1["id"])
h.check("S3E-M02x old-path resolve is one fact in the new timeline "
        "(derived RESOLVED, RESOLVED action present)",
        a1b["derived_status"] == "RESOLVED"
        and any(a["action_type"] == "RESOLVED" for a in a1b["actions"]),
        f"{a1b}")

# ---------------------------------------------------------------------------
# COV04-M15 (merged, independent): a role that cannot use the new write
# path (hq_finance) must not effect the same statutory status change
# through the old path.
# ---------------------------------------------------------------------------
c2 = make_complaint("2026-11-25T02:00:00Z", f"S3E-M15-{tag}")
s_fstart, b_fstart = old_transition(c2["id"], "start", client=finance)
s_fres, b_fres = old_transition(c2["id"], "resolve", client=finance,
                                extra={"resolution_summary": "財務側解決"})
h.check("S3E-M15 hq_finance cannot resolve a complaint via the old path "
        "(new path is manager-only)",
        s_fres == 403, f"start={s_fstart} resolve={s_fres} {b_fres}")
a2 = actions_of(c2["id"])
h.check("S3E-M15 rejected old-path resolve left no RESOLVED fact",
        a2["derived_status"] != "RESOLVED", f"{a2}")

# ---------------------------------------------------------------------------
# COV04-M04: resolved_at derives from the valid action set. A backdated
# second RESOLVED must not regress resolved_at; a CORRECTION of the
# latest RESOLVED re-derives resolved_at from the remaining valid set.
# ---------------------------------------------------------------------------
c3 = make_complaint("2026-04-01T01:00:00Z", f"S3E-M04a-{tag}")
s, b = append_action(c3["id"], {"action_type": "RESOLVED",
                                "occurred_at": "2026-06-01T00:00:00Z",
                                "summary": "解決"})
assert s == 201, (s, b)
s, b = append_action(c3["id"], {"action_type": "RESOLVED",
                                "occurred_at": "2026-05-01T00:00:00Z",
                                "summary": "遡及補録の解決事実"})
assert s == 201, (s, b)
d3 = detail(c3["id"])
h.check("S3E-M04 backdated RESOLVED does not regress resolved_at",
        str(d3["resolved_at"]).startswith("2026-06-01"), f"{d3['resolved_at']}")

c4 = make_complaint("2026-04-01T01:00:00Z", f"S3E-M04b-{tag}")
s, first = append_action(c4["id"], {"action_type": "RESOLVED",
                                    "occurred_at": "2026-06-01T00:00:00Z",
                                    "summary": "一次解決"})
assert s == 201, (s, first)
s, second = append_action(c4["id"], {"action_type": "RESOLVED",
                                     "occurred_at": "2026-07-01T00:00:00Z",
                                     "summary": "二次解決"})
assert s == 201, (s, second)
s, b = append_action(c4["id"], {
    "action_type": "CORRECTION",
    "occurred_at": "2026-07-02T00:00:00Z",
    "summary": "二次解決は誤記",
    "corrects_action_id": second["action"]["id"],
})
assert s == 201, (s, b)
d4 = detail(c4["id"])
a4 = actions_of(c4["id"])
h.check("S3E-M04 after CORRECTION, resolved_at re-derives from the "
        "remaining valid RESOLVED action",
        a4["derived_status"] == "RESOLVED"
        and str(d4["resolved_at"]).startswith("2026-06-01"),
        f"derived={a4['derived_status']} resolved_at={d4['resolved_at']}")

# ---------------------------------------------------------------------------
# COV04-M17: an action append that changes the derived status must bump
# the complaint version (visible to old clients' optimistic lock).
# ---------------------------------------------------------------------------
c5 = make_complaint("2026-11-25T03:00:00Z", f"S3E-M17-{tag}")
v_before = detail(c5["id"])["version"]
s, b = append_action(c5["id"], {"action_type": "RESOLVED",
                                "occurred_at": "2026-11-26T00:00:00Z",
                                "summary": "解決"})
assert s == 201, (s, b)
v_after = detail(c5["id"])["version"]
h.check("S3E-M17 status-changing action append increments complaint version",
        v_after > v_before, f"before={v_before} after={v_after}")

# ---------------------------------------------------------------------------
# COV06-M06 (merged, independent): operational status and statutory
# derived status are distinct projections with an explicit mapping.
# A handling action must not clobber the operational IN_PROGRESS state,
# while the derived statutory status stays OPEN until RESOLVED.
# ---------------------------------------------------------------------------
c6 = make_complaint("2026-11-25T04:00:00Z", f"S3E-M06x-{tag}")
s_start, _ = old_transition(c6["id"], "start")
assert s_start == 200, s_start
s, b = append_action(c6["id"], {"action_type": "CONTACT",
                                "occurred_at": "2026-11-26T00:00:00Z",
                                "summary": "入居者へ連絡"})
assert s == 201, (s, b)
d6 = detail(c6["id"])
a6 = actions_of(c6["id"])
h.check("S3E-M06x operational IN_PROGRESS survives a new-path action; "
        "derived statutory status reported separately as OPEN",
        d6["status"] == "IN_PROGRESS" and a6["derived_status"] == "OPEN",
        f"status={d6['status']} derived={a6['derived_status']}")
s, b = append_action(c6["id"], {"action_type": "RESOLVED",
                                "occurred_at": "2026-11-30T13:00:00Z",
                                "summary": "解決"})
assert s == 201, (s, b)
d6b = detail(c6["id"])
a6b = actions_of(c6["id"])
h.check("S3E-M06x RESOLVED action maps operational status to RESOLVED",
        d6b["status"] == "RESOLVED" and a6b["derived_status"] == "RESOLVED",
        f"status={d6b['status']} derived={a6b['derived_status']}")

h.finish()
