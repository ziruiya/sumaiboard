"""G1-04 Stage 4 R2 targeted rework suite (S4-R1-01..04 + S4-R1-05).

Verdict SUMAIBOARD-G1-04-STAGE4-SIGNOFF-20261209 section 8: the four
PARTIAL items COV03-M13/M14/M16 + COV04-M13, frozen counterexamples
S4R2-A01..A06, S4R2-B01..B10, S4R2-C01..C06. Product scope is
backend/domain_g104.py only; zero schema.
Stack binding via env (same pattern as the stage4 suites):
S4R2_BASE / S4R2_APP_CONTAINER / S4R2_MYSQL_CONTAINER /
S4R2_DEPLOYMENT_ID (own stack g104s4r2, app 19099 / mysql 14006,
faketime 2026-11-30).
"""
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.BASE = os.environ.get("S4R2_BASE", "http://127.0.0.1:19099")
h.APP_CONTAINER = os.environ.get("S4R2_APP_CONTAINER", "g104s4r2-app")
h.MYSQL_CONTAINER = os.environ.get("S4R2_MYSQL_CONTAINER", "g104s4r2-mysql")

_out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "printenv",
                       "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _out.stdout.strip() == os.environ.get(
    "S4R2_DEPLOYMENT_ID", "sumaiboard-g104s4r2"), _out.stdout
assert h.sql("SELECT DATABASE()") == h.DB_NAME
print("s4r2 environment guard OK")

exec1 = h.guest()    # executive
manager = h.demo(2)  # manager

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")
_, _, fin_ver_id = h.ensure_active_template(manager, exec1, "FINAL_REPORT")

EV_FILE_ID, _ = h.make_stored_file("s4r2-evidence")
EV_REF = f"stored_file:{EV_FILE_ID}"
FEE_PLAN_ID = int(h.sql("SELECT id FROM fee_plans ORDER BY id LIMIT 1"))

P_START, P_END = "2026-04-01", "2027-03-31"


def done_items(ref=None):
    return [{"item": f"item{i}", "status": "DONE",
             "evidence_ref": ref or EV_REF} for i in (1, 2, 3)]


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


def issue_report(cid, pid, ps, pe, items=None, completed_at=None,
                 doc_type="PERIODIC_REPORT", ver_id=None):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"{doc_type} ({ps}..{pe})",
        extra={"implementation_items": items if items is not None
               else done_items()})
    inst = h.create_and_issue_doc(
        manager, exec1, doc_type, ver_id or rep_ver_id, cid, pid,
        content_snapshot=snap, subject_refs={"period_start": ps,
                                             "period_end": pe})
    return _deliver_explain(inst, pid, completed_at)


def make_draft(cid, pid, ps, pe):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"PERIODIC_REPORT ({ps}..{pe})",
        extra={"implementation_items": done_items()})
    s, inst = manager.call("POST", f"{h.G104}/instances", {
        "document_type": "PERIODIC_REPORT",
        "template_version_id": rep_ver_id,
        "management_contract_id": cid,
        "recipient_party_id": pid,
        "business_root_key": f"PR-{uuid.uuid4().hex[:10]}",
        "content_snapshot": snap,
        "applicability_mode": "FULL",
        "subject_refs": {"period_start": ps, "period_end": pe},
    })
    assert s == 201, (s, inst)
    return inst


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


def link_file(file_id, cid):
    h.sql(
        "INSERT INTO file_links (tenant_id, file_id, entity_type, "
        "entity_id, link_role, visibility_class, linked_by, created_by, "
        "updated_by) VALUES (1, %d, 'MANAGEMENT_CONTRACT', %d, "
        "'EVIDENCE', 'INTERNAL', 4, 4, 4)" % (file_id, cid))


def insert_settlement(cid, month, status, code):
    h.sql(
        "INSERT INTO owner_settlements "
        "(tenant_id, settlement_code, management_contract_id, "
        " settlement_month, settlement_kind, cutoff_date, "
        " opening_available_balance, collected_income, management_fee, "
        " approved_expenses, adjustment_amount, payable_amount, "
        " closing_available_balance, outstanding_expense_balance, "
        " calculation_snapshot, status) "
        f"VALUES (1, '{code}', {cid}, '{month}', 'REGULAR', "
        f"'{month}', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}', '{status}')")
    return int(h.sql(
        f"SELECT id FROM owner_settlements WHERE settlement_code='{code}'"))


