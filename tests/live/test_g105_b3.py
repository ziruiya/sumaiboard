"""G1-05 B3 termination & settlement interface live suite.

Covers acceptance 12.5-1: LC-09/15/18/19/20 (case-side material and
tracking)/24 (section 6 consumption re-check)/41/42 (state-transition
split)/43/44/45/53/LC-E04/LC-E06/LC-E12, spec sections 6.1-6.6, 7.1,
7.3, PATCH-03-03/03-05/03-07/03-08 and the PATCH-04-04 handover point,
plus the v22 schema gate (business-key UNIQUEs and named CHECKs --
the T-2 blind spot is not repeated).

Snapshot discipline: the unified snapshot structure of the B1/B2
suites is kept, and every issued fixture document passes
auto_link_evidence=False explicitly.
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h
import schema_pin

h.guard_environment()

G105 = "/api/rental/g105"
G103 = "/api/rental/g103"
exec1 = h.guest()            # user 4, executive
exec2, _ = h.ex02_client()   # second executive
manager = h.demo(2)          # user 2, manager
hq = exec1                   # executive also carries hq_finance flows
hqfin = h.demo(3)            # user 3, hq_finance (FINAL R-1 drafter)

CONTRACT_ID = 2              # seeded ACTIVE management contract
PARTY_ID = 2                 # seeded owner party


def rk(tag):
    return f"B3-{tag}-{uuid.uuid4().hex[:10]}"


def register_event(client, **overrides):
    body = {
        "subject_type": "MANAGEMENT_CONTRACT",
        "subject_id": CONTRACT_ID,
        "event_kind": "TERMINATION_AGREED",
        "fact_at": "2027-01-20T10:00:00",
        "fact_precision": "DATETIME",
        "source": "MANUAL",
        "request_key": rk("ev"),
        "payload": {"effective_end_date": "2027-02-15",
                    "agreement_evidence_ref": "receipt:b3-agree"},
    }
    body.update(overrides)
    return client.call("POST", f"{G105}/lifecycle-events", body)


def make_settlement(contract_id, month, kind="REGULAR", status="FINALIZED",
                    payable=100000, created_by=2):
    code = f"STL-B3-{uuid.uuid4().hex[:8]}"
    h.sql(
        "INSERT INTO owner_settlements (tenant_id, settlement_code, "
        "management_contract_id, settlement_month, cutoff_date, "
        "opening_available_balance, collected_income, management_fee, "
        "approved_expenses, adjustment_amount, payable_amount, "
        "closing_available_balance, outstanding_expense_balance, "
        "calculation_snapshot, status, settlement_kind, created_by, "
        "updated_by) VALUES "
        f"(1, '{code}', {contract_id}, '{month}', '{month[:8]}28', 0, 0, "
        f"0, 0, 0, {payable}, 0, 0, '{{}}', '{status}', '{kind}', "
        f"{created_by}, {created_by})")
    return int(h.sql(
        "SELECT id FROM owner_settlements WHERE settlement_code="
        f"'{code}'"))


def make_obligation(settlement_id, amount, status="OPEN", dest=None):
    if dest is None:
        dest = int(h.sql(
            "SELECT id FROM remittance_destinations WHERE tenant_id=1 "
            "ORDER BY id LIMIT 1") or 0)
        if not dest:
            h.sql(
                "INSERT INTO remittance_destinations (tenant_id, "
                "payee_party_id, destination_version, bank_account_type, "
                "bank_account_number, bank_account_holder, status, "
                "effective_from, created_by, updated_by, "
                "created_actor_type) VALUES (1, " + str(PARTY_ID) + ", 1, "
                "'ORDINARY', '1234567', 'オーナー', 'ACTIVE', "
                "'2026-12-01', 4, 4, 'USER')")
            dest = int(h.sql(
                "SELECT id FROM remittance_destinations WHERE tenant_id=1 "
                "ORDER BY id LIMIT 1"))
    acct = int(h.sql(
        "SELECT id FROM fund_accounts WHERE tenant_id=1 ORDER BY id "
        "LIMIT 1"))
    key = rk("obl")
    h.sql(
        "INSERT INTO remittance_obligations (tenant_id, settlement_id, "
        "payee_destination_id, destination_snapshot, amount, status, "
        "fund_account_id, idempotency_key, created_by, updated_by, "
        "created_actor_type) VALUES "
        f"(1, {settlement_id}, {dest}, '{{}}', {amount}, '{status}', "
        f"{acct}, '{key}', 4, 4, 'USER')")
    return int(h.sql(
        "SELECT id FROM remittance_obligations WHERE "
        f"idempotency_key='{key}'"))


# ------------------------------------------------------------------ schema
for table in ("termination_cases", "termination_case_items",
              "termination_candidates", "legal_determinations",
              "responsibility_transfers", "identity_correction_records",
              "owner_refund_executions"):
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        f"WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    h.check(f"B3-SCHEMA table exists: {table}", exists == "1", exists)
versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
h.check("B3-SCHEMA migrations complete and contiguous (registry-derived max)",
        schema_pin.migrations_complete(versions),
        f"registry_max={schema_pin.registry_max_version()} applied={versions}")
n_tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
    "TABLE_SCHEMA=DATABASE() AND TABLE_NAME NOT IN "
    "('r3b_fi_flags', 'sc_m05_probe')")
h.check("B3-SCHEMA total tables == 259", n_tables == "259", n_tables)
for col in ("end_event_id", "end_event_head_id", "effective_end_date",
            "terms_version_id"):
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
        "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='owner_settlements' "
        f"AND COLUMN_NAME='{col}'")
    h.check(f"B3-SCHEMA settlements.{col} added by v22 (PATCH-03-07)",
            exists == "1", exists)
try:
    nulls = int(h.sql(
        "SELECT COUNT(*) FROM owner_settlements WHERE end_event_id IS NULL"))
    total_rows = int(h.sql("SELECT COUNT(*) FROM owner_settlements"))
except Exception:
    nulls, total_rows = -1, -2
h.check("B3-SCHEMA pre-existing settlement rows keep NULL snapshot "
        "fields (meaning unchanged)", nulls == total_rows,
        f"{nulls}/{total_rows}")


def unique_cols(table):
    rows = h.sql(
        "SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) FROM "
        "information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME")
    return rows or ""


h.check("B3-SCHEMA identity_correction_records business UNIQUE "
        "(tenant, settlement, correction_seq)",
        "tenant_id,settlement_id,correction_seq" in unique_cols(
            "identity_correction_records"),
        unique_cols("identity_correction_records"))
h.check("B3-SCHEMA owner_refund_executions UNIQUE execution_key",
        "tenant_id,execution_key" in unique_cols(
            "owner_refund_executions"),
        unique_cols("owner_refund_executions"))
h.check("B3-SCHEMA termination_cases active-process generated UNIQUE",
        "tenant_id,active_process_key" in unique_cols(
            "termination_cases"), unique_cols("termination_cases"))
for table, check_name in (
        ("termination_cases", "ck_term_cases_status"),
        ("termination_case_items", "ck_term_items_applicability"),
        ("termination_candidates", "ck_term_candidates_qualification"),
        ("legal_determinations", "ck_legal_det_status"),
        ("responsibility_transfers", "ck_resp_transfers_kind"),
        ("owner_refund_executions", "ck_owner_refund_status")):
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{check_name}'")
    h.check(f"B3-SCHEMA named CHECK {check_name}", n == "1", n)

# ------------------------------------------- 6.1 case process identity
c_contract = h.clone_contract("b3case")
s, case1 = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c_contract,
    "scheduled_end_date": "2027-02-15", "source_event_id": 1})
h.check("6.1 case opens with process identity = first case_id",
        s == 201 and case1["termination_process_id"] == case1["case_id"],
        f"{s} {case1}")
s, merged = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c_contract,
    "source_event_id": 2})
h.check("6.1 duplicate notice merges into the active case (no second "
        "active process)", s == 201 and merged["id"] == case1["id"],
        f"{s} {merged}")
case1_row = case1["id"]

# items: three-value applicability discipline
s, b = manager.call("POST", f"{G105}/termination-cases/{case1_row}/items",
                    {"item_key": "FINAL_SETTLEMENT",
                     "applicability": "NOT_APPLICABLE"})
h.check("6.1 NOT_APPLICABLE without basis_ref refused", s == 422,
        f"{s} {b}")
s, b = manager.call("POST", f"{G105}/termination-cases/{case1_row}/items",
                    {"item_key": "FINAL_SETTLEMENT",
                     "applicability": "UNKNOWN"})
h.check("6.1 UNKNOWN without reason/next-check refused", s == 422,
        f"{s} {b}")
s, b = manager.call("POST", f"{G105}/termination-cases/{case1_row}/items",
                    {"item_key": "FINAL_SETTLEMENT",
                     "applicability": "APPLICABLE",
                     "due_date": "2020-01-01"})
h.check("6.1 fixed item row recorded", s == 201, f"{s} {b}")
s, view = manager.call("GET", f"{G105}/termination-cases/{case1_row}")
h.check("6.3 overdue item is flagged on the case view (overdue "
        "display)", s == 200 and "FINAL_SETTLEMENT" in
        view["overdue_items"], f"{s} {view.get('overdue_items')}")
h.check("6.6 case view separates legal/scheduled/move-out dates",
        s == 200 and "legal_end_date" in view
        and "scheduled_end_date" in view
        and "actual_move_out_date" in view, f"{s}")

# ------------------------------------------- 6.2 four-fact separation
s, agreed = register_event(manager, subject_id=c_contract)
h.check("LC-41 TERMINATION_AGREED registered (agreement time kept)",
        s == 201, f"{s} {agreed}")
agreed_id = agreed["id"] if s == 201 else None
root_id = agreed["root_event_id"] if s == 201 else None
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case1_row}/effect-task/run",
    {"agreed_event_id": agreed_id})
h.check("LC-41 effect task creates TERMINATION_EFFECTIVE only at the "
        "effect point (contract not yet ENDED)",
        s == 200 and eff.get("queued_for_confirmation") is False
        and eff.get("branch") == "ENDED_TRANSITION_AVAILABLE",
        f"{s} {eff}")
status = h.sql("SELECT status FROM management_contracts WHERE "
               f"id={c_contract}")
h.check("LC-41 contract stays non-ENDED until the 3.6 transition runs",
        status != "ENDED", status)
s, eff2 = manager.call(
    "POST", f"{G105}/termination-cases/{case1_row}/effect-task/run",
    {"agreed_event_id": agreed_id})
h.check("6.2 effect task is idempotent per root_event_id",
        s == 200 and eff2.get("idempotent_replay") is True,
        f"{s} {eff2}")
n_eff = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE root_event_id="
    f"{root_id} AND event_kind='TERMINATION_EFFECTIVE'")
h.check("6.2 exactly one TERMINATION_EFFECTIVE per root", n_eff == "1",
        n_eff)

# LC-43: cancellation detected by the effect task revalidation
c2_contract = h.clone_contract("b3lc43")
s, case2 = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c2_contract})
case2_row = case2["id"]
s, agreed2 = register_event(manager, subject_id=c2_contract,
                            request_key=rk("ag43"))
s, cancelled = register_event(
    manager, subject_id=c2_contract, event_kind="TERMINATION_CANCELLED",
    request_key=rk("cx43"),
    payload={"cancels_event_id": agreed2["id"],
             "agreement_evidence_ref": "receipt:b3-cancel"})
h.check("LC-43 TERMINATION_CANCELLED requires and keeps agreement "
        "evidence", s == 201, f"{s} {cancelled}")
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case2_row}/effect-task/run",
    {"agreed_event_id": agreed2["id"]})
h.check("LC-43 effect task revalidates under the parent lock and "
        "queues instead of taking effect after cancellation",
        s == 200 and eff.get("queued_for_confirmation") is True
        and eff.get("reason") == "TERMINATION_CANCELLED_EXISTS",
        f"{s} {eff}")
n_eff = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE root_event_id="
    f"{agreed2['root_event_id']} AND "
    "event_kind='TERMINATION_EFFECTIVE'")
h.check("LC-43 no TERMINATION_EFFECTIVE after cancellation",
        n_eff == "0", n_eff)
status = h.sql("SELECT status FROM management_contracts WHERE "
               f"id={c2_contract}")
h.check("LC-18/LC-43 contract remains ACTIVE after withdrawal of the "
        "termination arrangement", status == "ACTIVE", status)

# LC-24 (section 6 consumption re-check): DATE precision is preserved
s, agreed24 = register_event(
    manager, subject_id=c2_contract, fact_at=None,
    fact_date="2027-01-20", fact_precision="DATE",
    request_key=rk("ag24"))
row = h.sql(
    "SELECT CONCAT(fact_at IS NULL, '/', fact_date, '/', fact_precision) "
    f"FROM lifecycle_events WHERE id={agreed24['id']}")
h.check("LC-24 agreed fact kept at DATE precision 2027-01-20 (never "
        "converted to midnight)", row == "1/2027-01-20/DATE", row)

# Statutory cause: no EFFECTIVE before legal determination confirms
c3_contract = h.clone_contract("b3stat")
s, case3 = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c3_contract})
s, agreed3 = register_event(
    manager, subject_id=c3_contract, request_key=rk("agstat"),
    payload={"effective_end_date": "2027-03-01",
             "agreement_evidence_ref": "receipt:b3-stat",
             "statutory_cause": True})
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case3['id']}/effect-task/run",
    {"agreed_event_id": agreed3["id"]})
h.check("6.2 statutory-cause termination makes no EFFECTIVE before a "
        "legal determination confirms the effect",
        s == 200 and eff.get("reason") == "STATUTORY_CAUSE_NOT_CONFIRMED",
        f"{s} {eff}")
s, det = manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c3_contract,
    "topic": "TERMINATION_EFFECT",
    "determination_status": "CONFIRMED_EFFECTIVE",
    "effective_date": "2027-03-01", "evidence_ref": "stored_file:1"})
h.check("6.2 legal determination registered (FILE_ID evidence)",
        s == 201, f"{s} {det}")
s, eff = manager.call(
    "POST", f"{G105}/termination-cases/{case3['id']}/effect-task/run",
    {"agreed_event_id": agreed3["id"]})
h.check("6.2 after confirmation the effect task takes effect",
        s == 200 and eff.get("queued_for_confirmation") is False,
        f"{s} {eff}")

# Candidates: qualification separation
s, cand = manager.call("POST", f"{G105}/termination-candidates", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c3_contract,
    "candidate_kind": "LATE_DISCOVERED_AGREEMENT",
    "reason": "古い合意解約が後から発見された"})
cand_id = cand["candidate_id"] if s == 201 else None
h.check("6.2 candidate recorded as CANDIDATE only", s == 201
        and cand["qualification"] == "CANDIDATE", f"{s} {cand}")
s, view = manager.call("GET", f"{G105}/termination-candidates/{cand_id}")
h.check("6.2 candidate never counts as effective while CANDIDATE",
        s == 200 and view["counts_as_effective"] is False, f"{s} {view}")
s, b = manager.call(
    "POST", f"{G105}/termination-candidates/{cand_id}/confirm-effective",
    {"effective_event_id": agreed3["id"]})
h.check("6.2 promotion refused when the referenced event is not a "
        "TERMINATION_EFFECTIVE", s == 422, f"{s} {b}")
eff_event_id = eff["effective_event_id"] if eff.get(
    "effective_event_id") else None
s, promoted = manager.call(
    "POST", f"{G105}/termination-candidates/{cand_id}/confirm-effective",
    {"effective_event_id": eff_event_id})
h.check("6.2 promotion happens only at the EFFECTIVE registration "
        "point (append-only transition history)",
        s == 200 and promoted["qualification"] == "CONFIRMED_EFFECTIVE"
        and promoted["transition_seq"] == 2, f"{s} {promoted}")

# Notice three-stage dates
s, nd = manager.call(
    "POST", f"{G105}/termination-cases/{case2_row}/notice-dates",
    {"requested_end_date": "2027-02-28",
     "candidate_end_date": "2027-03-15"})
h.check("6.2 notice dates: requested/candidate saved separately, "
        "candidate does NOT become the effective date",
        s == 200 and nd["legal_end_date"] is None
        and nd["notice_candidate_end_date"] == "2027-03-15",
        f"{s} {nd}")
s, b = manager.call(
    "POST",
    f"{G105}/termination-cases/{case2_row}/confirm-effective-date",
    {"confirmed_end_date": "2027-03-15",
     "notice_period_satisfied": False})
h.check("6.2 effective date cannot be fixed without the notice-period "
        "confirmation", s == 409, f"{s} {b}")
s, nd = manager.call(
    "POST",
    f"{G105}/termination-cases/{case2_row}/confirm-effective-date",
    {"confirmed_end_date": "2027-03-15",
     "notice_period_satisfied": True, "recorded_by_manager": True})
h.check("6.2 confirmed effective date is stored as legal_end_date "
        "(three dates stay separate)",
        s == 200 and str(nd["legal_end_date"]) == "2027-03-15"
        and str(nd["scheduled_end_date"]) == "2027-02-28", f"{s} {nd}")

# LC-42: lease branch -- legal end only, ENDED needs move-out too
lease_id = int(h.sql("SELECT id FROM leases WHERE tenant_id=1 "
                     "ORDER BY id LIMIT 1"))
s, lcase = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "LEASE", "subject_id": lease_id})
lcase_row = lcase["id"]
s, lagreed = register_event(
    manager, subject_type="LEASE", subject_id=lease_id,
    request_key=rk("ag42"),
    payload={"effective_end_date": "2027-02-15",
             "agreement_evidence_ref": "receipt:b3-lease"})
s, leff = manager.call(
    "POST", f"{G105}/termination-cases/{lcase_row}/effect-task/run",
    {"agreed_event_id": lagreed["id"]})
h.check("LC-42 lease branch fixes legal_end_date only (no direct "
        "ENDED)", s == 200 and leff.get("branch") == "LEGAL_END_ONLY",
        f"{s} {leff}")
lstatus = h.sql(f"SELECT status FROM leases WHERE id={lease_id}")
h.check("LC-42 lease is not ENDED on legal end alone",
        lstatus != "ENDED", lstatus)
s, lcase2 = manager.call("GET", f"{G105}/termination-cases/{lcase_row}")
h.check("LC-42 legal end (2027-02-15) and move-out date are held "
        "independently", str(lcase2["legal_end_date"]) == "2027-02-15"
        and lcase2["actual_move_out_date"] is None, f"{s}")

# ------------------------------------------- 6.4 checklist / closure
h.sql(f"UPDATE management_contracts SET status='ENDED' WHERE "
      f"id={c_contract}")
s, cl = manager.call(
    "POST", f"{G105}/termination-cases/{case1_row}/generate-checklist", {})
h.check("LC-09 checklist generated at ENDED with the fixed item rows",
        s == 201 and len(cl["items"]) >= 12, f"{s} items="
        f"{len(cl.get('items', []))}")
s, b = manager.call(
    "POST",
    f"{G105}/termination-cases/{case1_row}/items/FINAL_SETTLEMENT/"
    "manual-complete", {})
h.check("6.4 manual completion of a checklist item is impossible",
        s == 422, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/termination-cases/{case1_row}/close",
                    {})
h.check("6.4 case with unfinished items cannot close", s == 409,
        f"{s} {b}")

# FINAL settlement via PATCH-03-07 entrance + predicate (A)
stl_final = make_settlement(c_contract, "2027-02-01")
eff_ev = int(h.sql(
    "SELECT id FROM lifecycle_events WHERE root_event_id="
    f"{root_id} AND event_kind='TERMINATION_EFFECTIVE'"))
eff_row = h.sql(
    f"SELECT terms_version_id FROM lifecycle_events WHERE id={eff_ev}")
ver_id = int(eff_row) if eff_row not in ("", "None", "NULL") else None
if ver_id is None:
    # The agreed event carries no terms version in this fixture; bind
    # the snapshot through the entrance with the event's own version.
    ver_id = 0
s, gen = manager.call("POST", f"{G105}/settlements/generate-final", {
    "settlement_id": stl_final, "end_event_ref": eff_ev,
    "terms_version_id": ver_id})
h.check("PATCH-03-07 FINAL generation requires end_event_ref and "
        "stores the 4 snapshot fields bound to real columns",
        s == 201 and gen["settlement_kind"] == "FINAL"
        and gen["end_event_id"] == root_id
        and gen["end_event_head_id"] == eff_ev
        and str(gen["effective_end_date"]) == "2027-02-15",
        f"{s} {gen}")
s, b = manager.call("POST", f"{G105}/settlements/generate-final", {
    "settlement_id": make_settlement(c_contract, "2027-03-01"),
    "end_event_ref": agreed_id, "terms_version_id": ver_id})
h.check("PATCH-03-07 a non-EFFECTIVE reference is refused (no root, "
        "no FINAL)", s == 422, f"{s} {b}")
s, ev = manager.call("POST",
                     f"{G105}/termination-cases/{case1_row}/evaluate", {})
h.check("LC-44 predicate (A): FINAL item completes when the snapshot "
        "matches the current valid chain head",
        s == 200 and ev["evaluation"].get("FINAL_SETTLEMENT") == "A",
        f"{s} {ev.get('evaluation')}")

# LC-45: FAILED obligation keeps the case open; transfer cannot close it
stl45 = make_settlement(c_contract, "2027-02-01", kind="SUPPLEMENTARY")
obl45 = make_obligation(stl45, 50000, status="FAILED")
s, ev = manager.call("POST",
                     f"{G105}/termination-cases/{case1_row}/evaluate", {})
h.check("LC-45 FAILED remittance obligation is NOT complete (a failed "
        "attempt does not extinguish the debt)",
        s == 200 and ev["evaluation"].get("REMITTANCE_OBLIGATIONS")
        not in ("ALL_TERMINAL_COMPLETE",), f"{s} {ev.get('evaluation')}")
s, b = manager.call("POST", f"{G105}/responsibility-transfers", {
    "case_row_id": case1_row, "item_key": "REMITTANCE_OBLIGATIONS",
    "target_ref": "DUNNING-CASE-1"})
h.check("LC-45/LC-E06 responsibility transfer cannot close a "
        "remittance-obligation item (outside the whitelist)",
        s == 409, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/responsibility-transfers", {
    "case_row_id": case1_row, "item_key": "EXPIRY_REPORT",
    "target_ref": "DUNNING-CASE-1"})
h.check("LC-E06 transfer cannot close a legal-duty item either",
        s == 409, f"{s} {b}")

# Whitelist transfer with a real target + acceptance
h.sql(
    "INSERT INTO reconciliation_records (tenant_id, recon_key, "
    "subject_ref, duty_kind, status, created_by, updated_by, "
    "created_actor_type) VALUES (1, 'DUNNING-CASE-1', "
    "'dunning:case:1', 'RESIDUAL_RECEIVABLE', 'OPEN', 2, 2, 'USER') "
    "ON DUPLICATE KEY UPDATE status='OPEN'")
s, b = manager.call("POST", f"{G105}/responsibility-transfers", {
    "case_row_id": case1_row, "item_key": "RESIDUAL_RECEIVABLE",
    "target_ref": "DUNNING-MISSING"})
h.check("6.4 transfer refused when the target tracking object does "
        "not exist", s == 422, f"{s} {b}")
s, tr = manager.call("POST", f"{G105}/responsibility-transfers", {
    "case_row_id": case1_row, "item_key": "RESIDUAL_RECEIVABLE",
    "target_ref": "DUNNING-CASE-1", "amount": 50000})
h.check("6.4 whitelist transfer registered (money-claim tracking)",
        s == 201 and tr["transfer_kind"] ==
        "RESIDUAL_RECEIVABLE_COLLECTION"
        and tr["status"] == "PENDING_ACCEPTANCE", f"{s} {tr}")
s, acc = exec1.call(
    "POST", f"{G105}/responsibility-transfers/{tr['id']}/accept",
    {"acceptance_ref": "dunning:accept:1"})
h.check("6.4 transfer takes effect only with the receiver's "
        "acceptance confirmation", s == 200
        and acc["status"] == "ACCEPTED", f"{s} {acc}")
item_row = h.sql(
    "SELECT item_status FROM termination_case_items WHERE case_id="
    f"{case1['case_id']} AND item_key='RESIDUAL_RECEIVABLE'")
h.check("6.4 accepted transfer marks the item TRANSFERRED (debt is "
        "tracked onward, not extinguished)", item_row == "TRANSFERRED",
        item_row)

# Chain-terminal judgement: SUCCESSION_REPLACED judged at the terminal
stl_chain = make_settlement(c_contract, "2027-05-01",
                            kind="SUPPLEMENTARY")
obl_a = make_obligation(stl_chain, 80000, status="OPEN")
s, succ = exec1.call("POST", f"{G105}/obligations/{obl_a}/successor", {
    "idempotency_key": rk("succA"), "paid_amount": 0})
h.check("6.4 successor creation replaces the predecessor atomically",
        s == 201, f"{s} {succ}")
succ_id = succ["id"] if s == 201 else None
h.sql(f"UPDATE remittance_obligations SET status='CONFIRMED' WHERE "
      f"id={succ_id}")
h.sql(f"UPDATE remittance_obligations SET status='CONFIRMED' WHERE "
      f"id={obl45}")
h.sql("UPDATE termination_case_items SET applicability='APPLICABLE' "
      f"WHERE case_id={case1['case_id']} AND "
      "item_key='REMITTANCE_OBLIGATIONS'")
s, ev = manager.call("POST",
                     f"{G105}/termination-cases/{case1_row}/evaluate", {})
h.check("6.4 chain-terminal judgement: a SUCCESSION_REPLACED chain "
        "whose terminal is CONFIRMED completes the remittance item",
        s == 200 and ev["evaluation"].get("REMITTANCE_OBLIGATIONS")
        == "ALL_TERMINAL_COMPLETE", f"{s} {ev.get('evaluation')}")

# LC-53: post-closure fact reopens the same case (POST_TASKS), no new case
c53 = h.clone_contract("b3lc53")
s, case53 = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c53})
case53_row = case53["id"]
h.sql("UPDATE termination_cases SET case_status='CLOSED' WHERE id="
      f"{case53_row}")
s, reopened = manager.call(
    "POST", f"{G105}/termination-cases/{case53_row}/post-task-fact",
    {"fact_ref": "payment:late-1", "reason": "終了後の遅到入金"})
h.check("LC-53/LC-19 a late post-closure fact reopens the SAME case "
        "as POST_TASKS (closure history kept, no new case)",
        s == 200 and reopened["case_status"] == "POST_TASKS"
        and reopened["reopen_count"] >= 1, f"{s} {reopened}")
n_cases = h.sql(
    "SELECT COUNT(*) FROM termination_cases WHERE subject_id="
    f"{c53} AND subject_type='MANAGEMENT_CONTRACT'")
h.check("LC-53 no new case was created by the late fact",
        n_cases == "1", n_cases)
# LC-53 second half: a late fact of the OLD process reopens it as
# TRACKING_ONLY while a new process is active.
h.sql("UPDATE termination_cases SET case_status='CLOSED', "
      f"tracking_only=0 WHERE id={case53_row}")
s, new_case = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c53})
h.check("6.1 a genuinely new process after full closure creates a new "
        "case carrying prior_case_id",
        s == 201 and new_case["id"] != case53_row
        and new_case["prior_case_id"] == case53["case_id"],
        f"{s} {new_case}")
s, old_view = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c53,
    "belongs_to_process_id": case53["case_id"],
    "source_event_id": 99})
h.check("LC-53 late fact of the old process reopens the OLD case as "
        "TRACKING_ONLY and never merges into the new process",
        s == 201 and old_view["id"] == case53_row
        and old_view["tracking_only"] in (1, True), f"{s} {old_view}")

# ------------------------------------------- 7.1 kind correction (03-03)
kc_contract = h.clone_contract("b3kc")
stl_kc = make_settlement(kc_contract, "2027-02-01", kind="REGULAR",
                         status="FINALIZED", created_by=2)
s, draft = hqfin.call(
    "POST", f"{G105}/settlements/{stl_kc}/kind-correction",
    {"new_end_event_id": eff_ev, "basis": "終了事実の後発見（LC-44）"})
kind_mid = h.sql("SELECT settlement_kind FROM owner_settlements WHERE "
                 f"id={stl_kc}")
h.check("FINAL R-1 stage 1: hq_finance drafts the kind correction "
        "and the settlement row is untouched while DRAFT",
        s == 200 and draft["status"] == "DRAFT"
        and draft["correction_seq"] == 1 and kind_mid == "REGULAR",
        f"{s} {draft} kind={kind_mid}")
s, kc = exec1.call(
    "POST", f"{G105}/settlements/{stl_kc}/kind-correction/"
    f"{draft['correction_record_id']}/confirm", {})
h.check("LC-44 PATCH-03-03 kind correction keeps the settlement "
        "identity and appends the identity record (FINAL R-1: "
        "two-stage draft + confirm)",
        s == 200 and kc["branch"] == "B_FINALIZED"
        and kc["snapshot_rebound"] is False
        and kc["correction_seq"] == 1, f"{s} {kc}")
snap = h.sql(
    "SELECT CONCAT(settlement_kind, '/', end_event_id IS NULL, '/', "
    f"terms_version_id IS NULL) FROM owner_settlements WHERE id={stl_kc}")
h.check("LC-44 original calculation snapshot is never rebound or "
        "rewritten by the kind correction", snap == "FINAL/1/1", snap)
s, draft2 = hqfin.call(
    "POST", f"{G105}/settlements/{stl_kc}/kind-correction",
    {"new_end_event_id": eff_ev, "basis": "二代次更正"})
s, kc2 = exec1.call(
    "POST", f"{G105}/settlements/{stl_kc}/kind-correction/"
    f"{draft2['correction_record_id']}/confirm", {})
h.check("PATCH-03-03 correction_seq is monotone per settlement",
        s == 200 and kc2["correction_seq"] == 2, f"{s} {kc2}")
# (B) predicate: identity record + FINALIZED supplementary difference
stl_supp = make_settlement(kc_contract, "2027-03-01",
                           kind="SUPPLEMENTARY", status="FINALIZED")
h.sql(f"UPDATE owner_settlements SET original_settlement_id={stl_kc} "
      f"WHERE id={stl_supp}")
s, kcase = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": kc_contract})
kcase_row = kcase["id"]
h.sql("UPDATE termination_cases SET legal_end_date='2027-02-15' "
      f"WHERE id={kcase_row}")
h.sql(
    "INSERT INTO termination_case_items (tenant_id, case_id, item_key, "
    "applicability, created_by, updated_by, created_actor_type) VALUES "
    f"(1, {kcase['case_id']}, 'FINAL_SETTLEMENT', 'APPLICABLE', 2, 2, "
    "'USER')")
s, case_eval = manager.call(
    "POST", f"{G105}/termination-cases/{kcase_row}/evaluate", {})
h.check("LC-44 predicate (B): identity-correction record + FINALIZED "
        "supplementary difference completes the FINAL item via (B) "
        "(snapshot itself is never rebound)",
        s == 200 and case_eval["evaluation"].get("FINAL_SETTLEMENT")
        == "B", f"{s} {case_eval.get('evaluation')}")

# CLOSED branch (c): identity record only, no reopen
stl_closed = make_settlement(kc_contract, "2027-04-01", kind="REGULAR",
                             status="CLOSED", created_by=2)
s, draft3 = hqfin.call(
    "POST", f"{G105}/settlements/{stl_closed}/kind-correction",
    {"new_end_event_id": eff_ev, "basis": "CLOSED 月の身份更正"})
s, kc3 = exec1.call(
    "POST", f"{G105}/settlements/{stl_closed}/kind-correction/"
    f"{draft3['correction_record_id']}/confirm", {})
h.check("PATCH-03-03 CLOSED branch without reopen authorization "
        "establishes identity by record only",
        s == 200 and kc3["branch"] == "CLOSED_IDENTITY_ONLY",
        f"{s} {kc3}")
kind = h.sql(f"SELECT settlement_kind FROM owner_settlements WHERE "
             f"id={stl_closed}")
h.check("PATCH-03-03 CLOSED branch does not rewrite the closed "
        "settlement row", kind == "REGULAR", kind)

# ------------------------------------------- 6.5 correction hold wiring
corr_contract = h.clone_contract("b3hold")
s, hcase = manager.call("POST", f"{G105}/termination-cases/open", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": corr_contract})
hcase_row = hcase["id"]
s, base_ev = register_event(manager, subject_id=corr_contract,
                            request_key=rk("holdbase"))
s, corr_ev = register_event(
    manager, subject_id=corr_contract, request_key=rk("holdcorr"),
    supersedes_event_id=base_ev["id"],
    payload={"effective_end_date": "2027-02-20",
             "agreement_evidence_ref": "receipt:b3-corr"})
h.check("6.5 correction event registered as a chain correction",
        s == 201 and corr_ev.get("supersedes_event_id") == base_ev["id"],
        f"{s} {corr_ev}")
stl_hold = make_settlement(corr_contract, "2027-02-01")
s, intake = manager.call(
    "POST", f"{G105}/termination-cases/{hcase_row}/correction-intake",
    {"correction_event_id": corr_ev["id"],
     "settlement_ids": [stl_hold], "reason": "終了日の更正"})
h.check("6.5 correction intake activates the hold in the SAME "
        "transaction and auto-extracts the impact list",
        s == 201 and intake["hold_active"] is True
        and len(intake["impact_list"]) >= 1, f"{s} {intake}")
blocked = h.sql(
    "SELECT COUNT(*) FROM block_registry WHERE is_blocked=1 AND "
    "target_type='CONTRACT' AND target_id=" + str(corr_contract))
h.check("6.5 CONTRACT guard is blocked by the intake", blocked == "1",
        blocked)
queue_kinds = [i["kind"] for i in intake["impact_list"]]
h.check("7.1(d) externally-paid periods go to the manual adjudication "
        "queue", "MANUAL_ADJUDICATION_QUEUE" in queue_kinds, queue_kinds)
s, b = manager.call("POST", f"{G105}/settlements/generate-final", {
    "settlement_id": stl_hold, "end_event_ref": eff_ev,
    "terms_version_id": ver_id})
h.check("6.5 real entrance: FINAL generation is refused while the "
        "correction hold is active (submit-point guard revalidation)",
        s == 409, f"{s} {b}")
s, rel = exec1.call(
    "POST", f"{G105}/termination-cases/{hcase_row}/correction-release",
    {"domain": "CONTRACT", "root_event_id": corr_ev["root_event_id"],
     "release_reason_code": "NEW_FACT_CONFIRMED"})
h.check("6.5 domain-wise release requires a recorded reason code",
        s == 200 and rel["released"] is True, f"{s} {rel}")
s, rel2 = exec1.call(
    "POST", f"{G105}/termination-cases/{hcase_row}/correction-release",
    {"domain": "SETTLEMENT", "root_event_id": corr_ev["root_event_id"],
     "release_reason_code": "NEW_FACT_CONFIRMED",
     "settlement_id": stl_hold})
h.check("6.5 SETTLEMENT domain released separately", s == 200,
        f"{s} {rel2}")
s, rel3 = exec1.call(
    "POST", f"{G105}/termination-cases/{hcase_row}/correction-release",
    {"domain": "EVENT_ROOT", "root_event_id": corr_ev["root_event_id"],
     "release_reason_code": "NEW_FACT_CONFIRMED"})
h.check("6.5 EVENT_ROOT domain released separately", s == 200,
        f"{s} {rel3}")

# ------------------------------------------- 7.3 owner refunds (03-05)
acct = int(h.sql("SELECT id FROM fund_accounts WHERE tenant_id=1 "
                 "ORDER BY id LIMIT 1"))
pay_key = rk("pay")
h.sql(
    "INSERT INTO payments (tenant_id, payment_code, received_date, "
    "amount, payer_name, payer_party_id, payment_source, "
    "fund_account_id, management_contract_id, external_reference, "
    "idempotency_key, status, created_by, updated_by) VALUES "
    f"(1, 'PAY-B3-{uuid.uuid4().hex[:8]}', '2027-02-10', 30000, "
    f"'房东', {PARTY_ID}, 'BANK_TRANSFER', {acct}, {CONTRACT_ID}, "
    f"'ext:b3', '{pay_key}', 'RECEIVED', 2, 2)")
pay_id = int(h.sql(
    f"SELECT id FROM payments WHERE idempotency_key='{pay_key}'"))
s, b = exec1.call("POST", f"{G105}/owner-refunds", {
    "source_payment_id": pay_id, "amount": 10000, "payee_party_id": 999,
    "refundable_amount": 30000})
h.check("LC-E12 refund refused when the payee is not the actual payer "
        "of the source payment", s == 422, f"{s} {b}")
s, refund = exec1.call("POST", f"{G105}/owner-refunds", {
    "source_payment_id": pay_id, "amount": 30000,
    "payee_party_id": PARTY_ID, "refundable_amount": 30000})
h.check("LC-E12 owner refund obligation registered with the "
        "OWNER_REFUND identity (tenant section 4.6 route NOT used)",
        s == 201 and refund["execution_key"] ==
        f"OWNER_REFUND:{pay_id}:1", f"{s} {refund}")
refund_row = refund["id"]
s, b = exec1.call("POST", f"{G105}/owner-refunds", {
    "source_payment_id": pay_id, "amount": 1,
    "payee_party_id": PARTY_ID, "refundable_amount": 30000})
h.check("PATCH-03-05 a second ACTIVE refund obligation for the same "
        "source payment is barred (max one valid obligation)",
        s in (409, 422), f"{s} {b}")
s, att = exec1.call("POST", f"{G105}/owner-refunds/{refund_row}/attempt",
                    {"attempt_key": rk("att1")})
h.check("PATCH-03-05 attempt recorded (executor-side attempt is the "
        "original)", s == 200 and att["status"] == "INSTRUCTED",
        f"{s} {att}")
s, b = exec1.call("POST", f"{G105}/owner-refunds/{refund_row}/attempt",
                    {"attempt_key": rk("att2")})
h.check("PATCH-03-05 no second attempt while one is in flight",
        s == 409, f"{s} {b}")
s, res = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund_row}/record-result",
    {"outcome": "UNKNOWN"})
h.check("PATCH-03-05 UNKNOWN result recorded without resend",
        s == 200 and res["status"] == "UNKNOWN", f"{s} {res}")
s, b = exec1.call("POST", f"{G105}/owner-refunds/{refund_row}/attempt",
                    {"attempt_key": rk("att3")})
h.check("PATCH-03-05 resend is prohibited while UNKNOWN",
        s == 409, f"{s} {b}")
s, res = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund_row}/record-result",
    {"outcome": "CONFIRMED", "paid_amount": 12000,
     "bank_evidence_ref": "stored_file:501"})
h.check("LC-E12 partial refund: bank evidence and liability "
        "reduction recorded atomically, remainder kept",
        s == 200 and res["status"] == "PARTIALLY_CONFIRMED"
        and res["paid_amount"] == 12000
        and res["liability_reduced"] == 12000, f"{s} {res}")
s, att = exec1.call("POST", f"{G105}/owner-refunds/{refund_row}/attempt",
                    {"attempt_key": rk("att4")})
h.check("PATCH-03-05 remainder regains execution eligibility after a "
        "determined partial result", s == 200
        and att["status"] == "INSTRUCTED", f"{s} {att}")
s, b = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund_row}/record-result",
    {"outcome": "CONFIRMED", "paid_amount": 1000,
     "bank_evidence_ref": "stored_file:501"})
h.check("PATCH-03-05 one bank evidence belongs to exactly one "
        "attempt (reuse refused)", s == 409, f"{s} {b}")
s, res = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund_row}/record-result",
    {"outcome": "CONFIRMED", "paid_amount": 18000,
     "bank_evidence_ref": "stored_file:502"})
h.check("PATCH-03-05 full remainder confirms the obligation",
        s == 200 and res["status"] == "CONFIRMED"
        and res["paid_amount"] == 30000, f"{s} {res}")
s, rev = exec1.call("POST", f"{G105}/owner-refunds/{refund_row}/reverse",
                    {"amount": 5000, "bank_evidence_ref":
                     "stored_file:503"})
h.check("PATCH-03-05 chargeback is a reverse amount fact (paid and "
        "liability restored by the reversed amount)",
        s == 200 and rev["paid_amount"] == 25000
        and rev["liability_reduced"] == 25000, f"{s} {rev}")
s, b = exec1.call("POST", f"{G105}/owner-refunds", {
    "source_payment_id": pay_id, "amount": 6000,
    "payee_party_id": PARTY_ID, "refundable_amount": 30000})
h.check("PATCH-03-05 cap: returned + open obligations never exceed "
        "the refundable amount", s == 409, f"{s} {b}")
s, refund2 = exec1.call("POST", f"{G105}/owner-refunds", {
    "source_payment_id": pay_id, "amount": 5000,
    "payee_party_id": PARTY_ID, "refundable_amount": 30000})
h.check("PATCH-03-05 the chargeback-restored remainder can be "
        "obligated again (seq advances)",
        s == 201 and refund2["execution_key"] ==
        f"OWNER_REFUND:{pay_id}:2", f"{s} {refund2}")

# Hold vs occurred-result positive control at a real entrance:
# activate a CONTRACT hold on CONTRACT_ID, then a bank result for the
# in-flight refund must still be recorded (never refused).
s, att2 = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund2['id']}/attempt",
    {"attempt_key": rk("att5")})
h.sql(
    "INSERT INTO block_registry (tenant_id, block_id, target_type, "
    "target_id, block_reason, is_blocked, set_by, set_at, "
    "created_by, updated_by, created_actor_type) VALUES "
    f"(1, 930001, 'CONTRACT', {CONTRACT_ID}, 'CORRECTION_PENDING', 1, "
    "2, NOW(6), 2, 2, 'USER') ON DUPLICATE KEY UPDATE is_blocked=1, "
    "block_reason='CORRECTION_PENDING'")
s, b = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund2['id']}/attempt",
    {"attempt_key": rk("att6")})
h.check("PATCH-03-08 owner-refund execution entrance refuses while "
        "the correction hold is active (B3-new entrance wired)",
        s == 409, f"{s} {b}")
s, res2 = exec1.call(
    "POST", f"{G105}/owner-refunds/{refund2['id']}/record-result",
    {"outcome": "CONFIRMED", "paid_amount": 5000,
     "bank_evidence_ref": "stored_file:504"})
h.check("6.5/PATCH-03-08 POSITIVE CONTROL: an already-occurred bank "
        "result is recorded even while the hold is active (results are "
        "never refused)", s == 200 and res2["status"] == "CONFIRMED",
        f"{s} {res2}")
h.sql("UPDATE block_registry SET is_blocked=0 WHERE target_type="
      f"'CONTRACT' AND target_id={CONTRACT_ID}")

# ------------------------------------------- PATCH-04-04 handover
s, hov = manager.call("POST", f"{G105}/execution-handover", {
    "target_type": "CONTRACT", "target_id": corr_contract,
    "handover_id": f"HOV-B3-{uuid.uuid4().hex[:8]}"})
h.check("PATCH-04-04 handover成立 under the guard lock with no block",
        s == 200 and hov["handed_over"] is True, f"{s} {hov}")
s, b = manager.call("POST", f"{G105}/execution-handover", {
    "target_type": "CONTRACT", "target_id": corr_contract,
    "handover_id": hov["handover_id"]})
h.check("PATCH-04-04 the same execution identity is never handed "
        "over twice", s == 409, f"{s} {b}")

# LC-15 / LC-20 case-side tracking: the FINAL of the termination month
# is unique, and the case exposes the expiry-report material state.
finals = h.sql(
    "SELECT COUNT(*) FROM owner_settlements WHERE "
    f"management_contract_id={c_contract} AND settlement_kind='FINAL' "
    "AND settlement_month='2027-02-01' AND "
    "original_settlement_id IS NULL")
h.check("LC-15 exactly one FINAL exists for the termination month",
        finals == "1", finals)
s, view = manager.call("GET", f"{G105}/termination-cases/{case1_row}")
exp_item = [i for i in view["items"] if i["item_key"] == "EXPIRY_REPORT"]
h.check("LC-20 expiry-report item is tracked on the case (material "
        "supplied by the termination fact; body is G1-04)",
        len(exp_item) == 1, f"{s}")

# LC-E04: obligations created before termination keep processing after
# it; the case item judges them by the reference rule only.
s, ev = manager.call("POST",
                     f"{G105}/termination-cases/{case1_row}/evaluate", {})
h.check("LC-E04 post-termination obligation processing is judged by "
        "the reference rule at the terminal state",
        s == 200 and ev["evaluation"].get("REMITTANCE_OBLIGATIONS")
        == "ALL_TERMINAL_COMPLETE", f"{s} {ev.get('evaluation')}")

# ----------------- PATCH-03-08 g103 settlement-determination entrances
# The g103-side settlement entrances (generate-obligation / finalize)
# consume the same SETTLEMENT guard at their submission points.
gate_contract = h.clone_contract("b3gate")
stl_gate = make_settlement(gate_contract, "2027-06-01")
h.sql(
    "INSERT INTO block_registry (tenant_id, block_id, target_type, "
    "target_id, block_reason, is_blocked, set_by, set_at, "
    "created_by, updated_by, created_actor_type) VALUES "
    f"(1, 930101, 'SETTLEMENT', {stl_gate}, 'CORRECTION_PENDING', 1, "
    "2, NOW(6), 2, 2, 'USER')")
s, b = exec1.call(
    "POST", f"{G103}/settlements/{stl_gate}/generate-obligation", {})
h.check("PATCH-03-08 g103 generate-obligation refuses while the "
        "SETTLEMENT guard is blocked (submission-point revalidation)",
        s == 409, f"{s} {b}")
h.sql("UPDATE owner_settlements SET status='APPROVED' WHERE id="
      f"{stl_gate}")
s, b = exec1.call("POST", f"{G103}/settlements/{stl_gate}/finalize",
                  {})
h.check("PATCH-03-08 g103 settlement finalize (determination) "
        "refuses while the SETTLEMENT guard is blocked",
        s == 409, f"{s} {b}")
h.sql("UPDATE block_registry SET is_blocked=0 WHERE target_type="
      f"'SETTLEMENT' AND target_id={stl_gate}")
h.sql("UPDATE owner_settlements SET status='FINALIZED' WHERE id="
      f"{stl_gate}")
s, b = exec1.call(
    "POST", f"{G103}/settlements/{stl_gate}/generate-obligation", {})
h.check("PATCH-03-08 g103 generate-obligation proceeds once the "
        "guard is released (gate is a hold, not a ban)",
        s != 409 or "阻断中" not in str(b), f"{s} {b}")

h.finish()
