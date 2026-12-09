"""G1-04 Stage 4 R3 minimal targeted rework suite (S4-R2-01..04).

Verdict SUMAIBOARD-G1-04-STAGE4-R2-SIGNOFF-20261209 section 11.2:
counterexamples S4R3-A01..A04, S4R3-B01..B08, S4R3-C01..C02.
Product scope is backend/domain_g104.py only; zero schema.
Stack binding via env: S4R3_BASE / S4R3_APP_CONTAINER /
S4R3_MYSQL_CONTAINER / S4R3_DEPLOYMENT_ID (own stack g104s4r3,
app 19299 / mysql 14206, faketime 2026-11-30).

Fixture discipline: this suite manages file_links associations
EXPLICITLY (auto_link_evidence=False); every link's created_at is a
deliberate fixture fact (association establishment time).
"""
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.BASE = os.environ.get("S4R3_BASE", "http://127.0.0.1:19299")
h.APP_CONTAINER = os.environ.get("S4R3_APP_CONTAINER", "g104s4r3-app")
h.MYSQL_CONTAINER = os.environ.get("S4R3_MYSQL_CONTAINER", "g104s4r3-mysql")

_out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "printenv",
                       "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _out.stdout.strip() == os.environ.get(
    "S4R3_DEPLOYMENT_ID", "sumaiboard-g104s4r3"), _out.stdout
assert h.sql("SELECT DATABASE()") == h.DB_NAME
print("s4r3 environment guard OK")

exec1 = h.guest()    # executive
manager = h.demo(2)  # manager

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")
_, _, fin_ver_id = h.ensure_active_template(manager, exec1, "FINAL_REPORT")

P_START, P_END = "2026-04-01", "2027-03-31"


def done_items(ref):
    return [{"item": f"item{i}", "status": "DONE",
             "evidence_ref": ref} for i in (1, 2, 3)]


def _deliver_explain(inst, pid, completed_at=None):
    _, d = manager.call("POST", f"{h.G104}/deliveries/execute", {
        "instance_id": inst["id"],
        "method": "HAND",
        "destination_snapshot": {"party_id": pid, "address": "手交"},
        "execution_idempotency_key": f"rep-{inst['id']}-{uuid.uuid4().hex[:8]}",
    })
    manager.call("POST", f"{h.G104}/explanations", {
        "instance_id": inst["id"],
        "delivery_id": d["id"],
        "party_id": pid,
        "method": "IN_PERSON",
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED",
        "understanding_confirmed": True,
    })
    if completed_at is not None:
        ts = completed_at.replace("T", " ").replace("Z", "")
        h.sql(f"UPDATE delivery_events SET occurred_at='{ts}' "
              f"WHERE delivery_id={d['id']}")
        h.sql(f"UPDATE delivery_execution_receipts SET executed_at='{ts}' "
              f"WHERE delivery_id={d['id']}")
        h.sql(f"UPDATE explanation_records SET started_at='{ts}', "
              f"ended_at='{ts}' WHERE instance_id={inst['id']}")
        h.sql(f"UPDATE document_instances SET issued_at='{ts}' "
              f"WHERE id={inst['id']}")
    return inst


def issue_report(cid, pid, ps, pe, items, completed_at=None):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"PERIODIC_REPORT ({ps}..{pe})",
        extra={"implementation_items": items})
    inst = h.create_and_issue_doc(
        manager, exec1, "PERIODIC_REPORT", rep_ver_id, cid, pid,
        content_snapshot=snap, subject_refs={"period_start": ps,
                                             "period_end": pe},
        auto_link_evidence=False)
    return _deliver_explain(inst, pid, completed_at)


def valid(iid):
    _, rv = manager.call(
        "GET", f"{h.G104}/criteria/report-valid?instance_id={iid}")
    return rv


def fresh(tag, start=None, status=None, end=None):
    p = h.clone_party(tag)
    overrides = {}
    if start is not None:
        overrides["start_date"] = f"'{start}'"
    if status is not None:
        overrides["status"] = f"'{status}'"
    if end is not None:
        overrides["end_date"] = f"'{end}'"
    c = h.clone_contract(tag, owner_party_id=p,
                         extra_overrides=overrides or None)
    return p, c


