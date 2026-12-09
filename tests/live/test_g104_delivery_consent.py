"""G1-04 live delivery & electronic consent tests (Batch E suite 3):
Consent lifecycle, DC-17, DC-06, DC-19, S2-13, S2-14, DC-18, DC-11, S2-17,
DC-22, DC-23, DC-20, DC-21, S2-12, S2-16.

S5-H3 (COV08-M14/M15/M16/M17/M19; M18 regression-kept in RW3 T08c):
DC-M14* discriminate consent-gate vs executor-missing refusals by reason;
DC-M15* grant set exact equality vs independently computed expectation;
DC-M16* withdrawal ends exactly that set + empty-grant counterexample;
DC-M17* DC-18 race per-attempt accounting + commit-instant ordering;
DC-M19* portal refusals carry the G1-06/spec-6.5 reason specifically.
"""
import os
import sys
import threading
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()   # user 4, executive
manager = h.demo(2) # user 2, manager (SM-03)

_, _, expl_ver_id = h.ensure_active_template(manager, exec1, "EXPLANATION_INITIAL")
_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")

ev_file_id, _ = h.make_stored_file("dc-consent-ev")

# ---------------------------------------------------------------------------
# 1. Consent lifecycle + DC-17 (MEDIA without consent) + DC-06 (withdraw)
# ---------------------------------------------------------------------------
p1 = h.clone_party("DC-CONS1")
c1 = h.clone_contract("DC-CONS1", owner_party_id=p1)
inst1 = h.create_and_issue_doc(
    manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c1, p1,
)

# 1a. Create consent without evidence -> PENDING_EVIDENCE
s, c_incomplete = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p1,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND", "MEDIA"],
    "record_format": "PDF",
    "presentation_snapshot": {
        "version": "v1",
        "presented_at": "2026-11-10T01:00:00Z",
        "channel": "WEB",
    },
    "acquisition_channel": "WEB",
})
h.check("CONS-01a create consent without evidence -> PENDING_EVIDENCE",
        s == 201 and c_incomplete["status"] == "PENDING_EVIDENCE",
        f"{s} {c_incomplete}")

# Gate denies electronic delivery while PENDING_EVIDENCE
s_gate, b_gate = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p1, "email": "p1@example.test"},
    "execution_idempotency_key": f"cons1-email-noauth-{uuid.uuid4().hex[:8]}",
})
h.check("CONS-01b EMAIL_SEND rejected while PENDING_EVIDENCE",
        s_gate == 422, f"{s_gate} {b_gate}")

# S5-H3 (COV08-M14): EMAIL_SEND has a registered (simulated) executor, so
# its refusal can only be the consent gate; assert the refusal REASON, not
# any 422. The executor-missing reason must be absent here.
_gate_blockers = " ".join(h.blockers_of(b_gate))
h.check("DC-M14a EMAIL_SEND refusal reason is the consent gate (consent_grant missing), not executor-missing",
        s_gate == 422 and "consent_grant" in _gate_blockers
        and "実行器が存在しない" not in _gate_blockers,
        f"{s_gate} {_gate_blockers}")

# DC-17: MEDIA delivery without consent -> rejected
s_media_no, b_media_no = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "MEDIA",
    "destination_snapshot": {"party_id": p1, "media": "CD-R"},
    "execution_idempotency_key": f"dc17-media-no-{uuid.uuid4().hex[:8]}",
})
h.check("DC-17 MEDIA delivery without consent rejected (422)",
        s_media_no == 422, f"{s_media_no} {b_media_no}")

# S5-H3 (COV08-M14): MEDIA has NO registered executor even in the test
# stack (RW3-M02 fail-closed fires before the consent gate), so DC-17's
# 422 proves the executor axis only. Pin that reason explicitly so the
# case can never be cited as consent-gate evidence.
_media_blockers = " ".join(h.blockers_of(b_media_no))
h.check("DC-M14b MEDIA refusal reason is executor-missing (RW3-M02), not the consent gate",
        s_media_no == 422 and "実行器が存在しない" in _media_blockers
        and "consent_grant" not in _media_blockers,
        f"{s_media_no} {_media_blockers}")

# Activate incomplete consent -> rejected
s_act_inc, b_act_inc = exec1.call("POST", f"{h.G104}/consents/{c_incomplete['id']}/activate", {})
h.check("CONS-01c activate incomplete consent rejected (422)",
        s_act_inc == 422, f"{s_act_inc} {b_act_inc}")

# Activate with bad timestamps (presented_at >= consent_obtained_at) -> rejected
s, c_bad_ts = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p1,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {
        "version": "v1",
        "presented_at": "2026-11-15T10:00:00Z",
        "channel": "WEB",
    },
    "acquisition_channel": "WEB",
    "confirmer_evidence": "本人確認済",
    "evidence_file_id": ev_file_id,
    "consent_obtained_at": "2026-11-15T09:00:00Z",
})
assert s == 201, (s, c_bad_ts)
s_bad_ts, b_bad_ts = exec1.call("POST", f"{h.G104}/consents/{c_bad_ts['id']}/activate", {})
h.check("CONS-01d activate with presented_at >= consent_obtained_at rejected (422)",
        s_bad_ts == 422, f"{s_bad_ts} {b_bad_ts}")

