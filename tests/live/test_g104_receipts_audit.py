"""G1-04 live external document receipts & audit tests (Batch E suite 5):
DC-12, S2-30, DC-38, duplicate/supersede receipts, S2-32, DC-39.
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()   # user 4, executive
manager = h.demo(2) # user 2, manager (SM-03)
advisor = h.demo(1) # user 1, advisor (AD-01-1)
owner_a = h.demo(47) # user 47, owner (OW-A, party_id=2)
owner_b = h.demo(48) # user 48, owner (OW-B, party_id=3)

_, _, expl_ver_id = h.ensure_active_template(manager, exec1, "EXPLANATION_INITIAL")

# ---------------------------------------------------------------------------
# Setup contracts/instances/files for receipts
# ---------------------------------------------------------------------------
p_a = h.clone_party("RA-A")
c_a = h.clone_contract("RA-A", owner_party_id=p_a)
p_b = h.clone_party("RA-B")
c_b = h.clone_contract("RA-B", owner_party_id=p_b)

inst_a = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c_a, p_a)
inst_b = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, c_b, p_b)

f1, sha1 = h.make_stored_file("dc12-r1", content=b"%PDF-1.4 receipt-1\n")
f2, sha2 = h.make_stored_file("dc12-r2", content=b"%PDF-1.4 receipt-2\n")
f_lease, sha_lease = h.make_stored_file("s230-lease", content=b"%PDF-1.4 lease-signed\n")

# ---------------------------------------------------------------------------
# 1. DC-12: create receipt -> REGISTERED_ONLY; executive confirm -> EXECUTIVE_CONFIRMED; VERIFIED rejected
# ---------------------------------------------------------------------------
ns = f"cloudsign-{uuid.uuid4().hex[:6]}"
ref = f"CS-DOC-{uuid.uuid4().hex[:8]}"

s_ver_bad, b_ver_bad = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_a["id"],
    "file_id": f1,
    "returned_file_hash": sha1,
    "service_name": "CloudSign",
    "external_namespace": ns,
    "external_reference": ref,
    "obtained_at": "2026-11-20T01:00:00Z",
    "verification_level": "VERIFIED",
})
h.check("DC-12a creating receipt with verification_level=VERIFIED rejected (422)",
        s_ver_bad == 422, f"{s_ver_bad} {b_ver_bad}")

s_rec, rec1 = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_a["id"],
    "file_id": f1,
    "returned_file_hash": sha1,
    "service_name": "CloudSign",
    "external_namespace": ns,
    "external_reference": ref,
    "signed_at_external": "2026-11-20T00:50:00Z",
    "obtained_at": "2026-11-20T01:00:00Z",
})
h.check("DC-12b create receipt -> REGISTERED_ONLY",
        s_rec == 201 and rec1["verification_level"] == "REGISTERED_ONLY" and rec1["status"] == "ACTIVE",
        f"{s_rec} {rec1}")

# Manager cannot confirm; executive confirming with VERIFIED rejected; executive confirming -> EXECUTIVE_CONFIRMED
s_mgr_c, _ = manager.call("POST", f"{h.G104}/receipts/{rec1['id']}/confirm", {})
s_ver_c, _ = exec1.call("POST", f"{h.G104}/receipts/{rec1['id']}/confirm", {"verification_level": "VERIFIED"})
s_conf, rec1_conf = exec1.call("POST", f"{h.G104}/receipts/{rec1['id']}/confirm", {"note": "署名証跡確認済"})
h.check("DC-12c executive confirm -> EXECUTIVE_CONFIRMED; manager & VERIFIED rejected",
        s_mgr_c == 403 and s_ver_c == 422
        and s_conf == 200 and rec1_conf["verification_level"] == "EXECUTIVE_CONFIRMED",
        f"mgr={s_mgr_c} ver={s_ver_c} conf={s_conf} {rec1_conf}")

# ---------------------------------------------------------------------------
# 2. S2-30: LEASE subject with source_document_hash != returned_file_hash accepted
# ---------------------------------------------------------------------------
lease_id = int(h.sql("SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
s_lease, rec_lease = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "LEASE",
    "subject_id": lease_id,
    "file_id": f_lease,
    "returned_file_hash": sha_lease,
    "source_document_hash": "a" * 64,
    "service_name": "GMOサイン",
    "external_namespace": f"gmo-{uuid.uuid4().hex[:6]}",
    "external_reference": f"GMO-{uuid.uuid4().hex[:8]}",
    "obtained_at": "2026-11-20T02:00:00Z",
})
h.check("S2-30 LEASE receipt with differing source_document_hash & returned_file_hash accepted",
        s_lease == 201
        and rec_lease["status"] == "ACTIVE"
        and rec_lease["source_document_hash"] == "a" * 64
        and rec_lease["returned_file_hash"] == sha_lease,
        f"{s_lease} {rec_lease}")

# ---------------------------------------------------------------------------
# 3. DC-38: receipt with instance of another contract -> 409 conflict & VOID record
# ---------------------------------------------------------------------------
ns_mm = f"mismatch-{uuid.uuid4().hex[:6]}"
ref_mm = f"MM-{uuid.uuid4().hex[:8]}"
s_mm, b_mm = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_b["id"],  # belongs to c_b, not c_a
    "file_id": f1,
    "returned_file_hash": sha1,
    "service_name": "CloudSign",
    "external_namespace": ns_mm,
    "external_reference": ref_mm,
    "obtained_at": "2026-11-20T03:00:00Z",
})
void_cnt = int(h.sql(f"""
    SELECT COUNT(*) FROM external_document_receipts
    WHERE tenant_id=1 AND external_namespace='{h.sql_escape(ns_mm)}'
      AND external_reference='{h.sql_escape(ref_mm)}'
      AND status='VOID' AND void_reason='IDENTITY_MISMATCH'