def link_file(file_id, entity_type, entity_id, created_at=None):
    cols = ("tenant_id, file_id, entity_type, entity_id, link_role, "
            "visibility_class, linked_by, created_by, updated_by")
    vals = (f"1, {file_id}, '{entity_type}', {entity_id}, 'EVIDENCE', "
            "'INTERNAL', 4, 4, 4")
    if created_at is not None:
        cols += ", created_at, updated_at"
        vals += f", '{created_at}', '{created_at}'"
    h.sql(f"INSERT INTO file_links ({cols}) VALUES ({vals}) "
          "ON DUPLICATE KEY UPDATE id=id")


def cevent(cid, kind, fact_at, precision=None):
    payload = {"contract_id": cid, "event_kind": kind,
               "fact_at": fact_at, "source": "MANUAL"}
    if precision:
        payload["fact_precision"] = precision
    s, body = manager.call("POST", f"{h.G104}/conclusion-events", payload)
    assert s == 201, (s, body)
    return body


def determine(cid, basis="S4R3判定", corrects=None):
    payload = {"contract_id": cid, "basis_evidence": basis}
    if corrects is not None:
        payload["corrects_exemption_id"] = corrects
    s, body = exec1.call(
        "POST", f"{h.G104}/report-exemptions/determine", payload)
    assert s == 201, (s, body)
    return body


def invalidate(eid, kind, reason="S4R3失効", effective_at=None, basis_ref=None):
    payload = {"invalidation_reason": reason, "invalidation_kind": kind}
    if effective_at is not None:
        payload["effective_at"] = effective_at
    if basis_ref is not None:
        payload["effective_basis_ref"] = basis_ref
    s, body = manager.call(
        "POST", f"{h.G104}/report-exemptions/{eid}/invalidate", payload)
    assert s == 200, (s, body)
    return body


def inv_eff(row):
    try:
        return json.loads(row["invalidation_reason"])["s4b_invalidation"]["effective_at"]
    except Exception:
        return None


def reconcile(cid):
    s, body = manager.call("POST", f"{h.G104}/reconcile/obligations",
                           {"contract_id": cid})
    assert s == 200, (s, body)
    return body


def gaps_of(resp, cid, kind=None):
    out = [g for g in resp["gaps"] if g.get("contract_id") == cid]
    if kind:
        out = [g for g in out if g["kind"] == kind]
    return out


def legit_setup(tag, link_mode="instance"):
    """Contract + window report (2025-11-01..2026-10-31, completed
    2026-10-15) citing file F + RENEWAL 2026-11-01T00:00:00Z.
    link_mode controls F's association fixture:
      instance: F->report instance link at issuance (2026-10-15) and
                F->contract link at 2026-10-01 (both pre-cutoff).
      none:     no links at all.
      contract_now: F->contract link at faketime now (2026-11-30).
      contract_post: F uploaded+linked after renewal (2026-11-20).
    """
    p, c = fresh(tag, start="2025-11-01")
    cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
    fid, _ = h.make_stored_file(f"s4r3-{tag.lower()}")
    rep = issue_report(c, p, "2025-11-01", "2026-10-31",
                       done_items(f"stored_file:{fid}"),
                       completed_at="2026-10-15T01:00:00Z")
    if link_mode == "instance":
        link_file(fid, "DOCUMENT_INSTANCE", rep["id"],
                  created_at="2026-10-15 01:00:00")
        link_file(fid, "MANAGEMENT_CONTRACT", c,
                  created_at="2026-10-01 00:00:00")
    elif link_mode == "contract_now":
        h.sql(f"UPDATE stored_files SET created_at='2026-09-01 00:00:00' "
              f"WHERE id={fid}")
        link_file(fid, "MANAGEMENT_CONTRACT", c,
                  created_at="2026-11-30 12:00:00")
    elif link_mode == "contract_post":
        h.sql(f"UPDATE stored_files SET created_at='2026-11-20 00:00:00' "
              f"WHERE id={fid}")
        link_file(fid, "MANAGEMENT_CONTRACT", c,
                  created_at="2026-11-20 00:00:00")
    cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
    return p, c, rep, fid