def cevent(cid, kind, fact_at, precision=None):
    payload = {"contract_id": cid, "event_kind": kind,
               "fact_at": fact_at, "source": "MANUAL"}
    if precision:
        payload["fact_precision"] = precision
    s, body = manager.call("POST", f"{h.G104}/conclusion-events", payload)
    assert s == 201, (s, body)
    return body


def determine(cid, basis="S4R2判定", corrects=None):
    payload = {"contract_id": cid, "basis_evidence": basis}
    if corrects is not None:
        payload["corrects_exemption_id"] = corrects
    s, body = exec1.call(
        "POST", f"{h.G104}/report-exemptions/determine", payload)
    assert s == 201, (s, body)
    return body


def invalidate(eid, kind, reason="S4R2失効", effective_at=None):
    payload = {"invalidation_reason": reason, "invalidation_kind": kind}
    if effective_at is not None:
        payload["effective_at"] = effective_at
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


def legit_exempt(tag, start="2025-11-01", completed="2026-10-15T01:00:00Z",
                 renewal="2026-11-01T00:00:00Z"):
    p, c = fresh(tag, start=start)
    cevent(c, "INITIAL", f"{start}T00:00:00Z")
    rep = issue_report(c, p, "2025-11-01", "2026-10-31",
                       completed_at=completed)
    ren = cevent(c, "RENEWAL", renewal)
    det = determine(c)
    return p, c, rep, ren, det


# ================================================================ A (R1-01)
# A01: ACTIVE file of the tenant but linked to ANOTHER contract must
# not prove this contract's implemented item.
p, c = fresh("S4R2A01")
p2, c2 = fresh("S4R2A01B")
f_other, _ = h.make_stored_file("s4r2-a01-other")
link_file(f_other, c2)
items = done_items()
items[0] = {"item": "item1", "status": "DONE",
            "evidence_ref": f"stored_file:{f_other}"}
r = issue_report(c, p, P_START, P_END, items=items)
# S4R3 fixture correction (proposition unchanged): the shared harness
# now auto-associates cited files with the citing instance; A01's
# proposition is a file whose ONLY association is the foreign
# contract, so the harness-added link to this instance is removed
# again before validation.
h.sql(f"DELETE FROM file_links WHERE file_id={f_other} "
      f"AND entity_type='DOCUMENT_INSTANCE' AND entity_id={r['id']}")
rv = valid(r["id"])
h.check("S4R2-A01 tenant ACTIVE file linked to another contract does "
        "not prove this contract's item (COV03-M13)",
        rv["valid"] is False, str(rv))

# A02: same-contract DRAFT / APPROVED settlement is not a determined
# money fact and must not prove management.money.
for st in ("DRAFT", "APPROVED"):
    p, c = fresh(f"S4R2A02{st[:2]}")
    # A FINALIZED in-period settlement makes management.money a
    # required (derived) item; the item's own proof points at the
    # non-determined settlement instead.
    insert_settlement(c, "2026-06-01", "FINALIZED", f"S4R2-A02-{st}-DER")
    sid = insert_settlement(c, "2026-05-01", st, f"S4R2-A02-{st}")
    items = done_items()
    items.append({"item": "management.money", "status": "IMPLEMENTED",
                  "evidence_ref": f"settlement:{sid}"})
    r = issue_report(c, p, P_START, P_END, items=items)
    rv = valid(r["id"])
    h.check(f"S4R2-A02 {st} settlement does not prove management.money "
            "(M23 parity)", rv["valid"] is False, str(rv))

# A03: same-contract FINALIZED settlement of a WRONG period, and a
# same-contract document of a disjoint period, prove nothing here.
p, c = fresh("S4R2A03")
insert_settlement(c, "2026-06-01", "FINALIZED", "S4R2-A03-DER")
sid = insert_settlement(c, "2025-05-01", "FINALIZED", "S4R2-A03-STL")
items = done_items()
items.append({"item": "management.money", "status": "IMPLEMENTED",
              "evidence_ref": f"settlement:{sid}"})
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4R2-A03a FINALIZED settlement outside the report period "
        "does not prove this period's money item",
        rv["valid"] is False, str(rv))

p, c = fresh("S4R2A03B")
old = issue_report(c, p, "2024-04-01", "2025-03-31")
items = done_items()
items[0] = {"item": "item1", "status": "DONE",
            "evidence_ref": f"document_instance:{old['id']}"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4R2-A03b document_instance of a disjoint period does not "
        "prove this report's item", rv["valid"] is False, str(rv))

