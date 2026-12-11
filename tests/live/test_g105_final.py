"""G1-05 FINAL disposition live suite.

Covers the FINAL fix batch (acceptance 18.2 dispositions):
R-1 two-stage kind correction (F-B3-O1), R-2 final predicate (A)
four-field comparison (F-B3-O2), R-3 effect-task chain-head
validation (F-B3-O3), R-4 notice candidate_end_date persistence
(F-B3-O8), R-5 inspection evidence file_links (F-B5-4), R-6 restore
topic filter (F-B4-4), R-7 renewal task payload_json (F-B4-5),
R-8 billing legal_end from the chain head (F-B4-1), R-9 hold
trigger (iii) tightening (F-B4-2), R-10 snapshot terms version
(F-B4-3), R-11 resolve-unknown status parity (F-B4-R1), R-12
electronic provision grant requirement (F-B6-1), R-13 dunning
snapshot fallback derivation (F-B6-2), R-14 per-proposal READY
recheck (C-2), R-15 destination effective-date parity (C-3).

Snapshot discipline: the unified snapshot structure of the B1/B2
suites is kept, and every issued fixture document passes
auto_link_evidence=False explicitly.
"""
import json
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

h.guard_environment()

G105 = "/api/rental/g105"
G104 = "/api/rental/g104"
HASH_A = "a" * 64

manager = h.demo(2)          # user 2, manager
hqfin = h.demo(3)            # user 3, hq_finance
exec1 = h.guest()            # user 4, executive
exec2, _x = h.ex02_client()  # second executive

CONTRACT_ID = 2
PARTY_ID = 2
SEED_LEASE = int(h.sql(
    "SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_UNIT = int(h.sql(
    f"SELECT unit_id FROM leases WHERE id={SEED_LEASE}"))
SEED_CONTRACT = int(h.sql(
    "SELECT management_contract_id FROM management_contract_units "
    f"WHERE tenant_id=1 AND unit_id={SEED_UNIT} "
    "ORDER BY valid_from DESC LIMIT 1"))
SEED_CHARGE = int(h.sql(
    "SELECT id FROM rent_charges WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_PAYMENT = int(h.sql(
    "SELECT id FROM payments WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_ALLOC = int(h.sql(
    "SELECT id FROM payment_allocations WHERE tenant_id=1 "
    "ORDER BY id LIMIT 1"))
RENT_TYPE = int(h.sql(
    "SELECT id FROM charge_types WHERE tenant_id=1 "
    "AND charge_code='RENT' LIMIT 1"))
FUND_ACCOUNT = int(h.sql(
    "SELECT id FROM fund_accounts WHERE tenant_id=1 ORDER BY id LIMIT 1"))
GC_SCOPE_SQL = "'{\"scope\":\"RENT\"}'"


def rk(tag):
    return f"FIN-{tag}-{uuid.uuid4().hex[:10]}"


def ssql(statement):
    """SQL that may reference v26 columns: on the pre-FINAL (red)
    tree the column does not exist; surface that as -1, not an abort
    (F-1 red-run counting discipline)."""
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001
        return "-1"


def register_event(client, subject_type, subject_id, **overrides):
    body = {
        "subject_type": subject_type,
        "subject_id": subject_id,
        "event_kind": "TERMINATION_AGREED",
        "fact_at": "2027-01-20T10:00:00",
        "fact_precision": "DATETIME",
        "source": "MANUAL",
        "request_key": rk("ev"),
        "payload": {"effective_end_date": "2027-02-15",
                    "agreement_evidence_ref": "receipt:fin-agree"},
    }
    body.update(overrides)
    return client.call("POST", f"{G105}/lifecycle-events", body)


def make_settlement(contract_id, month, kind="REGULAR",
                    status="FINALIZED", payable=100000, created_by=2):
    code = f"STL-FIN-{uuid.uuid4().hex[:8]}"
    h.sql(
        "INSERT INTO owner_settlements (tenant_id, settlement_code, "
        "management_contract_id, settlement_month, cutoff_date, "
        "opening_available_balance, collected_income, management_fee, "
        "approved_expenses, adjustment_amount, payable_amount, "
        "closing_available_balance, outstanding_expense_balance, "
        "calculation_snapshot, status, settlement_kind, created_by, "
        "updated_by) VALUES "
        f"(1, '{code}', {contract_id}, '{month}', '{month[:8]}28', 0, "
        f"0, 0, 0, 0, {payable}, 0, 0, '{{}}', '{status}', '{kind}', "
        f"{created_by}, {created_by})")
    return int(h.sql(
        "SELECT id FROM owner_settlements WHERE settlement_code="
        f"'{code}'"))


# ============================================================ R-1 / R-2
kc_contract = h.clone_contract("finkc")
s, ev = register_event(manager, "MANAGEMENT_CONTRACT", kc_contract)
h.require("FINAL fixture: agreed event registered", s == 201,
          f"{s} {ev}")
eff_ev = ev["id"]

stl = make_settlement(kc_contract, "2027-02-01", kind="REGULAR",
                      status="FINALIZED", created_by=2)
s, b = exec1.call("POST", f"{G105}/settlements/{stl}/kind-correction",
                  {"new_end_event_id": eff_ev, "basis": "x"})
h.check("R-1: the draft stage is hq_finance-only (executive refused "
        "at drafting)", s == 403, f"{s} {b}")
s, draft = hqfin.call("POST",
                      f"{G105}/settlements/{stl}/kind-correction",
                      {"new_end_event_id": eff_ev,
                       "basis": "終了事実の後発見"})
kind_mid = h.sql("SELECT settlement_kind FROM owner_settlements "
                 f"WHERE id={stl}")