# Activate with consent_obtained_at in future (> faketime now) -> rejected
s, c_fut = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p1,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {
        "version": "v1",
        "presented_at": "2026-11-15T01:00:00Z",
        "channel": "WEB",
    },
    "acquisition_channel": "WEB",
    "confirmer_evidence": "本人確認済",
    "evidence_file_id": ev_file_id,
    "consent_obtained_at": "2026-12-10T01:00:00Z",
})
assert s == 201, (s, c_fut)
s_fut, b_fut = exec1.call("POST", f"{h.G104}/consents/{c_fut['id']}/activate", {})
h.check("CONS-01e activate with future consent_obtained_at rejected (422)",
        s_fut == 422, f"{s_fut} {b_fut}")

# Create full consent (presented_at < consent_obtained_at <= now) -> executive activates
s, c_full = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p1,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND", "MEDIA"],
    "record_format": "PDF",
    "presentation_snapshot": {
        "version": "v1",
        "presented_at": "2026-11-10T01:00:00Z",
        "channel": "WEB",
    },
    "acquisition_channel": "WEB",
    "confirmer_evidence": "署名・本人確認証跡あり",
    "evidence_file_id": ev_file_id,
    "consent_obtained_at": "2026-11-10T02:00:00Z",
})
assert s == 201, (s, c_full)

# Non-executive cannot activate
s_mgr_act, _ = manager.call("POST", f"{h.G104}/consents/{c_full['id']}/activate", {})
h.check("CONS-01f manager cannot activate consent (403)", s_mgr_act == 403, str(s_mgr_act))

s_act, c_active = exec1.call("POST", f"{h.G104}/consents/{c_full['id']}/activate", {})
h.check("CONS-01g executive activates full consent and creates grants",
        s_act == 200 and c_active["status"] == "ACTIVE" and len(c_active.get("grants", [])) >= 12,
        f"{s_act} {c_active}")

# S5-H3 (COV08-M15): the grant set must EQUAL an independently computed
# expectation -- ALL_STATUTORY expands to the six statutory document
# types (frozen spec legal classes STATUTORY_*) crossed with the
# consent's declared method_types -- with the exact validity start.
# No missing items, no extra items, no approximate count.
STATUTORY_TYPES_H3 = ["EXPLANATION_INITIAL", "EXPLANATION_CHANGE",
                      "CONCLUSION_INITIAL", "CONCLUSION_CHANGE",
                      "PERIODIC_REPORT", "FINAL_REPORT"]
EXPECTED_GRANTS_H3 = {(dt, mt) for dt in STATUTORY_TYPES_H3
                      for mt in ("EMAIL_SEND", "MEDIA")}


def _grant_key(g):
    return (g["document_type"], g["method_type"])


def _norm_ts(v):
    return str(v).replace("T", " ").replace("Z", "")[:19] if v else None


_actual_grants = c_active.get("grants", [])
h.check("DC-M15a grant identity set equals expected set exactly (no missing, no extras)",
        {_grant_key(g) for g in _actual_grants} == EXPECTED_GRANTS_H3
        and len(_actual_grants) == len(EXPECTED_GRANTS_H3),
        f"actual={sorted(_grant_key(g) for g in _actual_grants)}")
h.check("DC-M15b every grant ACTIVE, valid_from == consent_obtained_at, valid_to empty; consent valid_from matches",
        all(g["grant_status"] == "ACTIVE"
            and _norm_ts(g["grant_valid_from"]) == "2026-11-10 02:00:00"
            and not g.get("grant_valid_to") for g in _actual_grants)
        and _norm_ts(c_active.get("valid_from")) == "2026-11-10 02:00:00",
        f"valid_from={c_active.get('valid_from')} grants={_actual_grants}")
_db_pairs = h.sql(
    "SELECT GROUP_CONCAT(CONCAT(document_type,'|',method_type)"
    " ORDER BY document_type, method_type SEPARATOR ',')"
    f" FROM consent_grants WHERE tenant_id=1 AND consent_id={c_full['id']}")
_expected_pairs = ",".join(sorted(f"{dt}|{mt}" for dt, mt in EXPECTED_GRANTS_H3))
h.check("DC-M15c DB readback grant set equals expected set exactly",
        _db_pairs == _expected_pairs, f"db={_db_pairs} expected={_expected_pairs}")

# S5-H3 (COV08-M14, independence of the two refusal axes): with the
# consent ACTIVE and a MEDIA grant present, MEDIA execute is STILL
# refused -- by the executor-missing reason. Consent presence does not
# cure executor absence, and executor absence is not consent rejection.
s_m14c, b_m14c = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "MEDIA",
    "destination_snapshot": {"party_id": p1, "media": "CD-R"},
    "execution_idempotency_key": f"dc-m14c-{uuid.uuid4().hex[:8]}",
})
h.check("DC-M14c MEDIA with ACTIVE consent+grant still refused, by executor-missing reason only",
        s_m14c == 422 and "実行器が存在しない" in " ".join(h.blockers_of(b_m14c))
        and "consent_grant" not in " ".join(h.blockers_of(b_m14c)),
        f"{s_m14c} {b_m14c}")

# S2-12: executed electronic delivery row carries consent_id + authorized_at
s_em, d_em = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "EMAIL_SEND",
    "record_format": "PDF",
    "destination_snapshot": {"party_id": p1, "email": "p1@example.test"},
    "execution_idempotency_key": f"s212-em-{uuid.uuid4().hex[:8]}",
})
row_em_cid = h.sql(f"SELECT consent_id FROM document_deliveries WHERE id={d_em['id']}")
row_em_auth = h.sql(f"SELECT authorized_at FROM document_deliveries WHERE id={d_em['id']}")
h.check("S2-12 executed electronic delivery carries consent_id & authorized_at",
        s_em == 201
        and d_em.get("consent_id") == c_full["id"]
        and bool(d_em.get("authorized_at"))
        and row_em_cid == str(c_full["id"])
        and row_em_auth not in ("", "NULL"),
        f"{s_em} {d_em} sql=({row_em_cid},{row_em_auth})")