# A04: the contract ID itself never proves NOT_APPLICABLE.
p, c = fresh("S4R2A04")
items = done_items()
items[0] = {"item": "item1", "status": "NOT_APPLICABLE",
            "basis": f"contract:{c}"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4R2-A04 contract ID alone does not prove NOT_APPLICABLE",
        rv["valid"] is False, str(rv))

# A05: NA contradicting a derived fact is rejected even with a real,
# contract-linked source.
p, c = fresh("S4R2A05")
f_own, _ = h.make_stored_file("s4r2-a05-own")
link_file(f_own, c)
insert_settlement(c, "2026-05-01", "FINALIZED", "S4R2-A05-STL")
items = done_items(ref=f"stored_file:{f_own}")
items.append({"item": "management.money", "status": "NOT_APPLICABLE",
              "basis": f"stored_file:{f_own}"})
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4R2-A05 NA contradicting the derived money fact is rejected "
        "even with a genuine linked source",
        rv["valid"] is False
        and any("management.money" in x for x in rv["reasons"]), str(rv))

# A06: legitimate same-contract, same-item, same-period proof passes:
# linked file for generic items, FINALIZED in-period settlement for
# the money item, linked file as NA basis for a non-derived item.
p, c = fresh("S4R2A06")
f_own, _ = h.make_stored_file("s4r2-a06-own")
link_file(f_own, c)
sid = insert_settlement(c, "2026-05-01", "FINALIZED", "S4R2-A06-STL")
items = [
    {"item": "item1", "status": "DONE",
     "evidence_ref": f"stored_file:{f_own}"},
    {"item": "item2", "status": "DONE",
     "evidence_ref": f"stored_file:{f_own}"},
    {"item": "item3", "status": "NOT_APPLICABLE",
     "basis": f"stored_file:{f_own}"},
    {"item": "management.money", "status": "IMPLEMENTED",
     "evidence_ref": f"settlement:{sid}"},
]
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4R2-A06 legitimate contract/item/period-bound proof passes "
        "(linked file, FINALIZED in-period settlement, NA basis)",
        rv["valid"] is True, str(rv))

# ================================================================ B (R1-02)
# B01: at renewal the money source was only DRAFT; it is FINALIZED
# after the renewal. The post-renewal confirmation must not create
# renewal-time eligibility. Control: confirmation back-registered to
# before the renewal does create it.
p, c = fresh("S4R2B01", start="2025-11-01")
cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
sid = insert_settlement(c, "2026-05-01", "DRAFT", "S4R2-B01-STL")
items = done_items()
items.append({"item": "management.money", "status": "IMPLEMENTED",
              "evidence_ref": f"settlement:{sid}"})
issue_report(c, p, "2025-11-01", "2026-10-31", items=items,
             completed_at="2026-10-15T01:00:00Z")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
h.sql(f"UPDATE owner_settlements SET status='FINALIZED', "
      f"updated_at='2026-11-20 00:00:00' WHERE id={sid}")
det = determine(c)
h.check("S4R2-B01 source confirmed only after renewal does not "
        "retroactively create renewal-time eligibility (COV03-M14)",
        det["determination"] == "NOT_EXEMPT", str(det))

p, c = fresh("S4R2B01C", start="2025-11-01")
cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
sid = insert_settlement(c, "2026-05-01", "FINALIZED", "S4R2-B01C-STL")
h.sql(f"UPDATE owner_settlements SET updated_at='2026-10-01 00:00:00' "
      f"WHERE id={sid}")
items = done_items()
items.append({"item": "management.money", "status": "IMPLEMENTED",
              "evidence_ref": f"settlement:{sid}"})
issue_report(c, p, "2025-11-01", "2026-10-31", items=items,
             completed_at="2026-10-15T01:00:00Z")
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c)
h.check("S4R2-B01 control: source already FINALIZED before renewal "
        "keeps eligibility (EXEMPT)",
        det["determination"] == "EXEMPT", str(det))

# B02: a draft for the NEXT period created after the renewal must not
# negate the already-established exemption.
p, c, rep, ren, det = legit_exempt("S4R2B02")
assert det["determination"] == "EXEMPT", det
make_draft(c, p, "2026-11-01", "2027-10-31")
det2 = determine(c)
h.check("S4R2-B02 unrelated next-period draft created after renewal "
        "does not negate established eligibility",
        det2["determination"] == "EXEMPT", str(det2))