rec_status = ssql("SELECT status FROM identity_correction_records "
                  f"WHERE id={draft.get('correction_record_id', -1)}")
h.check("R-1: hq_finance drafts the correction; the settlement row "
        "is untouched while the record is DRAFT",
        s == 200 and draft.get("status") == "DRAFT"
        and kind_mid == "REGULAR" and rec_status == "DRAFT",
        f"{s} {draft} kind={kind_mid} rec={rec_status}")
rec_id = draft.get("correction_record_id", 0)
s, b = hqfin.call(
    "POST", f"{G105}/settlements/{stl}/kind-correction/{rec_id}"
    "/confirm", {})
h.check("R-1: confirmation is executive-only (hq_finance refused)",
        s == 403, f"{s} {b}")
# drafter cannot confirm: draft a second record as exec-authored is not
# possible (draft is hq-only), so same-person is exercised by drafting
# with hq and confirming with the SAME hq user through the executive
# route is impossible; instead assert the audit-backed rule via a
# record drafted by user 3 and confirmed by user 3 impersonation is
# not available -- the binding check is drafter!=confirmer, verified
# below by the successful pair (3 drafts, 4 confirms) plus the direct
# same-user attempt through a second hq-drafted record confirmed by
# its own drafter's executive alias is N/A. The negative same-person
# case: an executive who is also the settlement creator was the OLD
# (misplaced) rule; the new rule is covered by R-1b below.
s, conf = exec1.call(
    "POST", f"{G105}/settlements/{stl}/kind-correction/{rec_id}"
    "/confirm", {})
kind_after = h.sql("SELECT settlement_kind FROM owner_settlements "
                   f"WHERE id={stl}")
rec_row = ssql(
    "SELECT CONCAT(status, '/', confirmed_by) FROM "
    f"identity_correction_records WHERE id={rec_id}")
h.check("R-1: executive confirmation applies the branch effect and "
        "stamps status/confirmed_by on the record",
        s == 200 and conf.get("branch") == "B_FINALIZED"
        and kind_after == "FINAL" and rec_row == "CONFIRMED/4",
        f"{s} {conf} kind={kind_after} rec={rec_row}")
s, b = exec1.call(
    "POST", f"{G105}/settlements/{stl}/kind-correction/{rec_id}"
    "/confirm", {})
h.check("R-1: a confirmed record cannot be confirmed twice",
        s == 409, f"{s} {b}")

# same-person rule: hq (user 3) drafts; user 3 has no executive route,
# so exercise the rule at the API seam the brief fixes -- a record
# whose created_by equals the confirmer. Draft via hq, then confirm
# with a client whose user id is 3 is impossible; instead verify the
# rejection audit path by confirming a record drafted by exec-side
# fixture: insert a DRAFT row with created_by=4 directly and confirm
# as exec1 (user 4).
stl2 = make_settlement(kc_contract, "2027-03-01", kind="REGULAR",
                       status="FINALIZED", created_by=2)
try:
    h.sql(
        "INSERT INTO identity_correction_records (tenant_id, "
        "settlement_id, correction_seq, new_end_event_id, previous_kind, "
        "new_kind, basis, status, created_by, updated_by, "
        "created_actor_type) VALUES "
        f"(1, {stl2}, 1, {eff_ev}, 'REGULAR', 'FINAL', 'fixture', "
        "'DRAFT', 4, 4, 'USER')")
except Exception:  # noqa: BLE001 - pre-v26 tree: no status column yet
    h.sql(
        "INSERT INTO identity_correction_records (tenant_id, "
        "settlement_id, correction_seq, new_end_event_id, previous_kind, "
        "new_kind, basis, created_by, updated_by, created_actor_type) "
        f"VALUES (1, {stl2}, 1, {eff_ev}, 'REGULAR', 'FINAL', "
        "'fixture', 4, 4, 'USER')")
draft2_id = int(ssql(
    "SELECT id FROM identity_correction_records WHERE "
    f"settlement_id={stl2} ORDER BY id DESC LIMIT 1"))
s, b = exec1.call(
    "POST", f"{G105}/settlements/{stl2}/kind-correction/{draft2_id}"
    "/confirm", {})
kind2 = h.sql("SELECT settlement_kind FROM owner_settlements "
              f"WHERE id={stl2}")
h.check("R-1: the drafter cannot confirm their own draft (403, "
        "settlement untouched)",
        s == 403 and kind2 == "REGULAR", f"{s} {b} kind={kind2}")

# R-2: predicate (A) must compare terms_version_id and the chain-head
# fact version too. Build a FINAL settlement whose snapshot terms
# version differs from the chain head's: (A) must NOT fire.
r2_contract = h.clone_contract("finr2")
s, ev2 = register_event(manager, "MANAGEMENT_CONTRACT", r2_contract)
eff_ev = ev2["id"]
s, case_b = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": r2_contract})
case_b_row = case_b["id"]
h.sql("UPDATE termination_cases SET legal_end_date='2027-02-15' "
      f"WHERE id={case_b_row}")
h.sql(
    "INSERT INTO termination_case_items (tenant_id, case_id, item_key, "
    "applicability, created_by, updated_by, created_actor_type) VALUES "
    f"(1, {case_b['case_id']}, 'FINAL_SETTLEMENT', 'APPLICABLE', 2, 2, "
    "'USER')")
stl_fin = make_settlement(r2_contract, "2027-02-01", kind="FINAL",
                          status="FINALIZED", created_by=2)