# ================================================================ A (01)
# A01: tenant ACTIVE file with NO file_links association at all must
# not prove any report item.
p, c = fresh("S4R3A01")
fid, _ = h.make_stored_file("s4r3-a01-nolink")
r = issue_report(c, p, P_START, P_END, done_items(f"stored_file:{fid}"))
rv = valid(r["id"])
h.check("S4R3-A01 tenant ACTIVE file with no business association does "
        "not prove a report item (S4-R2-01)",
        rv["valid"] is False, str(rv))

# A02a: file linked ONLY to the contract (no item-specific document
# association) does not prove a specific item.
p, c = fresh("S4R3A02A")
fid, _ = h.make_stored_file("s4r3-a02-contractonly")
link_file(fid, "MANAGEMENT_CONTRACT", c, created_at="2026-03-01 00:00:00")
r = issue_report(c, p, P_START, P_END, done_items(f"stored_file:{fid}"))
rv = valid(r["id"])
h.check("S4R3-A02a contract-only linked file does not prove a specific "
        "item (no item relevance)", rv["valid"] is False, str(rv))

# A02b: an ISSUED document of the same contract and period whose own
# recorded items are item2/item3 does not prove item1.
p, c = fresh("S4R3A02B")
fid, _ = h.make_stored_file("s4r3-a02-doc")
doc = issue_report(c, p, P_START, P_END, [
    {"item": "item2", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item3", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
])
link_file(fid, "DOCUMENT_INSTANCE", doc["id"],
          created_at="2026-11-30 12:00:00")
items = done_items(f"stored_file:{fid}")
items[0] = {"item": "item1", "status": "DONE",
            "evidence_ref": f"document_instance:{doc['id']}"}
r = issue_report(c, p, P_START, P_END, items)
rv = valid(r["id"])
h.check("S4R3-A02b same-contract document recording other items does "
        "not prove item1", rv["valid"] is False, str(rv))

# A03a: implementation evidence (a document recording item3 as DONE)
# must not automatically prove NOT_APPLICABLE for item3.
p, c = fresh("S4R3A03A")
fid, _ = h.make_stored_file("s4r3-a03-doc")
doc = issue_report(c, p, P_START, P_END, [
    {"item": "item3", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
])
items = done_items(f"stored_file:{fid}")
link_file(fid, "DOCUMENT_INSTANCE", doc["id"],
          created_at="2026-11-30 12:00:00")
items = [
    {"item": "item1", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item2", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item3", "status": "NOT_APPLICABLE",
     "basis": f"document_instance:{doc['id']}"},
]
# item1/item2 have no item-specific association either; isolate the NA
# proposition by giving them a recording document of their own.
doc2 = issue_report(c, p, P_START, P_END, [
    {"item": "item1", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item2", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
])
link_file(fid, "DOCUMENT_INSTANCE", doc2["id"],
          created_at="2026-11-30 12:00:00")
r = issue_report(c, p, P_START, P_END, items)
rv = valid(r["id"])
h.check("S4R3-A03a implementation document does not prove "
        "NOT_APPLICABLE for the same item",
        rv["valid"] is False
        and any("item3" in x for x in rv["reasons"]), str(rv))

# A03b: a stored_file whose only item association records item3 as
# DONE must not prove NOT_APPLICABLE for item3.
p, c = fresh("S4R3A03B")
fid, _ = h.make_stored_file("s4r3-a03-file")
doc = issue_report(c, p, P_START, P_END, [
    {"item": "item1", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item2", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item3", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
])
link_file(fid, "DOCUMENT_INSTANCE", doc["id"],
          created_at="2026-11-30 12:00:00")
items = [
    {"item": "item1", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item2", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item3", "status": "NOT_APPLICABLE",
     "basis": f"stored_file:{fid}"},
]
r = issue_report(c, p, P_START, P_END, items)
rv = valid(r["id"])
h.check("S4R3-A03b implementation file association does not prove "
        "NOT_APPLICABLE for the same item",
        rv["valid"] is False
        and any("item3" in x for x in rv["reasons"]), str(rv))

# A04: legitimate item- and proof-specific proof passes: item1 via a
# document recording item1 DONE; item2 via a file associated with a
# document recording item2 DONE; item3 NA via a document recording
# item3 NOT_APPLICABLE (an applicability basis).
p, c = fresh("S4R3A04")
fid, _ = h.make_stored_file("s4r3-a04-doc")
doc = issue_report(c, p, P_START, P_END, [
    {"item": "item1", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item2", "status": "DONE", "evidence_ref": f"stored_file:{fid}"},
    {"item": "item3", "status": "NOT_APPLICABLE",
     "basis": f"stored_file:{fid}"},
])
link_file(fid, "DOCUMENT_INSTANCE", doc["id"],
          created_at="2026-11-30 12:00:00")
items = [
    {"item": "item1", "status": "DONE",
     "evidence_ref": f"document_instance:{doc['id']}"},
    {"item": "item2", "status": "DONE",
     "evidence_ref": f"stored_file:{fid}"},
    {"item": "item3", "status": "NOT_APPLICABLE",
     "basis": f"document_instance:{doc['id']}"},
]
r = issue_report(c, p, P_START, P_END, items)
rv = valid(r["id"])
h.check("S4R3-A04 legitimate item/proof-specific evidence passes "
        "(document DONE record, file association, document NA record)",
        rv["valid"] is True, str(rv))

# ================================================================ B (02)
# B01: file uploaded and associated only AFTER the renewal must not
# retroactively create renewal-time eligibility.
p, c, rep, fid = legit_setup("S4R3B01", link_mode="contract_post")
det = determine(c)
h.check("S4R3-B01 file uploaded/associated after renewal does not "
        "create renewal-time eligibility (S4-R2-02)",
        det["determination"] == "NOT_EXEMPT", str(det))

# B02: file existed before the renewal, but its association
# confirmation time is not provable at the cutoff (association only
# established at evaluation time) -> no historical eligibility alone.
p, c, rep, fid = legit_setup("S4R3B02", link_mode="contract_now")
det = determine(c)
h.check("S4R3-B02 file association time unprovable at cutoff does not "
        "alone create historical eligibility",
        det["determination"] == "NOT_EXEMPT", str(det))

# B03: a file with a real pre-cutoff association still participates.
p, c, rep, fid = legit_setup("S4R3B03", link_mode="instance")
det = determine(c)
h.check("S4R3-B03 file with verifiable pre-cutoff association keeps "
        "renewal eligibility (EXEMPT)",
        det["determination"] == "EXEMPT", str(det))


def _correction_pair(tag, child_created, delete_child=False):
    """Legit coverage (report R1) plus a second report R2 issued
    before the renewal (2026-10-20) that later enters CORRECTED via a
    correction draft whose creation time is child_created."""
    p, c, rep, fid = legit_setup(tag, link_mode="instance")
    rk = f"R2-{uuid.uuid4().hex[:10]}"
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title="PERIODIC_REPORT (R2)",
        extra={"implementation_items": done_items(f"stored_file:{fid}")})
    s, r2 = manager.call("POST", f"{h.G104}/instances", {
        "document_type": "PERIODIC_REPORT",
        "template_version_id": rep_ver_id,
        "management_contract_id": c,
        "recipient_party_id": p,
        "business_root_key": rk,
        "content_snapshot": snap,
        "applicability_mode": "FULL",
        "subject_refs": {"period_start": "2026-11-01",
                         "period_end": "2027-10-31"},
    })
    assert s == 201, (s, r2)
    exec1.call("POST", f"{h.G104}/instances/{r2['id']}/second-confirm", {})
    s, r2i = manager.call("POST", f"{h.G104}/instances/{r2['id']}/issue", {})
    assert s == 200, (s, r2i)
    _deliver_explain(r2i, p, completed_at="2026-10-20T01:00:00Z")
    h.sql(f"UPDATE document_instances SET created_at='2026-10-18 00:00:00' "
          f"WHERE id={r2['id']}")
    s, rev = manager.call("POST", f"{h.G104}/instances", {
        "document_type": "PERIODIC_REPORT",
        "template_version_id": rep_ver_id,
        "management_contract_id": c,
        "recipient_party_id": p,
        "business_root_key": rk,
        "supersedes_instance_id": r2["id"],
        "content_snapshot": snap,
        "applicability_mode": "FULL",
        "subject_refs": {"period_start": "2026-11-01",
                         "period_end": "2027-10-31"},
    })
    assert s == 201, (s, rev)
    if child_created is not None:
        h.sql(f"UPDATE document_instances SET created_at='{child_created}' "
              f"WHERE id={rev['id']}")
    h.sql(f"UPDATE document_instances SET status='CORRECTED' "
          f"WHERE id={r2['id']}")
    if delete_child:
        h.sql(f"DELETE FROM document_instances WHERE id={rev['id']}")
    return p, c, rep


# B04: the correction was already pending BEFORE the renewal (draft
# created 2026-10-25, no successor issued by the cutoff): the
# original issued_at must not skip the unfinished-correction check.
p, c, rep = _correction_pair("S4R3B04", "2026-10-25 00:00:00",
                             delete_child=True)
det = determine(c)
h.check("S4R3-B04 correction pending before renewal blocks "
        "eligibility (not skipped by original issued_at)",
        det["determination"] == "NOT_EXEMPT", str(det))

# B05: the correction only arose AFTER the renewal (draft created at
# evaluation time): it must not negate the earlier eligibility.
p, c, rep = _correction_pair("S4R3B05", None)
det = determine(c)
h.check("S4R3-B05 correction arising after renewal does not negate "
        "established eligibility (EXEMPT)",
        det["determination"] == "EXEMPT", str(det))

# ================================================================ B (03)
# B06: multi-generation correction chain E1 EXEMPT -> E2 EXEMPT ->
# E3 NOT_EXEMPT: neither E1 nor E2 may be consumed any more, proven
# by the lineage alone (no VOID of any report).
p, c, rep, fid = legit_setup("S4R3B06", link_mode="instance")
e1 = determine(c)
assert e1["determination"] == "EXEMPT", e1
e2 = determine(c, basis="二代目更正", corrects=e1["id"])
assert e2["determination"] == "EXEMPT", e2
# a pre-renewal pending draft makes the next determination NOT_EXEMPT
snap = h.build_snapshot_for_baseline(
    manager, "STATUTORY_REPORT", title="blocker",
    extra={"implementation_items": done_items(f"stored_file:{fid}")})
s, blocker = manager.call("POST", f"{h.G104}/instances", {
    "document_type": "PERIODIC_REPORT",
    "template_version_id": rep_ver_id,
    "management_contract_id": c,
    "recipient_party_id": p,
    "business_root_key": f"BLK-{uuid.uuid4().hex[:10]}",
    "content_snapshot": snap,
    "applicability_mode": "FULL",
    "subject_refs": {"period_start": "2026-11-01",
                     "period_end": "2027-10-31"},
})
assert s == 201, (s, blocker)
h.sql(f"UPDATE document_instances SET created_at='2026-10-20 00:00:00' "
      f"WHERE id={blocker['id']}")
e3 = determine(c, basis="三代目更正", corrects=e2["id"])
assert e3["determination"] == "NOT_EXEMPT", e3
h.sql(f"DELETE FROM document_instances WHERE id={blocker['id']}")
# Exposure device (NOT a VOID): the contributing report's file
# association is withdrawn afterwards, so current coverage is
# incomplete and only a still-consumable E1/E2 could hide the gap.
h.sql(f"DELETE FROM file_links WHERE file_id={fid}")
gaps = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
_, rows = manager.call("GET", f"{h.G104}/report-exemptions?contract_id={c}")
orig = [r for r in rows if r["id"] in (e1["id"], e2["id"])]
h.check("S4R3-B06 multi-generation correction chain: E1/E2 EXEMPT "
        "no longer consumed (lineage only, no VOID), rows retained",
        len(gaps) == 1 and gaps[0]["period_start"] == "2025-11-01"
        and len(orig) == 2, f"gaps={gaps} orig={len(orig)}")

# B07: the SAME subsequent-change entry (contributing report VOID)
# is classified by the invalidation kind: ORIGINAL_ERROR denies
# retroactively, FUTURE_REVOCATION preserves the pre-change period.
p, c, rep, fid = legit_setup("S4R3B07A", link_mode="instance")
e = determine(c)
assert e["determination"] == "EXEMPT", e
invalidate(e["id"], "ORIGINAL_ERROR", reason="原始錯誤")
exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
           {"void_reason": "後続変化（原始錯誤の確定）"})
gaps_a = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
p, c, rep, fid = legit_setup("S4R3B07B", link_mode="instance")
e = determine(c)
assert e["determination"] == "EXEMPT", e
invalidate(e["id"], "FUTURE_REVOCATION", reason="将来条件変化",
           effective_at="2027-01-01T00:00:00Z")
exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
           {"void_reason": "後続変化（条件変化）"})
gaps_b = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
h.check("S4R3-B07 same subsequent-change entry (report VOID): "
        "ORIGINAL_ERROR restores the gap, FUTURE_REVOCATION preserves "
        "the pre-change lawful period",
        len(gaps_a) == 1 and gaps_b == [], f"a={gaps_a} b={gaps_b}")

# B08: with a credible actual-change basis (a CHANGE conclusion
# event of this contract at 2026-11-01), the stored FUTURE_REVOCATION
# effect is the FACT time, not the registration time; without such a
# basis a past caller date is still clamped (no backdating).
p, c, rep, fid = legit_setup("S4R3B08", link_mode="instance")
e = determine(c)
assert e["determination"] == "EXEMPT", e
chg = cevent(c, "CHANGE", "2026-11-01T01:00:00Z")
inv = invalidate(e["id"], "FUTURE_REVOCATION", reason="実変化",
                 effective_at="2026-11-01T01:00:00Z",
                 basis_ref=f"conclusion_event:{chg['id']}")
eff = inv_eff(inv)
gaps = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
h.check("S4R3-B08 credible actual-change basis: effective time is "
        "the fact time 2026-11-01, not the registration time; the "
        "period ending before it stays covered",
        eff is not None and eff.startswith("2026-11-01") and gaps == [],
        f"eff={eff} gaps={gaps}")
p, c, rep, fid = legit_setup("S4R3B08B", link_mode="instance")
e = determine(c)
inv = invalidate(e["id"], "FUTURE_REVOCATION", reason="根拠なし過去日",
                 effective_at="2026-01-01T00:00:00Z")
eff = inv_eff(inv)
h.check("S4R3-B08b past effective_at without a credible basis is "
        "not backdated (clamped to registration time)",
        eff is not None and eff >= "2026-11-30", f"eff={eff}")

# ================================================================ C (04)
# C01: unknown termination, no independent historical applicability
# evidence -> no presumed annual obligation (D-C-N07b preserved).
p, c = fresh("S4R3C01", start="2024-07-01", status="ENDED")
h.sql(f"UPDATE management_contracts SET end_date=NULL WHERE id={c}")
cevent(c, "INITIAL", "2024-07-01", precision="DATE")
rec = reconcile(c)
h.check("S4R3-C01 unknown termination without independent evidence: "
        "uncertainty explicit, no presumed annual gap",
        len(gaps_of(rec, c, "TERMINATION_DATE_UNCERTAIN")) == 1
        and gaps_of(rec, c, "REPORT_COVERAGE_GAP") == [],
        str(rec["gaps"]))

# C02: unknown termination, but a credible later fact (RENEWAL
# conclusion event 2026-08-15) proves the contract was in force when
# the annual periods matured -> the annual gaps stay visible as
# REPORT_COVERAGE_GAP (not via MISSING_CONCLUSION_INSTANCE).
p, c = fresh("S4R3C02", start="2024-07-01", status="ENDED")
h.sql(f"UPDATE management_contracts SET end_date=NULL WHERE id={c}")
cevent(c, "INITIAL", "2024-07-01", precision="DATE")
cevent(c, "RENEWAL", "2026-08-15", precision="DATE")
rec = reconcile(c)
cov = sorted((g["period_start"], g["period_end"])
             for g in gaps_of(rec, c, "REPORT_COVERAGE_GAP"))
h.check("S4R3-C02 unknown termination with independent historical "
        "applicability evidence: matured annual obligations visible",
        cov == [("2024-07-01", "2025-06-30"),
                ("2025-07-01", "2026-06-30")], str(cov))

h.finish()