# B03: a draft that genuinely existed (unissued) at the renewal and
# was only issued afterwards must still block renewal-time
# eligibility, even though it is no longer pending now.
p, c, rep, ren, det0 = legit_exempt("S4R2B03")
assert det0["determination"] == "EXEMPT", det0
draft = make_draft(c, p, "2026-11-01", "2027-10-31")
h.sql(f"UPDATE document_instances SET created_at='2026-10-20 00:00:00' "
      f"WHERE id={draft['id']}")
s2, _ = exec1.call("POST", f"{h.G104}/instances/{draft['id']}/second-confirm", {})
assert s2 == 200, s2
s3, iss = manager.call("POST", f"{h.G104}/instances/{draft['id']}/issue", {})
assert s3 == 200, (s3, iss)
det = determine(c)
h.check("S4R2-B03 report pending at renewal but completed afterwards "
        "still blocks renewal-time eligibility (not erased by cure)",
        det["determination"] == "NOT_EXEMPT", str(det))

# B04: Q1-B semantics preserved: DATETIME legit exempt, DATE same-day
# unprovable -> NOT_EXEMPT, DATE with completion the day before ->
# EXEMPT.
p, c, rep, ren, det = legit_exempt("S4R2B04A")
h.check("S4R2-B04a Q1-B DATETIME legit renewal exemption preserved",
        det["determination"] == "EXEMPT", str(det))
p, c = fresh("S4R2B04B", start="2025-11-30")
cevent(c, "RENEWAL", "2026-11-30", precision="DATE")
issue_report(c, p, "2025-11-30", "2026-11-29")
det = determine(c)
h.check("S4R2-B04b Q1-B DATE same-day order unprovable -> NOT_EXEMPT "
        "preserved", det["determination"] == "NOT_EXEMPT", str(det))
p, c = fresh("S4R2B04C", start="2025-11-01")
issue_report(c, p, "2025-11-01", "2026-10-31",
             completed_at="2026-10-15T01:00:00Z")
cevent(c, "RENEWAL", "2026-11-01", precision="DATE")
det = determine(c)
h.check("S4R2-B04c Q1-B DATE renewal with completion before the day "
        "-> EXEMPT preserved", det["determination"] == "EXEMPT", str(det))

# ================================================================ B (R1-03)
# B05: a NOT_EXEMPT correction supersedes the original EXEMPT; the
# original row is retained and the corrected obligation is not
# swallowed by the old determination.
p, c, rep, ren, det = legit_exempt("S4R2B05")
assert det["determination"] == "EXEMPT", det
blocker = make_draft(c, p, "2026-11-01", "2027-10-31")
h.sql(f"UPDATE document_instances SET created_at='2026-10-20 00:00:00' "
      f"WHERE id={blocker['id']}")
det2 = determine(c, basis="更正判定", corrects=det["id"])
h.sql(f"DELETE FROM document_instances WHERE id={blocker['id']}")
s, _ = exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
                  {"void_reason": "更正に伴う原報告無効"})
assert s == 200, s
gaps = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
_, rows = manager.call("GET", f"{h.G104}/report-exemptions?contract_id={c}")
orig = [r for r in rows if r["id"] == det["id"]]
h.check("S4R2-B05 NOT_EXEMPT correction supersedes the original "
        "EXEMPT: obligation restored, original row retained",
        det2["determination"] == "NOT_EXEMPT"
        and len(gaps) == 1 and gaps[0]["period_start"] == "2025-11-01"
        and len(orig) == 1 and orig[0]["determination"] == "EXEMPT",
        f"det2={det2['determination']} gaps={gaps} orig={orig}")

# B06: ORIGINAL_ERROR restores the truly affected historical
# obligation (invalidation recorded; once the erroneous basis report
# is voided the historical gap returns).
p, c, rep, ren, det = legit_exempt("S4R2B06")
inv = invalidate(det["id"], "ORIGINAL_ERROR", reason="原始錯誤")
exec1.call("POST", f"{h.G104}/instances/{rep['id']}/void",
           {"void_reason": "原始錯誤の確定"})
gaps = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
h.check("S4R2-B06 ORIGINAL_ERROR restores the affected historical "
        "obligation", len(gaps) == 1
        and gaps[0]["period_start"] == "2025-11-01", str(gaps))