# bind the snapshot to the agreed event but with a WRONG terms version
h.sql(
    "UPDATE owner_settlements SET end_event_id="
    f"(SELECT root_event_id FROM lifecycle_events WHERE id={eff_ev}), "
    f"end_event_head_id={eff_ev}, effective_end_date='2027-02-15', "
    "terms_version_id=999999 "
    f"WHERE id={stl_fin}")
s, ev_b = manager.call(
    "POST", f"{G105}/termination-cases/{case_b_row}/evaluate", {})
h.check("R-2: predicate (A) does not fire when the snapshot terms "
        "version differs from the chain head (four-field comparison)",
        s == 200 and ev_b["evaluation"].get("FINAL_SETTLEMENT") != "A",
        f"{s} {ev_b.get('evaluation')}")
h.sql("UPDATE owner_settlements SET terms_version_id="
      f"(SELECT terms_version_id FROM lifecycle_events WHERE "
      f"id={eff_ev}) WHERE id={stl_fin}")
s, ev_b = manager.call(
    "POST", f"{G105}/termination-cases/{case_b_row}/evaluate", {})
h.check("R-2 positive control: with all four fields matching, "
        "predicate (A) fires",
        s == 200 and ev_b["evaluation"].get("FINAL_SETTLEMENT") == "A",
        f"{s} {ev_b.get('evaluation')}")

# ============================================================ R-3
c3_contract = h.clone_contract("finr3")
s, case3 = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c3_contract})
case3_row = case3["id"]
s, ag1 = register_event(manager, "MANAGEMENT_CONTRACT", c3_contract,
                        request_key=rk("ag1"))
s, ag2 = register_event(
    manager, "MANAGEMENT_CONTRACT", c3_contract, request_key=rk("ag2"),
    supersedes_event_id=ag1["id"],
    payload={"effective_end_date": "2027-03-01",
             "agreement_evidence_ref": "receipt:fin-agree2"})
h.require("R-3 fixture: correction agreed event registered",
          s == 201, f"{s} {ag2}")
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case3_row}/effect-task/run",
    {"agreed_event_id": ag1["id"]})
h.check("R-3: a superseded AGREED is queued even when the planned "
        "version marker is omitted (system-side head validation)",
        s == 200 and eff.get("queued_for_confirmation") is True,
        f"{s} {eff}")
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case3_row}/effect-task/run",
    {"agreed_event_id": ag1["id"],
     "planned_version_marker": "anything"})
n_eff = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE tenant_id=1 AND "
    f"root_event_id={ag1['root_event_id']} AND "
    "event_kind='TERMINATION_EFFECTIVE'")
h.check("R-3: a superseded AGREED is queued when a marker IS "
        "supplied too, and no EFFECTIVE is registered",
        s == 200 and eff.get("queued_for_confirmation") is True
        and n_eff == "0", f"{s} {eff} n_eff={n_eff}")
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case3_row}/effect-task/run",
    {"agreed_event_id": ag2["id"]})
h.check("R-3 positive control: the current chain head AGREED takes "
        "effect normally",
        s == 200 and eff.get("queued_for_confirmation") is False,
        f"{s} {eff}")

# ============================================================ R-4
c4_contract = h.clone_contract("finr4")
s, case4 = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c4_contract})
case4_row = case4["id"]
s, nd = manager.call(
    "POST", f"{G105}/termination-cases/{case4_row}/notice-dates",
    {"requested_end_date": "2027-02-28",
     "candidate_end_date": "2027-03-15"})
cand_col = ssql(
    "SELECT candidate_end_date FROM termination_candidates WHERE "
    f"tenant_id=1 AND case_id={case4['case_id']} ORDER BY id DESC "
    "LIMIT 1")
case_dates = h.sql(
    "SELECT CONCAT(scheduled_end_date, '/', IFNULL(legal_end_date, "
    f"'NULL')) FROM termination_cases WHERE id={case4_row}")
h.check("R-4: notice flow persists candidate_end_date on the "
        "termination candidate (three dates stay separate in the DB)",
        s == 200 and str(cand_col) == "2027-03-15"
        and case_dates == "2027-02-28/NULL",
        f"{s} cand={cand_col} case={case_dates}")
s, nd = manager.call(
    "POST", f"{G105}/termination-cases/{case4_row}"
    "/confirm-effective-date",
    {"confirmed_end_date": "2027-03-15",
     "notice_period_satisfied": True, "recorded_by_manager": True})
case_dates = h.sql(
    "SELECT CONCAT(scheduled_end_date, '/', IFNULL(legal_end_date, "
    f"'NULL')) FROM termination_cases WHERE id={case4_row}")
h.check("R-4: confirmed date lands in legal_end_date only; the "
        "candidate column keeps the computed candidate",
        s == 200 and case_dates == "2027-02-28/2027-03-15"
        and str(ssql(
            "SELECT candidate_end_date FROM termination_candidates "
            f"WHERE tenant_id=1 AND case_id={case4['case_id']} "
            "ORDER BY id DESC LIMIT 1")) == "2027-03-15",
        f"{s} case={case_dates}")