"""))
h.check("DC-38 mismatched contract/instance returns 409 and records VOID conflict row",
        s_mm == 409 and void_cnt == 1,
        f"s={s_mm} b={b_mm} void_cnt={void_cnt}")

# ---------------------------------------------------------------------------
# 4. Duplicate receipt & supersede flow
# ---------------------------------------------------------------------------
s_dup, rec1_dup = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_a["id"],
    "file_id": f1,
    "returned_file_hash": sha1,
    "service_name": "CloudSign",
    "external_namespace": ns,
    "external_reference": ref,
    "obtained_at": "2026-11-20T01:00:00Z",
})
same_cnt = int(h.sql(f"""
    SELECT COUNT(*) FROM external_document_receipts
    WHERE tenant_id=1 AND external_namespace='{h.sql_escape(ns)}'
      AND external_reference='{h.sql_escape(ref)}' AND returned_file_hash='{sha1}'
"""))
h.check("REC-DUP duplicate same namespace/reference/hash returns same id (count=1)",
        s_dup == 201 and rec1_dup["id"] == rec1["id"] and same_cnt == 1,
        f"s={s_dup} id1={rec1['id']} id2={rec1_dup.get('id')} cnt={same_cnt}")

# Different hash same reference without supersede -> 409
s_diff_no, b_diff_no = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_a["id"],
    "file_id": f2,
    "returned_file_hash": sha2,
    "service_name": "CloudSign",
    "external_namespace": ns,
    "external_reference": ref,
    "obtained_at": "2026-11-21T01:00:00Z",
})
# Manager with supersede=True -> 403
s_sup_mgr, _ = manager.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_a["id"],
    "file_id": f2,
    "returned_file_hash": sha2,
    "service_name": "CloudSign",
    "external_namespace": ns,
    "external_reference": ref,
    "obtained_at": "2026-11-21T01:00:00Z",
    "supersede": True,
})
# Executive with supersede=True -> 201 new receipt, old SUPERSEDED with superseded_by_receipt_id
s_sup_ex, rec2 = exec1.call("POST", f"{h.G104}/receipts", {
    "subject_type": "MANAGEMENT_CONTRACT",
    "subject_id": c_a,
    "instance_id": inst_a["id"],
    "file_id": f2,
    "returned_file_hash": sha2,
    "service_name": "CloudSign",
    "external_namespace": ns,
    "external_reference": ref,
    "obtained_at": "2026-11-21T01:00:00Z",
    "supersede": True,
})
_, rec1_after = manager.call("GET", f"{h.G104}/receipts/{rec1['id']}")
h.check("REC-SUP different hash requires executive supersede; sets old SUPERSEDED & superseded_by_receipt_id",
        s_diff_no == 409 and s_sup_mgr == 403
        and s_sup_ex == 201 and rec2["status"] == "ACTIVE"
        and rec1_after["status"] == "SUPERSEDED"
        and rec1_after["superseded_by_receipt_id"] == rec2["id"],
        f"no={s_diff_no} mgr={s_sup_mgr} ex={s_sup_ex} old={rec1_after}")

# ---------------------------------------------------------------------------
# 5. S2-32: rejected ISSUE leaves audit_events record even though tx rolled back
# ---------------------------------------------------------------------------
s, bad_inst = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "EXPLANATION_INITIAL",
    "template_version_id": expl_ver_id,
    "management_contract_id": c_a,
    "recipient_party_id": p_a,
    "business_root_key": f"S232-{uuid.uuid4().hex[:8]}",
    "applicability_mode": "FULL",
    "content_snapshot": {"title": "欠落", "items": {"item1": {"value_state": "SET", "value": "x"}}},
})
assert s == 201, (s, bad_inst)
exec1.call("POST", f"{h.G104}/instances/{bad_inst['id']}/second-confirm", {})

before_aud = int(h.sql(f"""
    SELECT COUNT(*) FROM audit_events
    WHERE action='g104.issue.rejected' AND object_type='document_instances'
      AND object_id={bad_inst['id']} AND result='REJECTED'