# B07: FUTURE_REVOCATION does not disturb the pre-change lawful
# effect; a caller-supplied past effective_at is not retroactive.
p, c, rep, ren, det = legit_exempt("S4R2B07")
inv = invalidate(det["id"], "FUTURE_REVOCATION", reason="将来条件変化",
                 effective_at="2026-01-01T00:00:00Z")
eff = inv_eff(inv)
gaps = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
h.check("S4R2-B07 FUTURE_REVOCATION with a past caller effective_at "
        "is not retroactive: stored effect is not in the past and the "
        "lawful period stays gap-free",
        eff is not None and eff >= "2026-11-30" and gaps == [],
        f"eff={eff} gaps={gaps}")

# B08: EXPIRY_NATURAL effective time is system-derived from the real
# applicable period; the caller can neither advance nor delay it.
for caller_eff in ("2020-01-01T00:00:00Z", "2027-06-01T00:00:00Z"):
    p, c, rep, ren, det = legit_exempt(f"S4R2B08{caller_eff[:4]}")
    inv = invalidate(det["id"], "EXPIRY_NATURAL", reason="自然到期",
                     effective_at=caller_eff)
    eff = inv_eff(inv)
    h.check(f"S4R2-B08 EXPIRY_NATURAL ignores caller effective_at "
            f"{caller_eff}: derived 2026-11-01 stands",
            eff == "2026-11-01", f"eff={eff}")

# B09: re-judgment distinguishes original error (report VOID restores
# the obligation) from a later change (FUTURE_REVOCATION with a
# future effect leaves the pre-change period intact).
p, c, rep, ren, det = legit_exempt("S4R2B09A")
inv = invalidate(det["id"], "FUTURE_REVOCATION", reason="後続変化",
                 effective_at="2027-01-01T00:00:00Z")
gaps_a = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
p2, c2, rep2, ren2, det2 = legit_exempt("S4R2B09B")
exec1.call("POST", f"{h.G104}/instances/{rep2['id']}/void",
           {"void_reason": "報告VOID（原始錯誤）"})
gaps_b = gaps_of(reconcile(c2), c2, "REPORT_COVERAGE_GAP")
h.check("S4R2-B09 later change preserves pre-change effect while an "
        "original-error VOID restores the obligation",
        gaps_a == [] and len(gaps_b) == 1, f"a={gaps_a} b={gaps_b}")

# B10: repeated re-determination is idempotent; the original
# determination and history are preserved.
p, c, rep, ren, det = legit_exempt("S4R2B10")
det_b = determine(c)
g1 = reconcile(c)
g2 = reconcile(c)
_, rows = manager.call("GET", f"{h.G104}/report-exemptions?contract_id={c}")
orig = [r for r in rows if r["id"] == det["id"]]
h.check("S4R2-B10 repeated re-determination is idempotent and the "
        "original determination/history are preserved",
        det_b["determination"] == "EXEMPT"
        and g1["gaps"] == g2["gaps"]
        and len(orig) == 1 and orig[0]["determination"] == "EXEMPT"
        and orig[0]["invalidated_at"] is None,
        f"det_b={det_b['determination']} orig={orig}")

# ================================================================ C (R1-04)
# C01: leap-day start enters annual reconciliation on the real
# report_periods boundary (P1 ends 2025-02-27).
p, c = fresh("S4R2C01", start="2024-02-29")
cevent(c, "INITIAL", "2024-02-29", precision="DATE")
rec = reconcile(c)
cov = sorted((g["period_start"], g["period_end"])
             for g in gaps_of(rec, c, "REPORT_COVERAGE_GAP"))
h.check("S4R2-C01 leap-start contract is reconciled on the "
        "report_periods anniversary boundary",
        cov == [("2024-02-29", "2025-02-27"),
                ("2025-02-28", "2026-02-27")], str(cov))

# C02: month-end anniversary positive cases (M24) preserved.
p, c = fresh("S4R2C02", start="2025-01-31")
cevent(c, "INITIAL", "2025-01-31", precision="DATE")
rec = reconcile(c)
cov = sorted((g["period_start"], g["period_end"])
             for g in gaps_of(rec, c, "REPORT_COVERAGE_GAP"))
_, per = manager.call(
    "GET", f"{h.G104}/reports/periods?start_date=2025-01-31&count=1")
h.check("S4R2-C02 month-end anniversary case preserved (M24): "
        "P1 2025-01-31..2026-01-30 due, periods endpoint agrees",
        cov == [("2025-01-31", "2026-01-30")]
        and [(x["period_start"], x["period_end"]) for x in per["periods"]]
        == cov, f"cov={cov} per={per}")