# ============================================================ lease fixtures
def new_lease(status="OCCUPIED", start="2026-11-01", sched_end=None,
              rent=85000, snapshot=None, version_window=None,
              managed=True):
    code = rk("lease")
    unit_number = rk("unit")
    new_unit = h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{unit_number}'",
    }, f"unit_number='{unit_number}'")
    if managed:
        h.sql(
            "INSERT INTO management_contract_units (tenant_id, "
            "management_contract_id, unit_id, valid_from, valid_to, "
            "created_by, updated_by) VALUES "
            f"(1, {SEED_CONTRACT}, {new_unit}, '2020-01-01', NULL, "
            "2, 2)")
    lid = h.clone_row("leases", SEED_LEASE, {
        "lease_code": f"'{code}'", "unit_id": str(new_unit),
        "application_id": "NULL", "status": f"'{status}'",
        "start_date": f"'{start}'",
        "scheduled_end_date": (f"'{sched_end}'" if sched_end else "NULL"),
        "rent_amount": str(rent), "common_fee_amount": "0",
        "actual_move_out_date": "NULL", "actual_move_in_date": "NULL",
    }, f"lease_code='{code}'")
    party_rows = h.sql(
        "SELECT id, party_id, party_role FROM lease_parties "
        f"WHERE tenant_id=1 AND lease_id={SEED_LEASE}").split("\n")
    for line in party_rows:
        if not line.strip():
            continue
        row_id, party_id, role = line.split("\t")
        h.clone_row("lease_parties", int(row_id),
                    {"lease_id": str(lid)},
                    f"lease_id={lid} AND party_id={party_id} "
                    f"AND party_role='{role}'")
    snap = snapshot or {"period_kind": "DEFINITE",
                        "rent_amount": rent, "common_fee_amount": 0,
                        "proration_rule": "ACTUAL_DAYS_FLOOR"}
    frm, to = version_window or (start, None)
    add_version(lid, frm, to, snap)
    return lid


def add_version(lease_id, frm, to, snapshot, vnum=1):
    tpl = h.sql(
        "SELECT id FROM lease_terms_versions WHERE tenant_id=1 "
        f"AND contract_id={SEED_LEASE} ORDER BY id LIMIT 1")
    snap = json.dumps(snapshot).replace("'", "\\'")
    return h.clone_row("lease_terms_versions", int(tpl), {
        "contract_id": str(lease_id), "terms_version": str(vnum),
        "terms_snapshot": f"'{snap}'", "effective_from": f"'{frm}'",
        "effective_to": (f"'{to}'" if to else "NULL"),
        "version_status": "'EFFECTIVE'", "source": "'INITIAL'",
        "source_amendment_id": "NULL", "supersedes_version_id": "NULL",
    }, f"contract_id={lease_id} AND terms_version={vnum}")


def add_case(lease_id, scheduled=None, legal_end=None, status="OPEN"):
    def q(v):
        return f"'{v}'" if v else "NULL"
    h.sql(
        "INSERT INTO termination_cases (tenant_id, case_id, "
        "subject_type, subject_id, contract_id, case_status, "
        "scheduled_end_date, legal_end_date, actual_move_out_date, "
        "created_by, updated_by, created_actor_type) VALUES "
        f"(1, 0, 'LEASE', {lease_id}, {SEED_CONTRACT}, '{status}', "
        f"{q(scheduled)}, {q(legal_end)}, NULL, 2, 2, 'USER')")
    row_id = int(h.sql(
        "SELECT id FROM termination_cases WHERE tenant_id=1 AND "
        f"subject_id={lease_id} ORDER BY id DESC LIMIT 1"))
    h.sql(f"UPDATE termination_cases SET case_id={row_id} "
          f"WHERE id={row_id}")
    return row_id


def add_event(lease_id, kind, fact_date, payload=None, status="CONFIRMED"):
    key = rk("ev")
    h.sql(
        "INSERT INTO lifecycle_events (tenant_id, subject_type, "
        "subject_id, event_kind, fact_date, fact_precision, source, "
        "source_ref, request_key, payload, root_event_id, "
        "confirmation_status, recorded_by, recorded_actor_type, "
        "created_by, updated_by, created_actor_type) VALUES (1, "
        f"'LEASE', {lease_id}, '{kind}', '{fact_date}', "
        f"'DATE', 'MANUAL', 'g105-fin:{key}', '{key}', "
        f"'{json.dumps(payload or {})}', 0, '{status}', 2, 'USER', "
        "2, 2, 'USER')")
    eid = int(h.sql(
        "SELECT id FROM lifecycle_events WHERE tenant_id=1 AND "
        f"request_key='{key}'"))
    h.sql(f"UPDATE lifecycle_events SET root_event_id={eid} "
          f"WHERE id={eid}")
    return eid


def primary_party(lease_id):
    return int(h.sql(
        "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
        f"AND lease_id={lease_id} AND party_role='LESSEE' "
        "AND is_primary=1 LIMIT 1"))


def other_party(exclude):
    return int(h.sql(
        "SELECT id FROM parties WHERE tenant_id=1 "
        f"AND id<>{exclude} ORDER BY id LIMIT 1"))


def generate_month(month):
    return manager.call("POST", "/api/rental/charges/generate",
                        {"service_month": month})


def charge_months(lease_id):
    out = h.sql(
        "SELECT DISTINCT DATE_FORMAT(service_month, '%Y-%m') FROM "
        f"rent_charges WHERE tenant_id=1 AND lease_id={lease_id} "
        "ORDER BY 1")
    return [ln for ln in out.split("\n") if ln.strip()]


# ============================================================ R-5
lease5 = new_lease(status="ENDED", start="2025-04-01")
case5 = add_case(lease5, legal_end="2026-11-30")
fid_a, _ = h.make_stored_file("fin-r5-a")
fid_b, _ = h.make_stored_file("fin-r5-b")
s, insp = manager.call("POST", f"{G105}/move-out-inspections", {
    "lease_id": lease5, "termination_case_id": case5,
    "scheduled_at": "2026-11-30 10:00:00",
    "evidence_ref": f"stored_file:{fid_a}"})