# DC-11 (RW-3 fixture alignment): completion is a receipt-bound executor
# fact. A FAILED execution leaves the instance undelivered; a SUCCESS
# execution's receipt-bound RECORD_COMPLETED delivers it. (Pre-RW-3 this
# appended a caller event; the public API can no longer create system
# completion events.)
inst_dc11 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c1, p1)
s_fail11, d_fail11 = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst_dc11["id"],
    "method": "EMAIL_SEND",
    "record_format": "PDF",
    "destination_snapshot": {"party_id": p1, "email": "p1@example.test",
                             "simulated_result": "FAILED"},
    "execution_idempotency_key": f"dc11-fail-{uuid.uuid4().hex[:8]}",
})
s, ds_before = manager.call("GET", f"{h.G104}/instances/{inst_dc11['id']}/delivery-status")
h.check("DC-11a EMAIL_SEND without completion event -> delivered=false",
        s_fail11 == 201 and s == 200 and ds_before["delivered"] is False,
        f"fail={s_fail11} {d_fail11} ds={ds_before}")

s_ev, b_ev = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst_dc11["id"],
    "method": "EMAIL_SEND",
    "record_format": "PDF",
    "destination_snapshot": {"party_id": p1, "email": "p1@example.test"},
    "execution_idempotency_key": f"dc11-ok-{uuid.uuid4().hex[:8]}",
})
s, ds_after = manager.call("GET", f"{h.G104}/instances/{inst_dc11['id']}/delivery-status")
h.check("DC-11b adding RECORD_COMPLETED event -> delivered=true",
        s_ev == 201 and s == 200 and ds_after["delivered"] is True,
        f"{s_ev} {b_ev} ds={ds_after}")

# DC-06: withdraw consent -> EMAIL_SEND & MEDIA rejected; paper HAND still works
s_wd, c_wd = manager.call("POST", f"{h.G104}/consents/{c_full['id']}/withdraw", {
    "withdrawal_channel": "EMAIL",
})
h.check("DC-06a withdraw consent -> WITHDRAWN",
        s_wd == 200 and c_wd["status"] == "WITHDRAWN", f"{s_wd} {c_wd}")

# S5-H3 (COV08-M16): DC-M15 proved this consent held exactly
# EXPECTED_GRANTS_H3 ACTIVE grants before withdrawal; withdrawal must
# end exactly that set -- every grant ENDED with end_reason WITHDRAWN,
# the affected-id set identical to the grant-id set, one commit instant.
_wd_grants = c_wd.get("grants", [])
h.check("DC-M16a withdrawal ends exactly the pre-proven grant set (all ENDED/WITHDRAWN, affected ids == grant ids)",
        {_grant_key(g) for g in _wd_grants} == EXPECTED_GRANTS_H3
        and all(g["grant_status"] == "ENDED" and g.get("end_reason") == "WITHDRAWN"
                and g.get("grant_valid_to") for g in _wd_grants)
        and set(c_wd.get("affected_grant_ids", [])) == {g["id"] for g in _wd_grants},
        f"{c_wd}")
h.check("DC-M16b every grant_valid_to equals the consent valid_to (single withdrawal commit instant)",
        bool(c_wd.get("valid_to"))
        and all(_norm_ts(g["grant_valid_to"]) == _norm_ts(c_wd["valid_to"])
                for g in _wd_grants),
        f"valid_to={c_wd.get('valid_to')}")
_n_active_left = int(h.sql(
    "SELECT COUNT(*) FROM consent_grants WHERE tenant_id=1"
    f" AND consent_id={c_full['id']} AND grant_status='ACTIVE'"))
_n_ended = int(h.sql(
    "SELECT COUNT(*) FROM consent_grants WHERE tenant_id=1"
    f" AND consent_id={c_full['id']} AND grant_status='ENDED'"))
h.check("DC-M16c DB readback: 0 ACTIVE grants remain and exactly the expected count is ENDED",
        _n_active_left == 0 and _n_ended == len(EXPECTED_GRANTS_H3),
        f"active={_n_active_left} ended={_n_ended}")

s_em_post, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p1, "email": "p1@example.test"},
    "execution_idempotency_key": f"dc06-em-{uuid.uuid4().hex[:8]}",
})
s_med_post, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "MEDIA",
    "destination_snapshot": {"party_id": p1, "media": "USB"},
    "execution_idempotency_key": f"dc06-med-{uuid.uuid4().hex[:8]}",
})
s_hand_post, d_hand_post = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst1["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": p1, "address": "手交"},
    "execution_idempotency_key": f"dc06-hand-{uuid.uuid4().hex[:8]}",
})
# RW-3 fixture alignment: HAND completion is the executor's
# receipt-bound event at execute time; nothing is appended.
h.check("DC-06b after withdraw EMAIL_SEND & MEDIA rejected (422), paper HAND succeeds",
        s_em_post == 422 and s_med_post == 422 and s_hand_post == 201 and d_hand_post["completed"] is True,
        f"em={s_em_post} med={s_med_post} hand={s_hand_post}")