# C03: an over-long FINAL_REPORT (> single max period) must not
# discharge the final-report obligation.
p, c = fresh("S4R2C03", start="2024-07-01", status="ENDED",
             end="2025-06-30")
cevent(c, "INITIAL", "2024-07-01", precision="DATE")
issue_report(c, p, "2024-07-01", "2025-07-31", doc_type="FINAL_REPORT",
             ver_id=fin_ver_id)
rec = reconcile(c)
h.check("S4R2-C03 over-long FINAL_REPORT does not discharge the "
        "final-report obligation (M24 max-period parity)",
        len(gaps_of(rec, c, "MISSING_FINAL_REPORT")) == 1, str(rec["gaps"]))

# C04: a lawful FINAL_REPORT covering anniversary start..termination
# date discharges the obligation.
p, c = fresh("S4R2C04", start="2024-07-01", status="ENDED",
             end="2025-06-30")
cevent(c, "INITIAL", "2024-07-01", precision="DATE")
issue_report(c, p, "2024-07-01", "2025-06-30", doc_type="FINAL_REPORT",
             ver_id=fin_ver_id)
rec = reconcile(c)
h.check("S4R2-C04 lawful FINAL_REPORT covering start..termination "
        "discharges the final-report obligation",
        gaps_of(rec, c, "MISSING_FINAL_REPORT") == [], str(rec["gaps"]))

# C05: ENDED without a termination date: the uncertainty is explicit
# and independently provable historical duties are not swallowed.
p, c = fresh("S4R2C05", start="2024-07-01", status="ENDED")
h.sql(f"UPDATE management_contracts SET end_date=NULL WHERE id={c}")
cevent(c, "INITIAL", "2024-07-01", precision="DATE")
rec = reconcile(c)
h.check("S4R2-C05 ENDED without termination date: uncertainty is "
        "explicit and the historical conclusion duty remains visible",
        len(gaps_of(rec, c, "TERMINATION_DATE_UNCERTAIN")) == 1
        and len(gaps_of(rec, c, "MISSING_CONCLUSION_INSTANCE")) == 1,
        str(rec["gaps"]))

# C06: ENDED with a future end_date is an explicit state/fact
# contradiction, not silently treated as a normal ACTIVE contract.
p, c = fresh("S4R2C06", start="2026-01-01", status="ENDED",
             end="2027-06-30")
cevent(c, "INITIAL", "2026-01-01", precision="DATE")
rec = reconcile(c)
h.check("S4R2-C06 ENDED with a future termination date is flagged "
        "as a contradiction and no final obligation is fabricated",
        len(gaps_of(rec, c, "TERMINATION_DATE_CONTRADICTION")) == 1
        and gaps_of(rec, c, "MISSING_FINAL_REPORT") == [],
        str(rec["gaps"]))

# ============================================================ INT (R1-05)
# INT-R2-01: untrusted evidence -> report Invalid -> no exemption ->
# reconciliation keeps the gap (A->B->C chain).
p, c = fresh("S4R2INT1", start="2025-11-01")
cevent(c, "INITIAL", "2025-11-01T00:00:00Z")
insert_settlement(c, "2026-06-01", "FINALIZED", "S4R2-INT1-DER")
sid = insert_settlement(c, "2026-05-01", "DRAFT", "S4R2-INT1-STL")
items = done_items()
items.append({"item": "management.money", "status": "IMPLEMENTED",
              "evidence_ref": f"settlement:{sid}"})
rep = issue_report(c, p, "2025-11-01", "2026-10-31", items=items,
                   completed_at="2026-10-15T01:00:00Z")
rv = valid(rep["id"])
cevent(c, "RENEWAL", "2026-11-01T00:00:00Z")
det = determine(c)
gaps = gaps_of(reconcile(c), c, "REPORT_COVERAGE_GAP")
h.check("S4R2-INT1 untrusted (DRAFT-settlement) evidence chain: "
        "report Invalid, no exemption, gap kept",
        rv["valid"] is False and det["determination"] == "NOT_EXEMPT"
        and len(gaps) == 1, f"rv={rv} det={det['determination']} gaps={gaps}")

# INT-R2-02..04 are exercised by B05 (correction supersession),
# B09 (original error vs later change) and C03/C04 (final-report
# M24 parity) above; they are cross-referenced in verify-s4r2.md.

h.finish()