insp_id = insp.get("id", 0)
n_link_a = h.sql(
    "SELECT COUNT(*) FROM file_links WHERE tenant_id=1 AND "
    f"file_id={fid_a} AND entity_type='LEASE' AND entity_id={lease5} "
    "AND link_role='EVIDENCE'")
h.check("R-5: inspection creation registers the evidence file in "
        "file_links (LEASE/EVIDENCE)",
        s == 201 and n_link_a == "1", f"{s} links={n_link_a}")
s, cond = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp_id}/conduct", {
        "conducted_at": "2026-11-30 10:05:00",
        "attendees": ["manager"], "checklist_result": {"walls": "ok"},
        "key_return": "RETURNED", "tenant_confirmation": "PRESENT",
        "conductor_user_id": 2,
        "evidence_ref": json.dumps([fid_a, fid_b])})
n_link_b = h.sql(
    "SELECT COUNT(*) FROM file_links WHERE tenant_id=1 AND "
    f"file_id={fid_b} AND entity_type='LEASE' AND entity_id={lease5} "
    "AND link_role='EVIDENCE'")
ref_kept = h.sql(
    "SELECT evidence_ref FROM move_out_inspections "
    f"WHERE id={insp_id}")
h.check("R-5: conduct registers every evidence file of the group in "
        "file_links while the direct evidence_ref stays on the record",
        s == 200 and n_link_b == "1" and str(fid_b) in str(ref_kept),
        f"{s} links_b={n_link_b} ref={ref_kept}")

# ============================================================ R-6
tp = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
               sched_end="2027-03-31")
add_case(tp, scheduled="2027-03-31")
manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "LEASE", "subject_id": tp, "topic": "OTHER"})
tp_cancel = add_event(tp, "TERMINATION_CANCELLED", "2026-11-01")
s, b = manager.call(
    "POST", f"{G105}/leases/{tp}/transitions/restore-occupied",
    {"cancelled_event_id": tp_cancel})
h.check("R-6: a PENDING determination on a NON-termination topic "
        "does not block restore (topic-tightened revalidation)",
        s == 200 and b.get("status") == "OCCUPIED", f"{s} {b}")
tp2 = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
                sched_end="2027-03-31")
add_case(tp2, scheduled="2027-03-31")
manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "LEASE", "subject_id": tp2,
    "topic": "TERMINATION_EFFECT"})
tp2_cancel = add_event(tp2, "TERMINATION_CANCELLED", "2026-11-01")
s, b = manager.call(
    "POST", f"{G105}/leases/{tp2}/transitions/restore-occupied",
    {"cancelled_event_id": tp2_cancel})
h.check("R-6 positive control: a PENDING TERMINATION_EFFECT "
        "determination still blocks restore",
        s == 409, f"{s} {b}")

# ============================================================ R-7
ra = new_lease(status="OCCUPIED", start="2025-04-01",
               sched_end="2027-03-31")
ra_fid, _ = h.make_stored_file("fin-r7")
s, b = manager.call("POST", f"{G105}/leases/{ra}/renewal-agreement", {
    "agreement_evidence_ref": f"stored_file:{ra_fid}",
    "agreement_date": "2027-02-01", "new_term_start": "2027-04-01",
    "new_terms_snapshot": {"period_kind": "DEFINITE",
                           "rent_amount": 85000,
                           "common_fee_amount": 0,
                           "proration_rule": "ACTUAL_DAYS_FLOOR"},
    "renewal_fee": {"amount": 85000, "due_date": "2027-03-25"}})
task7 = (b.get("renewal_fee_task") or {}).get("id", 0)
payload_json = ssql(
    "SELECT payload_json FROM post_event_tasks "
    f"WHERE id={task7}")
last_error = ssql(
    "SELECT IFNULL(last_error, '') FROM post_event_tasks "
    f"WHERE id={task7}")
h.check("R-7: the renewal fee task payload is carried in payload_json "
        "and last_error stays empty (error-only duty)",
        s == 201 and payload_json not in ("-1", "", "None")
        and "85000" in str(payload_json) and last_error == "",
        f"{s} payload={str(payload_json)[:80]} last_error={last_error}")
s, b = manager.call("POST", f"{G105}/renewal-fee-tasks/{task7}/run", {})
fee_n = h.sql(
    "SELECT COUNT(*) FROM rent_charges WHERE tenant_id=1 AND "
    f"lease_id={ra} AND source_type='RENEWAL_FEE'")
h.check("R-7: the fee task still runs end-to-end from payload_json",
        s == 200 and fee_n == "1", f"{s} fee_charges={fee_n}")

# ============================================================ R-8 / R-9 / R-10
# R-9 counterexample: case + TERMINATION_AGREED -> no hold.
lease9 = new_lease(status="OCCUPIED", start="2026-08-01")
add_case(lease9, scheduled="2026-11-30")
add_event(lease9, "TERMINATION_AGREED", "2026-11-10",
          {"effective_end_date": "2027-02-15"})
generate_month("2026-12")
months9 = charge_months(lease9)
h.check("R-9: with a TERMINATION_AGREED fact present, the open case "
        "no longer holds generation (December is generated)",
        "2026-12" in months9, f"months={months9}")
# R-9 positive control: case + TERMINATION_NOTICE only -> hold stays.
lease9b = new_lease(status="OCCUPIED", start="2026-08-01")
add_case(lease9b, scheduled="2026-11-30")
add_event(lease9b, "TERMINATION_NOTICE", "2026-11-10",
          {"requested_end_date": "2026-11-30"})
generate_month("2026-12")
months9b = charge_months(lease9b)
h.check("R-9 positive control: a unilateral notice alone still "
        "holds the month past the candidate date",
        "2026-12" not in months9b, f"months={months9b}")