# S5-H3 (COV08-M16, empty-set false-green guard): the never-activated
# consent c_incomplete has an EMPTY grant set. Its withdrawal must be
# refused (409: no active consent), so an empty set can never be
# miscounted as a successful grant termination.
_, g_inc = manager.call("GET", f"{h.G104}/consents/{c_incomplete['id']}")
s_wd_empty, b_wd_empty = manager.call(
    "POST", f"{h.G104}/consents/{c_incomplete['id']}/withdraw",
    {"withdrawal_channel": "EMAIL"})
h.check("DC-M16d empty-grant consent: grants==[] and withdrawal refused (409), status unchanged",
        g_inc.get("grants", []) == [] and s_wd_empty == 409
        and g_inc["status"] == "PENDING_EVIDENCE",
        f"grants={g_inc.get('grants')} wd={s_wd_empty} {b_wd_empty} st={g_inc['status']}")

# ---------------------------------------------------------------------------
# DC-19: two overlapping consents (ALL + SPECIFIC), withdraw scope covering both
# ---------------------------------------------------------------------------
p19 = h.clone_party("DC19")
c19 = h.clone_contract("DC19", owner_party_id=p19)
inst19 = h.create_and_issue_doc(
    manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c19, p19,
)

_, c19_all = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p19,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {"version": "v1", "presented_at": "2026-11-10T01:00:00Z", "channel": "WEB"},
    "acquisition_channel": "WEB",
    "confirmer_evidence": "確認1",
    "consent_obtained_at": "2026-11-10T02:00:00Z",
})
exec1.call("POST", f"{h.G104}/consents/{c19_all['id']}/activate", {})

_, c19_spec = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p19,
    "scope_type": "SPECIFIC",
    "scope_types": ["EXPLANATION_INITIAL"],
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {"version": "v2", "presented_at": "2026-11-11T01:00:00Z", "channel": "WEB"},
    "acquisition_channel": "WEB",
    "confirmer_evidence": "確認2",
    "consent_obtained_at": "2026-11-11T02:00:00Z",
})
exec1.call("POST", f"{h.G104}/consents/{c19_spec['id']}/activate", {})

# SPEC-GAP: POST /consents/{id}/withdraw ends grants on a single consent_id;
# party-wide withdrawal across overlapping consents is executed via provision_block + formalize.
s_blk19, blk19 = manager.call("POST", f"{h.G104}/provision-blocks", {
    "party_id": p19,
    "scope": {"document_types": ["EXPLANATION_INITIAL"], "method_types": ["EMAIL_SEND"]},
    "received_at": "2026-11-22T01:00:00Z",
    "source_note": "DC-19 重複承諾一括撤回",
})
assert s_blk19 == 201, (s_blk19, blk19)
s_f19, b_f19 = manager.call("POST", f"{h.G104}/provision-blocks/{blk19['id']}/formalize", {
    "withdrawal_channel": "WEB",
})
assert s_f19 == 200, (s_f19, b_f19)

_, g19_all = manager.call("GET", f"{h.G104}/consents/{c19_all['id']}")
_, g19_spec = manager.call("GET", f"{h.G104}/consents/{c19_spec['id']}")
all_expl_ended = all(
    g["grant_status"] == "ENDED"
    for g in g19_all["grants"] if g["document_type"] == "EXPLANATION_INITIAL"
)
spec_ended = all(g["grant_status"] == "ENDED" for g in g19_spec["grants"])
s_19_em, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst19["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p19, "email": "p19@example.test"},
    "execution_idempotency_key": f"dc19-em-{uuid.uuid4().hex[:8]}",
})
h.check("DC-19 overlapping consents (ALL + SPECIFIC) scope withdrawal ends grants on both",
        all_expl_ended and spec_ended and g19_spec["status"] == "WITHDRAWN" and s_19_em == 422,
        f"all_ended={all_expl_ended} spec_ended={spec_ended} spec_st={g19_spec['status']} em={s_19_em}")

# ---------------------------------------------------------------------------
# S2-13: partial withdrawal -> one document_type blocked, other allowed
# ---------------------------------------------------------------------------
p13 = h.clone_party("S213")
c13 = h.clone_contract("S213", owner_party_id=p13)
inst13_expl = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c13, p13)
inst13_rep = h.create_and_issue_doc(manager, exec1, "PERIODIC_REPORT", rep_ver_id, c13, p13)

_, c13_cons = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p13,
    "scope_type": "SPECIFIC",
    "scope_types": ["EXPLANATION_INITIAL", "PERIODIC_REPORT"],
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {"version": "v1", "presented_at": "2026-11-10T01:00:00Z", "channel": "WEB"},
    "acquisition_channel": "WEB",
    "confirmer_evidence": "一部撤回テスト",
    "consent_obtained_at": "2026-11-10T02:00:00Z",
})
exec1.call("POST", f"{h.G104}/consents/{c13_cons['id']}/activate", {})
s_pw, c13_pw = manager.call("POST", f"{h.G104}/consents/{c13_cons['id']}/withdraw", {
    "scope_document_types": ["EXPLANATION_INITIAL"],
    "withdrawal_channel": "WEB",
})
s_13_blk, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst13_expl["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p13, "email": "p13@example.test"},
    "execution_idempotency_key": f"s213-blk-{uuid.uuid4().hex[:8]}",
})
s_13_ok, d_13_ok = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst13_rep["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p13, "email": "p13@example.test"},
    "execution_idempotency_key": f"s213-ok-{uuid.uuid4().hex[:8]}",
})
h.check("S2-13 partial withdrawal blocks EXPLANATION_INITIAL, keeps PERIODIC_REPORT allowed",
        s_pw == 200 and c13_pw["status"] == "ACTIVE" and s_13_blk == 422 and s_13_ok == 201,
        f"pw={s_pw} st={c13_pw.get('status')} blk={s_13_blk} ok={s_13_ok}")