"""))
s_fail_iss, _ = manager.call("POST", f"{h.G104}/instances/{bad_inst['id']}/issue", {})
_, bad_after = manager.call("GET", f"{h.G104}/instances/{bad_inst['id']}")
after_aud = int(h.sql(f"""
    SELECT COUNT(*) FROM audit_events
    WHERE action='g104.issue.rejected' AND object_type='document_instances'
      AND object_id={bad_inst['id']} AND result='REJECTED'
"""))
h.check("S2-32 rejected ISSUE rolls back instance (stays DRAFT) but persists REJECTED audit_events row",
        s_fail_iss == 422
        and bad_after["status"] == "DRAFT"
        and before_aud == 0 and after_aud == 1,
        f"iss={s_fail_iss} status={bad_after.get('status')} aud={before_aud}->{after_aud}")

# ---------------------------------------------------------------------------
# 6. DC-39: unauthorized user / different-party owner access rejected
# ---------------------------------------------------------------------------
# Seeded contract id=2 belongs to owner_party_id=2 (OW-A user 47); OW-B (user 48) is party_id=3.
inst_p2 = h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL", expl_ver_id, 2, 2)

# SPEC-GAP: domain_g104 has no direct file-download endpoint (/files/{id}) and owner portal access is gated until G1-06;
# verify role/party isolation on instance/receipt detail endpoints and g102 file-links.
s_owb_inst, _ = owner_b.call("GET", f"{h.G104}/instances/{inst_p2['id']}")
s_owa_inst, _ = owner_a.call("GET", f"{h.G104}/instances/{inst_p2['id']}")
s_adv_inst, _ = advisor.call("GET", f"{h.G104}/instances/{inst_p2['id']}")
s_owb_rec, _ = owner_b.call("GET", f"{h.G104}/receipts/{rec2['id']}")

s_lnk, lnk = manager.call("POST", f"/api/rental/g102/files/{inst_p2['file_id']}/links", {
    "entity_type": "MANAGEMENT_CONTRACT",
    "entity_id": 2,
    "link_role": "EVIDENCE",
    "visibility_class": "OWNER_VISIBLE",
})
assert s_lnk == 201, (s_lnk, lnk)
s_owa_lnk, _ = owner_a.call("GET", "/api/rental/g102/files/links?entity_type=MANAGEMENT_CONTRACT&entity_id=2")
s_owb_lnk, _ = owner_b.call("GET", "/api/rental/g102/files/links?entity_type=MANAGEMENT_CONTRACT&entity_id=2")

h.check("DC-39 unauthorized users and different-party owner (OW-B) rejected (403) on g104 & file-links",
        s_owb_inst == 403 and s_owa_inst == 403 and s_adv_inst == 403 and s_owb_rec == 403
        and s_owa_lnk == 200 and s_owb_lnk == 403,
        f"inst=(owb:{s_owb_inst},owa:{s_owa_inst},adv:{s_adv_inst}) rec={s_owb_rec} lnk=(owa:{s_owa_lnk},owb:{s_owb_lnk})")

h.finish()