# R-10: the generated charge carries the covering terms version id.
tv9 = h.sql(
    "SELECT id FROM lease_terms_versions WHERE tenant_id=1 AND "
    f"contract_id={lease9} ORDER BY id LIMIT 1")
snap_tv = h.sql(
    "SELECT snapshot_terms_version_id FROM rent_charges WHERE "
    f"tenant_id=1 AND lease_id={lease9} ORDER BY id LIMIT 1")
h.check("R-10: generated charges record snapshot_terms_version_id "
        "(the version covering the period's first day)",
        snap_tv == tv9 and snap_tv not in ("", "None"),
        f"snapshot={snap_tv} version={tv9}")
# R-8 counterexample: case legal_end (2027-01-31) disagrees with the
# chain head's effective date (2026-12-31); the chain wins.
lease8 = new_lease(status="OCCUPIED", start="2026-08-01")
add_case(lease8, legal_end="2027-01-31")
add_event(lease8, "TERMINATION_EFFECTIVE", "2026-12-31",
          {"effective_end_date": "2026-12-31"})
generate_month("2027-01")
months8 = charge_months(lease8)
h.check("R-8: the billing boundary follows the TERMINATION_EFFECTIVE "
        "chain head, not the case row (no January charge)",
        "2027-01" not in months8 and "2026-12" not in months8,
        f"months={months8}")
generate_month("2026-12")
months8 = charge_months(lease8)
h.check("R-8 positive control: December (up to the chain head's "
        "legal end) is generated",
        "2026-12" in months8, f"months={months8}")

# ============================================================ R-11
fl = new_lease(status="OCCUPIED", start="2026-04-01")
lessee_party = primary_party(fl)
guarantor = other_party(lessee_party)
h.sql(
    "INSERT INTO guarantee_contracts (tenant_id, lease_id, "
    "guarantor_party_id, coverage_scope, status, start_date, "
    "end_date, created_by, updated_by, created_actor_type) VALUES "
    f"(1, {fl}, {guarantor}, {GC_SCOPE_SQL}, 'ACTIVE', '2026-04-01', "
    "'2027-03-31', 2, 2, 'USER')")
fcontract = int(h.sql(
    "SELECT id FROM guarantee_contracts WHERE tenant_id=1 AND "
    f"lease_id={fl} ORDER BY id DESC LIMIT 1"))
gf_fid, _ = h.make_stored_file("fin-r11")
s, fact = manager.call("POST", f"{G105}/guarantee-fee-facts", {
    "guarantee_contract_id": fcontract, "fee_kind": "INITIAL",
    "amount": 22000, "basis_evidence_ref": f"stored_file:{gf_fid}",
    "fee_notice_ref": f"GF-FIN-{rk('n')}", "period_ref": "2026-04",
    "obligor_party_id": lessee_party})
fact_id = fact.get("id", 0)
hqfin.call("POST", f"{G105}/guarantee-fee-facts/{fact_id}/confirm", {})
s, coll = manager.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact_id}/collections",
    {"amount": 22000, "evidence_ref": f"stored_file:{gf_fid}"})
ob_id = coll.get("obligation_id", 0)
hqfin.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions", {"amount": 22000})
exec1.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/approve", {})
hqfin.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/record-result", {"outcome": "UNKNOWN"})
s, res = hqfin.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/resolve-unknown",
    {"outcome": "OUT_CONFIRMED",
     "bank_evidence_ref": f"stored_file:{gf_fid}"})
ob_status = h.sql(
    "SELECT status FROM guarantee_fee_remittance_obligations "
    f"WHERE id={ob_id}")
h.check("R-11: resolve-unknown OUT_CONFIRMED for the full remaining "
        "amount closes the obligation as REMITTED (record-result "
        "parity)",
        s == 200 and ob_status == "REMITTED",
        f"{s} status={ob_status}")


# ============================================================ R-12 / R-13
def make_b6_charge(lease_id, amount, due, debtor, creditor,
                   source="ORIGINAL_LANDLORD"):
    ref = rk("chg")
    overrides = {
        "charge_code": f"'{ref}'", "lease_id": str(lease_id),
        "management_contract_id": str(SEED_CONTRACT),
        "charge_type_id": str(RENT_TYPE),
        "service_month": "'2026-10-01'",
        "service_from": "'2026-10-01'", "service_to": "'2026-10-31'",
        "due_date": f"'{due}'", "amount": str(amount),
        "tax_amount": "0", "source_type": "'MANUAL'",
        "source_reference": f"'{ref}'", "status": "'UNPAID'",
        "debtor_party_id": (str(debtor) if debtor else "NULL"),
        "creditor_party_id": (str(creditor) if creditor else "NULL"),
        "creditor_source": (f"'{source}'" if source else "NULL"),
        "cancellation_reason": "NULL",
    }
    return h.clone_row("rent_charges", SEED_CHARGE, overrides,
                       f"charge_code='{ref}'")


def extract(lease_id):
    return manager.call("POST", f"{G105}/dunning/extract",
                        {"lease_id": lease_id})


def case_of(lease_id):
    s, rows = manager.call("GET", f"{G105}/dunning-cases")
    for row in rows if s == 200 else []:
        if int(row["lease_id"]) == int(lease_id):
            return row
    return None


lease12 = new_lease(status="OCCUPIED", start="2026-08-01")
debtor12 = primary_party(lease12)
make_b6_charge(lease12, 40000, "2026-10-31", debtor12,
               other_party(debtor12))
extract(lease12)
case12 = case_of(lease12)
s, doc = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_REMINDER",
    "business_root_key": f"DUNNING:{case12['id']}:1",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor12})