# ---------------------------------------------------------------------------
# S2-14 / DC-06 oral block: provision_block + release + formalize
# ---------------------------------------------------------------------------
p14 = h.clone_party("S214")
c14 = h.clone_contract("S214", owner_party_id=p14)
inst14 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c14, p14)
_, c14_cons = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p14,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {"version": "v1", "presented_at": "2026-11-10T01:00:00Z", "channel": "WEB"},
    "acquisition_channel": "WEB",
    "confirmer_evidence": "口頭ブロックテスト",
    "consent_obtained_at": "2026-11-10T02:00:00Z",
})
exec1.call("POST", f"{h.G104}/consents/{c14_cons['id']}/activate", {})

s_pb, pb1 = manager.call("POST", f"{h.G104}/provision-blocks", {
    "party_id": p14,
    "scope": {"document_types": [], "method_types": ["EMAIL_SEND"]},
    "received_at": "2026-11-22T02:00:00Z",
    "source_note": "電話で電子交付停止の申し出",
})
s_pb_em, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst14["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p14, "email": "p14@example.test"},
    "execution_idempotency_key": f"s214-blk-{uuid.uuid4().hex[:8]}",
})
h.check("S2-14a oral provision_block blocks EMAIL_SEND even with ACTIVE consent",
        s_pb == 201 and pb1["status"] == "ACTIVE_BLOCK" and s_pb_em == 422,
        f"pb={s_pb} em={s_pb_em}")

# Release block (must require confirmed=true)
s_rel_no, _ = manager.call("POST", f"{h.G104}/provision-blocks/{pb1['id']}/release", {"confirmed": False})
s_rel_ok, pb1_rel = manager.call("POST", f"{h.G104}/provision-blocks/{pb1['id']}/release", {"confirmed": True})
s_rel_em, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst14["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p14, "email": "p14@example.test"},
    "execution_idempotency_key": f"s214-rel-{uuid.uuid4().hex[:8]}",
})
h.check("S2-14b release provision_block requires confirmed=true and restores EMAIL_SEND",
        s_rel_no == 422 and s_rel_ok == 200 and pb1_rel["status"] == "RELEASED" and s_rel_em == 201,
        f"rel_no={s_rel_no} rel_ok={s_rel_ok} em={s_rel_em}")

# Formalize second block -> consent becomes WITHDRAWN
_, pb2 = manager.call("POST", f"{h.G104}/provision-blocks", {
    "party_id": p14,
    "scope": {"document_types": [], "method_types": ["EMAIL_SEND"]},
    "received_at": "2026-11-23T02:00:00Z",
    "source_note": "正式撤回へ移行",
})
s_f2, pb2_f = manager.call("POST", f"{h.G104}/provision-blocks/{pb2['id']}/formalize", {
    "withdrawal_channel": "PHONE_FORMALIZED",
})
_, c14_after = manager.call("GET", f"{h.G104}/consents/{c14_cons['id']}")
s_f2_em, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst14["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p14, "email": "p14@example.test"},
    "execution_idempotency_key": f"s214-form-{uuid.uuid4().hex[:8]}",
})
h.check("S2-14c formalize provision_block withdraws consent and blocks EMAIL_SEND",
        s_f2 == 200 and pb2_f["status"] == "FORMALIZED" and c14_after["status"] == "WITHDRAWN" and s_f2_em == 422,
        f"f2={s_f2} cons={c14_after['status']} em={s_f2_em}")

# ---------------------------------------------------------------------------
# DC-18 concurrency: withdraw vs repeated EMAIL_SEND execute
# ---------------------------------------------------------------------------
p18 = h.clone_party("DC18")
c18 = h.clone_contract("DC18", owner_party_id=p18)
inst18 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c18, p18)
_, c18_cons = manager.call("POST", f"{h.G104}/consents", {
    "party_id": p18,
    "scope_type": "ALL_STATUTORY",
    "method_types": ["EMAIL_SEND"],
    "record_format": "PDF",
    "presentation_snapshot": {"version": "v1", "presented_at": "2026-11-10T01:00:00Z", "channel": "WEB"},
    "acquisition_channel": "WEB",
    "confirmer_evidence": "DC-18並行テスト",
    "consent_obtained_at": "2026-11-10T02:00:00Z",
})
exec1.call("POST", f"{h.G104}/consents/{c18_cons['id']}/activate", {})

barrier18 = threading.Barrier(2)
wd_res = []
exec_res = []

def _withdraw_18():
    m = h.demo(2)
    barrier18.wait()
    wd_res.append(m.call("POST", f"{h.G104}/consents/{c18_cons['id']}/withdraw", {
        "withdrawal_channel": "WEB",
    }))

def _deliver_18():
    m = h.demo(2)
    barrier18.wait()
    for i in range(12):
        st, body = m.call("POST", f"{h.G104}/deliveries/execute", {
            "instance_id": inst18["id"],
            "method": "EMAIL_SEND",
            "destination_snapshot": {"party_id": p18, "email": "p18@example.test"},
            "execution_idempotency_key": f"dc18-{i}-{uuid.uuid4().hex[:8]}",
        })
        exec_res.append((st, body))

