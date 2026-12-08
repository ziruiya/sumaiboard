"""G1-04 RW-6 Stage 3 sub-batch E (FIX-E links/flags/audit):
COV04-M07 (cross-contract case links require a real business basis),
COV04-M09 (occurred_unknown is a strict boolean, mutually exclusive
with a concrete occurred_at), COV04-M10 (case-link idempotency verifies
case_id and business identity; conflicts are explicit, never silently
merged), COV04-M16 (complaint-path rejections leave an independent
REJECTED audit record, per the frozen Sec.14.4 action list).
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


def make_complaint(desc, building=1):
    s, b = manager.call("POST", "/api/rental/complaints", {
        "building_id": building, "category": "NOISE", "urgency": "NORMAL",
        "description": desc, "assigned_user_id": 2,
        "received_at": "2026-05-10T01:00:00Z",
    })
    assert s == 201, (s, b)
    return b["id"]


def link(cid, payload, client=manager):
    return client.call("POST", f"{G}/complaints/{cid}/case-links", payload)


def rejected_audits(action_like):
    out = h.sql(
        "SELECT COUNT(*) FROM audit_events WHERE result='REJECTED' "
        f"AND action LIKE '{action_like}'")
    return int(out)


# Contract WITH a building-1 unit relation (template clone) and one
# WITHOUT any unit relation (assignments removed by fixture SQL).
pA = h.clone_party("S3EL-A")
c_related = h.clone_contract("S3EL-A", owner_party_id=pA)
# Fixture construction: give the related contract a real unit
# assignment in the complaint's building (building 20).
unit20 = int(h.sql("SELECT id FROM units WHERE tenant_id=1 "
                   "AND building_id=20 ORDER BY id LIMIT 1"))
h.sql("INSERT INTO management_contract_units "
      "(tenant_id, management_contract_id, unit_id, valid_from) "
      f"VALUES (1, {c_related}, {unit20}, '2026-01-01')")
pB = h.clone_party("S3EL-B")
c_unrelated = h.clone_contract("S3EL-B", owner_party_id=pB)
h.sql("DELETE FROM management_contract_units "
      f"WHERE tenant_id=1 AND management_contract_id={c_unrelated}")

cmp1 = make_complaint(f"S3E-M07-{tag}", building=20)
# R4 fixture alignment (S3-R3-07-A, disclosed): record the real
# occurrence time on the fixture rows; the link relation is proven
# at the occurrence, not via the received time.
h.sql("UPDATE complaints SET occurred_at='2026-05-10 00:00:00', "
      f"occurred_unknown=0 WHERE id={cmp1}")

# ---------------------------------------------------------------------------
# COV04-M07: a link with no business basis is rejected; a link to a
# contract sharing the complaint's building, with a stated basis, works.
# ---------------------------------------------------------------------------
s, b = link(cmp1, {"case_id": f"CASE-{tag}-X",
                   "management_contract_id": c_related})
h.check("S3E-M07 case link without basis is rejected (422)",
        s == 422, f"{s} {b}")
s, b = link(cmp1, {"case_id": f"CASE-{tag}-X",
                   "management_contract_id": c_unrelated,
                   "basis": "根拠なき関連付け"})
h.check("S3E-M07 case link to an unrelated contract is rejected (422)",
        s == 422, f"{s} {b}")
s, row1 = link(cmp1, {"case_id": f"CASE-{tag}-1",
                      "management_contract_id": c_related,
                      "basis": "同一建物の共用部事案"})
h.check("S3E-M07 case link with real building basis is created",
        s == 201, f"{s} {row1}")

# ---------------------------------------------------------------------------
# COV04-M10: idempotency verifies case_id + identity. Same pair with a
# different case_id conflicts; the same case_id on another complaint
# conflicts; an identical repeat returns the same row.
# ---------------------------------------------------------------------------
s, b = link(cmp1, {"case_id": f"CASE-{tag}-OTHER",
                   "management_contract_id": c_related,
                   "basis": "別ケースとして再提出"})
h.check("S3E-M10 same complaint+contract with a different case_id "
        "conflicts (409), not silently merged",
        s == 409, f"{s} {b}")
cmp2 = make_complaint(f"S3E-M10-{tag}", building=20)
h.sql("UPDATE complaints SET occurred_at='2026-05-10 00:00:00', "
      f"occurred_unknown=0 WHERE id={cmp2}")
s, b = link(cmp2, {"case_id": f"CASE-{tag}-1",
                   "management_contract_id": c_related,
                   "basis": "同一ケース番号の流用"})
h.check("S3E-M10 same case_id reused for a different complaint conflicts (409)",
        s == 409, f"{s} {b}")
s, row2 = link(cmp1, {"case_id": f"CASE-{tag}-1",
                      "management_contract_id": c_related,
                      "basis": "同一建物の共用部事案"})
h.check("S3E-M10 identical repeat is idempotent (same row id)",
        s == 201 and row2["id"] == row1["id"], f"{s} {row2} vs {row1}")

# ---------------------------------------------------------------------------
# COV04-M09: occurred_unknown strict boolean + mutual exclusion.
# ---------------------------------------------------------------------------
s, b = manager.call("POST", f"{G}/complaints/{cmp1}/classify", {
    "statutory_class": "STATUTORY_TENANT", "classification_note": "x",
    "occurred_unknown": "false", "occurred_at": "2026-05-10T00:00:00Z"})
h.check("S3E-M09 string 'false' for occurred_unknown is rejected (422)",
        s == 422, f"{s} {b}")
s, b = manager.call("POST", f"{G}/complaints/{cmp1}/actions", {
    "action_type": "CONTACT", "occurred_at": "2026-05-11T00:00:00Z",
    "occurred_unknown": True, "summary": "矛盾した時刻指定"})
h.check("S3E-M09 occurred_unknown=true together with occurred_at is "
        "rejected (422)", s == 422, f"{s} {b}")
s, b = manager.call("POST", f"{G}/complaints/{cmp1}/classify", {
    "statutory_class": "STATUTORY_TENANT", "classification_note": "x",
    "occurred_unknown": False})
h.check("S3E-M09 occurred_unknown=false without occurred_at is rejected (422)",
        s == 422, f"{s} {b}")
s, b = manager.call("POST", f"{G}/complaints/{cmp1}/classify", {
    "statutory_class": "STATUTORY_TENANT", "classification_note": "正常系",
    "occurred_unknown": True})
h.check("S3E-M09 occurred_unknown=true alone is accepted",
        s == 200, f"{s} {b}")

# ---------------------------------------------------------------------------
# COV04-M16: complaint-path rejections (validation conflict + role
# gate) produce independent REJECTED audit records.
# ---------------------------------------------------------------------------
n0 = rejected_audits("g104.complaints%")
s, b = link(cmp1, {"case_id": f"CASE-{tag}-ZZZ",
                   "management_contract_id": c_related,
                   "basis": "監査確認用の競合"})
h.check("S3E-M16 setup: conflicting case link is rejected (409)",
        s == 409, f"{s} {b}")
s, b = finance.call("POST", f"{G}/complaints/{cmp1}/classify", {
    "statutory_class": "STATUTORY_TENANT", "classification_note": "権限なし"})
h.check("S3E-M16 setup: hq_finance classify is forbidden (403)",
        s == 403, f"{s} {b}")
n1 = rejected_audits("g104.complaints%")
h.check("S3E-M16 complaint-path rejections are independently audited "
        "(REJECTED audit rows increased)",
        n1 > n0, f"before={n0} after={n1}")

h.finish()