doc12 = doc.get("id", 0)
manager.call("POST", f"{G105}/documents/{doc12}/issue", {})
s, b = manager.call("POST", f"{G105}/documents/{doc12}/provide",
                    {"method": "ELECTRONIC"})
h.check("R-12: electronic provision without any consent grant is "
        "refused for a non-statutory document too (spec 12.2)",
        s == 422, f"{s} {b}")
# grant with a NON-electronic method only -> still refused
fid_c, _ = h.make_stored_file("fin-r12")
s, consent = manager.call("POST", f"{G104}/consents", {
    "party_id": debtor12, "scope_type": "SPECIFIC",
    "scope_types": ["DUNNING_REMINDER"], "method_types": ["MEDIA"],
    "record_format": "PDF",
    "presentation_snapshot": {"version": "v1",
                              "presented_at": "2026-11-10T01:00:00Z",
                              "channel": "WEB"},
    "acquisition_channel": "WEB", "confirmer_evidence": "確認済",
    "evidence_file_id": fid_c,
    "consent_obtained_at": "2026-11-10T02:00:00Z"})
# MEDIA is electronic, so use it as the positive control instead:
s_act, act = exec1.call(
    "POST", f"{G104}/consents/{consent.get('id', 0)}/activate", {})
grants_n = h.sql(
    "SELECT COUNT(*) FROM consent_grants WHERE tenant_id=1 AND "
    "document_type='DUNNING_REMINDER' AND method_type='MEDIA' AND "
    "grant_status='ACTIVE'")
s, b = manager.call("POST", f"{G105}/documents/{doc12}/provide",
                    {"method": "ELECTRONIC"})
h.check("R-12 positive control: with an ACTIVE grant for the "
        "document type on an electronic method, provision proceeds",
        s_act == 200 and grants_n != "0" and s == 200
        and b.get("provision_started") is True,
        f"activate={s_act} grants={grants_n} provide={s} {b}")

# R-13: snapshot-less charge derives the real creditor.
lease13 = new_lease(status="OCCUPIED", start="2026-08-01")
debtor13 = primary_party(lease13)
make_b6_charge(lease13, 30000, "2026-10-30", None, None, None)
extract(lease13)
case13 = case_of(lease13)
owner13 = int(h.sql(
    "SELECT owner_party_id FROM management_contracts "
    f"WHERE id={SEED_CONTRACT}"))
h.check("R-13: a snapshot-less charge is extracted with the debtor "
        "from the lease party and the creditor from the management "
        "contract owner (never debtor-as-creditor)",
        case13 is not None
        and int(case13["debtor_party_id"]) == debtor13
        and int(case13["creditor_party_id"]) == owner13
        and debtor13 != owner13,
        f"case={case13} owner={owner13} debtor={debtor13}")
# R-13 reconciliation: unmanaged lease, snapshot-less charge.
lease13b = new_lease(status="OCCUPIED", start="2026-08-01",
                     managed=False)
chg13b = make_b6_charge(lease13b, 30000, "2026-10-30", None, None,
                        None)
extract(lease13b)
case13b = case_of(lease13b)
recon_n = h.sql(
    "SELECT COUNT(*) FROM reconciliation_records WHERE tenant_id=1 "
    f"AND recon_key='DUNNING_SNAPSHOT_MISSING:{chg13b}'")
h.check("R-13: when the creditor cannot be derived, the charge is "
        "excluded from extraction and a reconciliation record is left",
        case13b is None and recon_n == "1",
        f"case={case13b} recon={recon_n}")

# ============================================================ R-14 / R-15
amd_contract = h.clone_contract("finamd")
tpl_ver = int(h.sql(
    "SELECT id FROM contract_terms_versions WHERE tenant_id=1 AND "
    f"contract_id={CONTRACT_ID} ORDER BY id LIMIT 1"))
h.clone_row("contract_terms_versions", tpl_ver, {
    "contract_id": str(amd_contract), "terms_version": "1",
    "effective_from": "'2026-01-01'", "effective_to": "NULL",
    "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
    "supersedes_version_id": "NULL",
}, f"contract_id={amd_contract} AND terms_version=1")
base_snap = json.loads(h.sql(
    "SELECT terms_snapshot FROM contract_terms_versions WHERE "
    f"contract_id={amd_contract} AND terms_version=1"))


def latest_snap(contract_id):
    return json.loads(h.sql(
        "SELECT terms_snapshot FROM contract_terms_versions WHERE "
        f"contract_id={contract_id} ORDER BY terms_version DESC "
        "LIMIT 1"))


def proposal(pid, change_type, after, date_="2026-12-10"):
    return manager.call("POST", f"{G105}/amendment-proposals", {
        "proposal_id": pid, "contract_id": amd_contract,
        "change_type": change_type, "after_snapshot": after,
        "reason": "FINAL テスト変更", "planned_effective_date": date_})


def issue_expl(amd_id, proposed_hash=None):
    _, _, ver_chg = h.ensure_active_template(
        manager, exec1, "EXPLANATION_CHANGE")
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_EXPLANATION", title="EXPLANATION_CHANGE")
    if proposed_hash is not None:
        snap = dict(snap, proposed_terms_hash=proposed_hash)
    return h.create_and_issue_doc(
        manager, exec1, "EXPLANATION_CHANGE", ver_chg, amd_contract,
        PARTY_ID, business_root_key=f"EXPL-CHG:{amd_id}",
        content_snapshot=snap, auto_link_evidence=False)