ta = threading.Thread(target=_withdraw_18)
tb = threading.Thread(target=_deliver_18)
ta.start()
tb.start()
ta.join(timeout=h.THREAD_JOIN_TIMEOUT)
tb.join(timeout=h.THREAD_JOIN_TIMEOUT)
h.check("DC-18 threads finished within timeout (COV08-M04)",
        not ta.is_alive() and not tb.is_alive())

# Any attempt strictly after withdraw completes must fail
s_post18, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst18["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p18, "email": "p18@example.test"},
    "execution_idempotency_key": f"dc18-post-{uuid.uuid4().hex[:8]}",
})
# Check DB: no delivery created after consent_grants.updated_at (withdrawal commit wall-clock)
late_deliveries = int(h.sql(f"""
    SELECT COUNT(*) FROM document_deliveries d
    JOIN consent_grants g ON g.tenant_id=d.tenant_id AND g.consent_id=d.consent_id
    WHERE d.tenant_id=1 AND d.instance_id={inst18['id']}
      AND g.document_type='EXPLANATION_INITIAL' AND g.method_type='EMAIL_SEND'
      AND d.created_at > g.updated_at
"""))
h.check("DC-18 concurrent withdraw vs EMAIL_SEND: no delivery created after withdrawal",
        wd_res[0][0] == 200 and s_post18 == 422 and late_deliveries == 0,
        f"wd={wd_res[0][0]} post={s_post18} late={late_deliveries} statuses={[r[0] for r in exec_res]}")

# S5-H3 (COV08-M17): per-attempt accounting for the race. Every one of
# the 12 attempts is individually classified: 201 only before the
# withdrawal committed, otherwise 422 carrying the consent-gate reason;
# once refused, no later attempt may succeed (monotonic closure).
_statuses18 = [st for st, _ in exec_res]
_reasons18 = [" ".join(h.blockers_of(b)) for _, b in exec_res]
_first_refusal = next((i for i, st in enumerate(_statuses18) if st == 422), None)
h.check("DC-M17a all 12 race attempts individually accounted (201 pre-withdrawal or 422 consent-gate), refusals monotonic",
        len(exec_res) == 12
        and all(st == 201 or (st == 422 and "consent_grant" in r)
                for st, r in zip(_statuses18, _reasons18))
        and (_first_refusal is None
             or all(st == 422 for st in _statuses18[_first_refusal:])),
        f"statuses={_statuses18} reasons={_reasons18}")
# Submission-order evidence anchored on the withdrawal commit instant
# recorded as grant_valid_to on the grant row itself (the fact-validity
# end written in the withdrawal transaction), not only updated_at:
# no delivery for this instance/consent may be created after it.
_late_by_commit = int(h.sql(f"""
    SELECT COUNT(DISTINCT d.id) FROM document_deliveries d
    JOIN consent_grants g ON g.tenant_id=d.tenant_id AND g.consent_id=d.consent_id
    WHERE d.tenant_id=1 AND d.instance_id={inst18['id']}
      AND d.consent_id={c18_cons['id']}
      AND g.document_type='EXPLANATION_INITIAL' AND g.method_type='EMAIL_SEND'
      AND d.created_at > g.grant_valid_to
"""))
h.check("DC-M17b no delivery created after the withdrawal commit instant (grant_valid_to on the grant row)",
        _late_by_commit == 0, f"late_by_commit={_late_by_commit}")

# ---------------------------------------------------------------------------
# S2-17: DELIVERED_BASIS -> CORRECTION(INVALIDATE) -> not complete -> fresh DELIVERED_BASIS -> complete; REPLACE rejected
# RW-3 fixture alignment: the attempt is a MANUAL_REGISTERED delivery whose
# completion is established by a bound verification (RW3-M03 model);
# CORRECTION semantics are unchanged.
p17 = h.clone_party("S217")
c17 = h.clone_contract("S217", owner_party_id=p17)
inst17 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c17, p17)
s, d17 = manager.call("POST", f"{h.G104}/deliveries/register-manual", {
    "instance_id": inst17["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": p17, "address": "手交"},
    "execution_idempotency_key": f"s217-{uuid.uuid4().hex[:8]}",
    "occurred_at": "2026-11-20T01:00:00Z",
    "events": [{"event_type": "DELIVERED_BASIS",
                "occurred_at": "2026-11-20T01:00:00Z",
                "evidence_file_id": ev_file_id}],
})
assert s == 201, (s, d17)
basis_ev_id = d17["events"][0]["id"]
s_v17, _v17 = manager.call("POST", f"{h.G104}/deliveries/{d17['id']}/verifications", {
    "event_id": basis_ev_id,
    "evidence_file_id": ev_file_id,
    "verification_result": "PASSED",
})
assert s_v17 == 201, (s_v17, _v17)
_, ds17_v = manager.call("GET", f"{h.G104}/instances/{inst17['id']}/delivery-status")
d17 = [a for a in ds17_v["attempts"] if a["id"] == d17["id"]][0]
assert d17["completed"] is True, d17

# REPLACE must be rejected (422)
s_rep_bad, _ = manager.call("POST", f"{h.G104}/deliveries/{d17['id']}/events", {
    "event_type": "CORRECTION",
    "corrects_event_id": basis_ev_id,
    "correction_effect": "REPLACE",
    "occurred_at": "2026-11-20T02:00:00Z",
})
# INVALIDATE -> not complete
s_inv, res_inv = manager.call("POST", f"{h.G104}/deliveries/{d17['id']}/events", {
    "event_type": "CORRECTION",
    "corrects_event_id": basis_ev_id,
    "correction_effect": "INVALIDATE",
    "occurred_at": "2026-11-20T02:00:00Z",
})
# Fresh DELIVERED_BASIS + verification -> complete again
s_fresh, res_fresh_ev = manager.call("POST", f"{h.G104}/deliveries/{d17['id']}/events", {
    "event_type": "DELIVERED_BASIS",
    "occurred_at": "2026-11-20T03:00:00Z",
    "evidence_file_id": ev_file_id,
})
assert s_fresh == 201, (s_fresh, res_fresh_ev)
fresh_ev_id = res_fresh_ev["event"]["id"]
s_v17b, _v17b = manager.call("POST", f"{h.G104}/deliveries/{d17['id']}/verifications", {
    "event_id": fresh_ev_id,
    "evidence_file_id": ev_file_id,
    "verification_result": "PASSED",
})
assert s_v17b == 201, (s_v17b, _v17b)
_, ds17_f = manager.call("GET", f"{h.G104}/instances/{inst17['id']}/delivery-status")
res_fresh = {"delivery": [a for a in ds17_f["attempts"] if a["id"] == d17["id"]][0]}
h.check("S2-17 CORRECTION(INVALIDATE) clears completion, fresh DELIVERED_BASIS restores; REPLACE rejected",
        s_rep_bad == 422
        and s_inv == 201 and res_inv["delivery"]["completed"] is False
        and s_fresh == 201 and res_fresh["delivery"]["completed"] is True,
        f"rep={s_rep_bad} inv={res_inv['delivery']['completed']} fresh={res_fresh['delivery']['completed']}")

# ---------------------------------------------------------------------------
# DC-22: after completed attempt, second attempt that fails does not revoke completion
# ---------------------------------------------------------------------------
s_att2, att2 = manager.call("POST", f"{h.G104}/deliveries/register-manual", {
    "instance_id": inst17["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": p17, "address": "再送手交"},
    "execution_idempotency_key": f"dc22-att2-{uuid.uuid4().hex[:8]}",
    "occurred_at": "2026-11-21T01:00:00Z",
    "events": [{"event_type": "FAILED",
                "occurred_at": "2026-11-21T01:00:00Z",
                "note": "不在のため持ち戻り"}],
})
assert s_att2 == 201, (s_att2, att2)
s_fail = 201
res_fail = {"delivery": att2}
_, ds22 = manager.call("GET", f"{h.G104}/instances/{inst17['id']}/delivery-status")
h.check("DC-22 second attempt FAILED does not revoke completion of attempt 1",
        s_fail == 201
        and res_fail["delivery"]["completed"] is False
        and ds22["delivered"] is True,
        f"att2_comp={res_fail['delivery']['completed']} inst_deliv={ds22['delivered']}")

# ---------------------------------------------------------------------------
# DC-23: PAPER_MAIL DISPATCHED -> BOUNCED -> DELIVERED_BASIS on same attempt
# RW-3 fixture alignment: paper mail is registered manually (no postal
# executor exists); completion is established by bound verification.
# ---------------------------------------------------------------------------
p23 = h.clone_party("DC23")
c23 = h.clone_contract("DC23", owner_party_id=p23)
inst23 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c23, p23)
s, d23 = manager.call("POST", f"{h.G104}/deliveries/register-manual", {
    "instance_id": inst23["id"],
    "method": "PAPER_MAIL",
    "destination_snapshot": {"party_id": p23, "address": "東京都千代田区1-1"},
    "execution_idempotency_key": f"dc23-{uuid.uuid4().hex[:8]}",
    "occurred_at": "2026-11-18T01:00:00Z",
    "events": [{"event_type": "DISPATCHED", "occurred_at": "2026-11-18T01:00:00Z"}],
})
assert s == 201 and d23["completed"] is False, (s, d23)
_, ds23_1 = manager.call("GET", f"{h.G104}/instances/{inst23['id']}/delivery-status")

# SPEC-GAP: spec mentions RETURNED for returned paper mail; domain_g104 DELIVERY_EVENT_TYPES uses BOUNCED/FAILED instead of RETURNED.
s_ret_spec, _ = manager.call("POST", f"{h.G104}/deliveries/{d23['id']}/events", {
    "event_type": "RETURNED",
    "occurred_at": "2026-11-19T01:00:00Z",
})
s_bnc, b_bnc = manager.call("POST", f"{h.G104}/deliveries/{d23['id']}/events", {
    "event_type": "BOUNCED",
    "occurred_at": "2026-11-19T01:00:00Z",
    "note": "宛先不明返戻",
})
s_del23, b_del23 = manager.call("POST", f"{h.G104}/deliveries/{d23['id']}/events", {
    "event_type": "DELIVERED_BASIS",
    "occurred_at": "2026-11-20T05:00:00Z",
    "note": "再郵送到達確認",
    "evidence_file_id": ev_file_id,
})
assert s_del23 == 201, (s_del23, b_del23)
s_v23, _v23 = manager.call("POST", f"{h.G104}/deliveries/{d23['id']}/verifications", {
    "event_id": b_del23["event"]["id"],
    "evidence_file_id": ev_file_id,
    "verification_result": "PASSED",
})
assert s_v23 == 201, (s_v23, _v23)
_, ds23_2 = manager.call("GET", f"{h.G104}/instances/{inst23['id']}/delivery-status")
b_del23 = {"delivery": [a for a in ds23_2["attempts"] if a["id"] == d23["id"]][0]}
h.check("DC-23 PAPER_MAIL DISPATCHED->BOUNCED->DELIVERED_BASIS on same attempt completes with 1 attempt",
        ds23_1["delivered"] is False
        and s_ret_spec == 422
        and s_bnc == 201 and b_bnc["delivery"]["completed"] is False
        and s_del23 == 201 and b_del23["delivery"]["completed"] is True
        and ds23_2["delivered"] is True
        and len(ds23_2["attempts"]) == 1,
        f"ds1={ds23_1['delivered']} bnc={s_bnc} del23={s_del23} ds2={ds23_2}")