def commit(ids, effective="2026-12-20", client=None):
    return (client or exec2).call(
        "POST", f"{G105}/contracts/{amd_contract}/amendments/commit",
        {"proposal_ids": ids, "agreement_at": "2026-11-30T13:00:00",
         "agreeing_parties": ["OWNER", "MANAGER"],
         "agreement_evidence_ref": "receipt:fin-chg",
         "final_content_hash": HASH_A, "effective_date": effective})


# R-14 positive control: two proposals, both explanations fresh.
s, pa = proposal(940001, "SCHEDULE_TERMS",
                 dict(latest_snap(amd_contract), remittance_day=21))
s2, pb = proposal(940002, "SCHEDULE_TERMS",
                  dict(latest_snap(amd_contract),
                       settlement_cutoff_day=11))
exec1.call("POST", f"{G105}/amendment-proposals/{pa['id']}/review",
           {"decision": "APPROVED"})
exec1.call("POST", f"{G105}/amendment-proposals/{pb['id']}/review",
           {"decision": "APPROVED"})
amd_a = int(h.sql("SELECT amendment_id FROM amendment_proposals "
                  f"WHERE id={pa['id']}"))
amd_b = int(h.sql("SELECT amendment_id FROM amendment_proposals "
                  f"WHERE id={pb['id']}"))
issue_expl(amd_a, HASH_A)
issue_expl(amd_b, HASH_A)
v_before = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions "
    f"WHERE contract_id={amd_contract}"))
s, b = commit([pa["id"], pb["id"]])
v_after = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions "
    f"WHERE contract_id={amd_contract}"))
h.check("R-14 positive control: a two-proposal commit with both "
        "explanations fresh composes into one new version",
        s == 200 and v_after == v_before + 1, f"{s} {b}")
# R-14 counterexample: the SECOND proposal's explanation goes stale.
s, pc = proposal(940003, "SCHEDULE_TERMS",
                 dict(latest_snap(amd_contract), remittance_day=22))
s2, pd = proposal(940004, "SCHEDULE_TERMS",
                  dict(latest_snap(amd_contract),
                       settlement_cutoff_day=12))
exec1.call("POST", f"{G105}/amendment-proposals/{pc['id']}/review",
           {"decision": "APPROVED"})
exec1.call("POST", f"{G105}/amendment-proposals/{pd['id']}/review",
           {"decision": "APPROVED"})
amd_c = int(h.sql("SELECT amendment_id FROM amendment_proposals "
                  f"WHERE id={pc['id']}"))
amd_d = int(h.sql("SELECT amendment_id FROM amendment_proposals "
                  f"WHERE id={pd['id']}"))
issue_expl(amd_c, HASH_A)
issue_expl(amd_d, HASH_A)
h.sql(
    "UPDATE document_instances SET content_snapshot=JSON_SET("
    "content_snapshot, '$.proposed_terms_hash', '" + "b" * 64 + "') "
    f"WHERE business_root_key='EXPL-CHG:{amd_d}'")
v_before = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions "
    f"WHERE contract_id={amd_contract}"))
s, b = commit([pc["id"], pd["id"]])
v_after = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions "
    f"WHERE contract_id={amd_contract}"))
h.check("R-14: when the second proposal's explanation hash is stale, "
        "the whole atomic commit is refused (per-proposal recheck)",
        s == 409 and v_after == v_before, f"{s} {b}")

# R-15: DESTINATION parity -- destination version must be in effect.
new_payee = other_party(PARTY_ID)


def make_destination(payee, version, effective_from):
    h.sql(
        "INSERT INTO remittance_destinations (tenant_id, "
        "payee_party_id, destination_version, bank_code, status, "
        "effective_from, created_by, updated_by, created_actor_type) "
        f"VALUES (1, {payee}, {version}, '0001', 'ACTIVE', "
        f"'{effective_from}', 2, 2, 'USER')")
    return int(h.sql(
        "SELECT id FROM remittance_destinations WHERE tenant_id=1 "
        f"AND payee_party_id={payee} AND destination_version={version}"))


dest_late = make_destination(new_payee, 1, "2027-06-01")
s, pe = proposal(940005, "DESTINATION",
                 dict(latest_snap(amd_contract),
                      payee_party_id=new_payee,
                      payee_destination_id=dest_late), "2026-12-10")
exec1.call("POST", f"{G105}/amendment-proposals/{pe['id']}/review",
           {"decision": "APPROVED"})
amd_e = int(h.sql("SELECT amendment_id FROM amendment_proposals "
                  f"WHERE id={pe['id']}")) if s == 201 else 0
if amd_e:
    issue_expl(amd_e, HASH_A)
s, b = commit([pe["id"]], effective="2026-12-10")
h.check("R-15: a DESTINATION commit whose destination version is "
        "not yet in effect on the effective date is refused (g102 "
        "parity)",
        s == 422, f"{s} {b}")
dest_early = make_destination(new_payee, 2, "2026-01-01")
s, pf = proposal(940006, "DESTINATION",
                 dict(latest_snap(amd_contract),
                      payee_party_id=new_payee,
                      payee_destination_id=dest_early), "2026-12-10")
exec1.call("POST", f"{G105}/amendment-proposals/{pf['id']}/review",
           {"decision": "APPROVED"})
amd_f = int(h.sql("SELECT amendment_id FROM amendment_proposals "
                  f"WHERE id={pf['id']}")) if s == 201 else 0
if amd_f:
    issue_expl(amd_f, HASH_A)
s, b = commit([pf["id"]], effective="2026-12-10")
h.check("R-15 positive control: an in-effect destination version "
        "commits normally",
        s == 200, f"{s} {b}")

h.finish()