# ---------------------------------------------------------------------------
# DC-20: manual registration of past delivery before consent -> UNVERIFIED, does not authorize execute
# ---------------------------------------------------------------------------
p20 = h.clone_party("DC20")
c20 = h.clone_contract("DC20", owner_party_id=p20)
inst20 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c20, p20)
s_man, d_man = manager.call("POST", f"{h.G104}/deliveries/register-manual", {
    "instance_id": inst20["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p20, "email": "old@example.test"},
    "occurred_at": "2026-10-01T00:00:00Z",
    "events": [{"event_type": "RECORD_COMPLETED", "occurred_at": "2026-10-01T00:00:00Z"}],
    "historical_copy_ref": "LEGACY-MAIL-001",
})
s_exec20, _ = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst20["id"],
    "method": "EMAIL_SEND",
    "destination_snapshot": {"party_id": p20, "email": "old@example.test"},
    "execution_idempotency_key": f"dc20-exec-{uuid.uuid4().hex[:8]}",
})
h.check("DC-20 manual past delivery without consent -> UNVERIFIED, not completed, execute still rejected",
        s_man == 201
        and d_man["legality_assessment"] == "UNVERIFIED"
        and d_man["completed"] is False
        and s_exec20 == 422,
        f"man={s_man} leg={d_man.get('legality_assessment')} comp={d_man.get('completed')} exec={s_exec20}")

# ---------------------------------------------------------------------------
# DC-21 & S2-16: portal-grants rejected & PORTAL_POST/PORTAL_VIEW rejected (G1-06 gate)
# ---------------------------------------------------------------------------
# SPEC-GAP: two-stage portal flow (PORTAL_POST/VIEW_AVAILABLE -> VIEWED) is disabled until G1-06 by spec 6.5.
s_pg, b_pg = manager.call("POST", f"{h.G104}/portal-grants", {
    "instance_id": inst20["id"],
    "party_id": p20,
    "method_type": "PORTAL_POST",
})
s_pp, b_pp = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst20["id"],
    "method": "PORTAL_POST",
    "destination_snapshot": {"party_id": p20},
    "execution_idempotency_key": f"dc21-pp-{uuid.uuid4().hex[:8]}",
})
s_pv, b_pv = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst20["id"],
    "method": "PORTAL_VIEW",
    "destination_snapshot": {"party_id": p20},
    "execution_idempotency_key": f"dc21-pv-{uuid.uuid4().hex[:8]}",
})
h.check("DC-21/S2-16 portal-grants and PORTAL_POST/PORTAL_VIEW rejected (G1-06 gate)",
        s_pg == 422 and s_pp == 422 and s_pv == 422,
        f"pg={s_pg} {b_pg} pp={s_pp} {b_pp} pv={s_pv}")

# S5-H3 (COV08-M19): the portal refusals must be proven to be the
# G1-06 pre-launch gate (spec 6.5) itself -- each refusal carries the
# portal-specific reason, and neither the consent-gate reason nor the
# executor-missing reason may be what fired.
_pg_r = " ".join(h.blockers_of(b_pg))
_pp_r = " ".join(h.blockers_of(b_pp))
_pv_r = " ".join(h.blockers_of(b_pv))
h.check("DC-M19a portal-grants refusal carries the G1-06 portal-gate reason specifically",
        s_pg == 422 and "G1-06" in _pg_r and "ポータル" in _pg_r,
        f"{s_pg} {_pg_r}")
h.check("DC-M19b PORTAL_POST/PORTAL_VIEW refusals carry the spec 6.5 portal reason, distinct from consent/executor reasons",
        s_pp == 422 and s_pv == 422
        and all("G1-06" in r and "6.5" in r for r in (_pp_r, _pv_r))
        and all("consent_grant" not in r and "実行器が存在しない" not in r
                for r in (_pp_r, _pv_r)),
        f"pp={_pp_r} pv={_pv_r}")

# S5-H1 (COV08-M03): physical stored-file byte integrity (see schema SC-M03).
fid_m03, _sha_m03 = h.make_stored_file(tag="dc-m03", content=b"DC-M03-BYTES!")
ok_m03, det_m03 = h.verify_stored_file_bytes(
    fid_m03, expected_content=b"DC-M03-BYTES!")
h.check("DC-M03a stored file physical bytes read back & verified", ok_m03, det_m03)
key_m03 = h.sql(f"SELECT storage_key FROM stored_files WHERE id={fid_m03}")
h.write_stored_file_physical(key_m03, b"TAMPERED-BYTES")
ok_m03b, det_m03b = h.verify_stored_file_bytes(fid_m03)
h.check("DC-M03b tampered physical bytes detected (must not verify)",
        not ok_m03b, det_m03b)
h.delete_stored_file_physical(key_m03)
ok_m03c, det_m03c = h.verify_stored_file_bytes(fid_m03)
h.check("DC-M03c deleted physical file detected (must not verify)",
        not ok_m03c, det_m03c)

h.finish()
