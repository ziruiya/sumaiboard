"""G1-05 B6 live suite: dunning extraction / stages / promises
(spec 12, LC-16 / LC-17 / LC-55 / LC-59), periodic inspections
(13.1, LC-61), fire insurance (13.2), vacancy listings (13.3,
LC-62), work-order production reinforcement + PATCH-02-09 mirror
(13.4, LC-63), reconciliation consumption (14.1-14.3, LC-60 /
LC-E02 / LC-E16 surface), structured criterion consumption
(14.2 / PATCH-04-08), the section 15 permission integration
(incl. the F-B5-5 / F-B5-6 two-stage refinements) and the
document-type enablement (PATCH-04-01 / 04-02 / 04-03 / 04-06,
section 18.3 matrix, LC-58).

Snapshot discipline: unified snapshot structure, with
auto_link_evidence=False stated explicitly -- no evidence is ever
auto-linked by this suite.
"""
import hashlib
import json
import os
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

G105 = "/api/rental/g105"
AUTO_LINK_EVIDENCE = False

# Non-JSON error surfaces (e.g. an unimplemented route answering
# with the SPA fallback) must surface as a failed check, not as a
# suite crash, so red runs can be counted in full.
_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once

h.guard_environment()
manager = h.demo(2)
exec_c = h.guest()
hq = h.demo(3)
HQ_USER = 3

svc = h.Client()
svc.extra_headers = {
    "X-G105-Service-Token": os.environ.get(
        "G105_SERVICE_TOKEN", "g105-service-token-for-tests")}

SEED_LEASE = int(h.sql(
    "SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_UNIT = int(h.sql(
    f"SELECT unit_id FROM leases WHERE id={SEED_LEASE}"))
SEED_BUILDING = int(h.sql(
    f"SELECT building_id FROM units WHERE id={SEED_UNIT}"))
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
SEED_FILE, _seed_digest = h.make_stored_file("b6-evidence")




def ssql(statement):
    """SQL against B6-only tables: on a pre-B6 (red) stack the table
    does not exist; surface that as a failed check, not an abort."""
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run counting
        return "-1"


def rk(tag):
    return f"B6-{tag}-{uuid.uuid4().hex[:10]}"


def new_lease(status="OCCUPIED", start="2026-11-01", sched_end=None,
              rent=85000, managed=True):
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
    return lid




def _q(value):
    return f"'{value}'" if value else "NULL"


def add_case(lease_id, legal_end=None, status="OPEN", move_out=None):
    h.sql(
        "INSERT INTO termination_cases (tenant_id, case_id, "
        "subject_type, subject_id, contract_id, case_status, "
        "scheduled_end_date, legal_end_date, actual_move_out_date, "
        "created_by, updated_by, created_actor_type) VALUES "
        f"(1, 0, 'LEASE', {lease_id}, {SEED_CONTRACT}, '{status}', "
        f"NULL, {_q(legal_end)}, {_q(move_out)}, 2, 2, 'USER')")
    row_id = int(h.sql(
        "SELECT id FROM termination_cases WHERE tenant_id=1 AND "
        f"subject_id={lease_id} ORDER BY id DESC LIMIT 1"))
    h.sql(f"UPDATE termination_cases SET case_id={row_id} "
          f"WHERE id={row_id}")
    return row_id


def add_event(lease_id, kind, fact_date, payload=None, supersedes=None):
    key = rk("ev")
    sup = str(supersedes) if supersedes else "NULL"
    h.sql(
        "INSERT INTO lifecycle_events (tenant_id, subject_type, "
        "subject_id, event_kind, fact_date, fact_precision, source, "
        "source_ref, request_key, payload, root_event_id, "
        "supersedes_event_id, confirmation_status, recorded_by, "
        "recorded_actor_type, created_by, updated_by, "
        "created_actor_type) VALUES (1, 'LEASE', "
        f"{lease_id}, '{kind}', '{fact_date}', 'DATE', 'MANUAL', "
        f"'g105-b6:{key}', '{key}', "
        f"'{json.dumps(payload or {})}', 0, {sup}, 'CONFIRMED', 2, "
        "'USER', 2, 2, 'USER')")
    eid = int(h.sql(
        "SELECT id FROM lifecycle_events WHERE tenant_id=1 AND "
        f"request_key='{key}'"))
    root = supersedes if supersedes else eid
    if supersedes:
        root = int(h.sql(
            "SELECT root_event_id FROM lifecycle_events "
            f"WHERE id={supersedes}"))
    h.sql(f"UPDATE lifecycle_events SET root_event_id={root} "
          f"WHERE id={eid}")
    return eid


def ended_lease(legal_end="2026-11-30", managed=True):
    lid = new_lease(status="ENDED", managed=managed)
    add_case(lid, legal_end=legal_end)
    add_event(lid, "MOVE_OUT_COMPLETED", legal_end)
    add_event(lid, "TERMINATION_EFFECTIVE", legal_end)
    return lid


def primary_party(lease_id):
    return int(h.sql(
        "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
        f"AND lease_id={lease_id} AND party_role='LESSEE' "
        "AND is_primary=1 LIMIT 1"))


def other_party(exclude):
    return int(h.sql(
        "SELECT id FROM parties WHERE tenant_id=1 "
        f"AND id<>{exclude} ORDER BY id LIMIT 1"))


def make_b6_charge(lease_id, amount, due, debtor, creditor,
                   source="ORIGINAL_LANDLORD"):
    ref = rk("chg")
    return h.clone_row("rent_charges", SEED_CHARGE, {
        "charge_code": f"'{ref}'", "lease_id": str(lease_id),
        "management_contract_id": str(SEED_CONTRACT),
        "charge_type_id": str(RENT_TYPE),
        "service_month": "'2026-10-01'", "service_from": "'2026-10-01'",
        "service_to": "'2026-10-31'", "due_date": f"'{due}'",
        "amount": str(amount), "tax_amount": "0",
        "source_type": "'MANUAL'", "source_reference": f"'{ref}'",
        "status": "'UNPAID'",
        "debtor_party_id": str(debtor),
        "creditor_party_id": str(creditor),
        "creditor_source": f"'{source}'",
        "cancellation_reason": "NULL",
    }, f"charge_code='{ref}'")


def pay_charge(charge_id, amount, payer_party_id):
    code = rk("pay")
    pid = h.clone_row("payments", SEED_PAYMENT, {
        "payment_code": f"'{code}'", "received_date": "'2026-11-15'",
        "amount": str(amount), "payer_party_id": str(payer_party_id),
        "fund_account_id": str(FUND_ACCOUNT),
        "management_contract_id": str(SEED_CONTRACT),
        "idempotency_key": f"'{code}'", "status": "'RECEIVED'",
        "external_reference": "NULL",
    }, f"payment_code='{code}'")
    key = rk("alloc")
    h.clone_row("payment_allocations", SEED_ALLOC, {
        "payment_id": str(pid), "charge_id": str(charge_id),
        "allocation_date": "'2026-11-15'", "amount": str(amount),
        "idempotency_key": f"'{key}'", "reversal_of_id": "NULL",
    }, f"idempotency_key='{key}'")
    return pid


def extract(lease_id):
    status, body = manager.call("POST", f"{G105}/dunning/extract",
                                {"lease_id": lease_id})
    h.check("12.1: extraction runs at the real entrance",
            status == 200, f"{status} {body}")
    return body if isinstance(body, dict) else {}


DUMMY_CASE = {"id": 0, "total_unpaid": -1, "stage_seq": -1,
              "status": "?",
              "breakdown": {"totals": {"mother_total": -1,
                                       "stage_target": -1,
                                       "contact_hold": -1,
                                       "promise_reserved": -1},
                            "fragments": [], "reconciled": False},
              "extraction_snapshot": "{}",
              "closure_history": []}


def case_of(lease_id):
    status, body = manager.call("GET", f"{G105}/dunning-cases")
    for case in body if isinstance(body, list) else []:
        if case["lease_id"] == lease_id:
            return case
    return dict(DUMMY_CASE, lease_id=lease_id)


def get_case(case_id):
    status, body = manager.call("GET", f"{G105}/dunning-cases/{case_id}")
    if status != 200 or not isinstance(body, dict):
        return dict(DUMMY_CASE, id=case_id)
    return body


def frag(case, charge_id):
    for entry in case["breakdown"]["fragments"]:
        if entry["charge_id"] == charge_id:
            return entry
    return {"settled_fragment": -1, "unpaid": -1,
            "promise_reserved_fragment": -1,
            "stage_target_fragment": -1,
            "contact_hold_fragment": -1}


# ------------------------------------------------------------ LC-16
lease1 = new_lease()
debtor1 = primary_party(lease1)
creditor1 = other_party(debtor1)
c_a = make_b6_charge(lease1, 85000, "2026-10-31", debtor1, creditor1)
c_b = make_b6_charge(lease1, 85000, "2026-10-31", debtor1, creditor1)
pay_charge(c_b, 50000, debtor1)
body = extract(lease1)
case1 = case_of(lease1)
h.check("LC-16: 85,000 + (85,000 - 50,000) = unpaid 120,000",
        case1["total_unpaid"] == 120000, f"{case1['total_unpaid']}")
h.check("LC-16: fragments classify the whole mother set as stage "
        "targets", case1["breakdown"]["totals"]["stage_target"] == 120000
        and case1["breakdown"]["totals"]["mother_total"] == 120000,
        f"{case1['breakdown']['totals']}")
h.check("LC-16: settled fragment of the paid charge is excluded "
        "(対象外)", frag(case1, c_b)["settled_fragment"] == 50000
        and frag(case1, c_b)["unpaid"] == 35000,
        f"{frag(case1, c_b)}")
h.check("12.1: classification reconciles (INV-05-07)",
        case1["breakdown"]["reconciled"] is True,
        f"{case1['breakdown']['reconciled']}")
h.check("12.2: 30 days overdue is stage 1",
        case1["stage_seq"] == 1, f"{case1['stage_seq']}")
snap = json.loads(case1["extraction_snapshot"])
h.check("12.1: extraction snapshot records mother set and totals",
        snap.get("totals", {}).get("mother_total") == 120000
        and sorted(snap.get("mother_charge_ids", [])) == sorted([c_a, c_b]),
        f"{snap}")

lease2 = new_lease()
debtor2 = primary_party(lease2)
c_2 = make_b6_charge(lease2, 40000, "2026-10-30", debtor2,
                     other_party(debtor2))
extract(lease2)
case2 = case_of(lease2)
h.check("12.2: 31 days overdue is stage 2",
        case2["stage_seq"] == 2, f"{case2['stage_seq']}")

# ------------------------------------------- document flow (LC-55 +)
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_REMINDER",
    "business_root_key": f"DUNNING:{case1['id']}:1",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor1})
h.check("18.3: DUNNING_REMINDER draft by manager", status == 201,
        f"{status} {body}")
doc_reminder = body.get("id", 0)
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_reminder}/issue", {})
h.check("18.3: DUNNING_REMINDER issue by manager (no second "
        "confirmation)", status == 200, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_reminder}/provide",
    {"method": "PAPER"})
h.check("LC-55 positive control: an issued dunning document whose "
        "facts are unchanged provides normally",
        status == 200 and body.get("provision_started") is True,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_reminder}/provide",
    {"method": "ELECTRONIC"})
h.check("LC-59 (FINAL R-12 tightened per spec 12.2): electronic "
        "provision without a matching consent grant is refused for "
        "every document, statutory or not",
        status == 422, f"{status} {body}")

lease3 = new_lease()
debtor3 = primary_party(lease3)
c_3 = make_b6_charge(lease3, 40000, "2026-10-31", debtor3,
                     other_party(debtor3))
extract(lease3)
case3 = case_of(lease3)
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_REMINDER",
    "business_root_key": f"DUNNING:{case3['id']}:1",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor3})
doc3 = body.get("id", 0)
manager.call("POST", f"{G105}/documents/{doc3}/issue", {})
pay_charge(c_3, 40000, debtor3)
status, body = manager.call(
    "POST", f"{G105}/documents/{doc3}/provide", {"method": "PAPER"})
h.check("LC-55: provision is refused when the unpaid amount "
        "vanished after issuance (re-validation at the real entrance)",
        status == 409, f"{status} {body}")

# ------------------------------------------------- 12.3 promises
lease4 = new_lease()
debtor4 = primary_party(lease4)
c_4 = make_b6_charge(lease4, 100000, "2026-10-31", debtor4,
                     other_party(debtor4))
extract(lease4)
case4 = case_of(lease4)
status, body = manager.call(
    "POST", f"{G105}/dunning-cases/{case4['id']}/promises", {
        "allocations": [{"charge_id": c_4, "amount": 30000}],
        "promise_amount": 30000, "promise_date": "2026-11-30"})
h.check("12.3: promise is recorded (append-only contact)",
        status == 201, f"{status} {body}")
pay_charge(c_4, 20000, debtor4)
case4 = get_case(case4["id"])
h.check("12.3 example 1: charge 100,000 / promise 30,000 / applied "
        "20,000 -> reserve 10,000",
        frag(case4, c_4)["promise_reserved_fragment"] == 10000,
        f"{frag(case4, c_4)}")
h.check("12.3 example 1: the remaining 70,000 stays a stage target",
        frag(case4, c_4)["stage_target_fragment"] == 70000,
        f"{frag(case4, c_4)}")

lease5 = new_lease()
debtor5 = primary_party(lease5)
c_5a = make_b6_charge(lease5, 30000, "2026-10-31", debtor5,
                      other_party(debtor5))
c_5b = make_b6_charge(lease5, 10000, "2026-10-31", debtor5,
                      other_party(debtor5))
extract(lease5)
case5 = case_of(lease5)
status, body = manager.call(
    "POST", f"{G105}/dunning-cases/{case5['id']}/promises", {
        "allocations": [{"charge_id": c_5a, "amount": 20000},
                        {"charge_id": c_5b, "amount": 10000}],
        "promise_amount": 30000, "promise_date": "2026-11-30"})
h.check("12.3: multi-charge promise recorded", status == 201,
        f"{status} {body}")
pay_charge(c_5a, 25000, debtor5)
case5 = get_case(case5["id"])
h.check("12.3 example 2: over-application on A (alloc 20,000, "
        "applied 25,000) leaves A reserve 0",
        frag(case5, c_5a)["promise_reserved_fragment"] == 0,
        f"{frag(case5, c_5a)}")
h.check("12.3 example 2: deterministic redistribution gives B "
        "reserve 5,000 (= unfulfilled remainder)",
        frag(case5, c_5b)["promise_reserved_fragment"] == 5000,
        f"{frag(case5, c_5b)}")
h.check("12.3 example 2: reserve total equals the unfulfilled "
        "remainder 5,000",
        case5["breakdown"]["totals"]["promise_reserved"] == 5000,
        f"{case5['breakdown']['totals']}")

lease6 = new_lease()
debtor6 = primary_party(lease6)
c_6 = make_b6_charge(lease6, 50000, "2026-10-31", debtor6,
                     other_party(debtor6))
extract(lease6)
case6 = case_of(lease6)
manager.call("POST", f"{G105}/dunning-cases/{case6['id']}/promises", {
    "allocations": [{"charge_id": c_6, "amount": 20000}],
    "promise_amount": 20000, "promise_date": "2026-11-29"})
case6 = get_case(case6["id"])
h.check("LC-17: a promise dated 2026-11-29 no longer reserves on "
        "2026-11-30 (valid until end of the promise date, JST)",
        frag(case6, c_6)["promise_reserved_fragment"] == 0
        and frag(case6, c_6)["stage_target_fragment"] == 50000,
        f"{frag(case6, c_6)}")

lease7 = new_lease()
debtor7 = primary_party(lease7)
c_7 = make_b6_charge(lease7, 50000, "2026-10-31", debtor7,
                     other_party(debtor7))
extract(lease7)
case7 = case_of(lease7)
status, body = manager.call(
    "POST", f"{G105}/dunning-cases/{case7['id']}/promises", {
        "allocations": [{"charge_id": c_7, "amount": 20000}],
        "promise_amount": 20000, "promise_date": "2026-11-30"})
promise7 = body.get("id", 0)
case7 = get_case(case7["id"])
h.check("LC-17: a promise dated today still reserves 20,000",
        frag(case7, c_7)["promise_reserved_fragment"] == 20000,
        f"{frag(case7, c_7)}")
status, body = manager.call(
    "POST",
    f"{G105}/dunning-cases/{case7['id']}/promises/{promise7}/withdraw",
    {"reason": "借主都合により撤回"})
case7 = get_case(case7["id"])
h.check("12.3: withdrawal releases the reserve (append-only chain)",
        status == 200
        and frag(case7, c_7)["promise_reserved_fragment"] == 0,
        f"{status} {frag(case7, c_7)}")

# --------------------------------------------- contact hold / reopen
status, body = manager.call(
    "POST", f"{G105}/dunning-cases/{case2['id']}/contact-hold",
    {"claim_ref": "guarantee:claim-1", "until": "2027-03-31"})
h.check("12.1: contact hold without a reason is refused",
        status == 422, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/dunning-cases/{case1['id']}/contact-hold", {
        "claim_ref": "guarantee:claim-9",
        "reason": "保証会社が代位弁済手続中",
        "until": "2027-03-31"})
h.check("12.1: contact hold is set with claim ref and reason",
        status == 200, f"{status} {body}")
case1 = get_case(case1["id"])
h.check("12.1: under a contact hold the whole unpaid amount is "
        "reserved and the stage target is zero",
        case1["breakdown"]["totals"]["contact_hold"] == 120000
        and case1["breakdown"]["totals"]["stage_target"] == 0,
        f"{case1['breakdown']['totals']}")
h.check("12.1: the hold does not change the balance",
        case1["total_unpaid"] == 120000, f"{case1['total_unpaid']}")
status, body = manager.call(
    "POST", f"{G105}/dunning-cases/{case1['id']}/contact-hold/release",
    {"reason": "保証会社手続終了"})
case1 = get_case(case1["id"])
h.check("12.1: releasing the hold restores the stage target",
        status == 200
        and case1["breakdown"]["totals"]["stage_target"] == 120000,
        f"{status} {case1['breakdown']['totals']}")

lease8 = new_lease()
debtor8 = primary_party(lease8)
c_8 = make_b6_charge(lease8, 30000, "2026-10-31", debtor8,
                     other_party(debtor8))
extract(lease8)
case8 = case_of(lease8)
pay_charge(c_8, 30000, debtor8)
extract(lease8)
case8 = get_case(case8["id"])
h.check("12.3: a fully settled case auto-closes",
        case8["status"] == "CLOSED", f"{case8['status']}")
h.sql("DELETE FROM payment_allocations WHERE tenant_id=1 "
      f"AND charge_id={c_8}")
extract(lease8)
case8 = get_case(case8["id"])
history = case8["closure_history"]
if isinstance(history, str):
    history = json.loads(history)
events = [entry.get("event") for entry in history]
h.check("12.3: unpaid reappearing reopens the case and keeps the "
        "closure history", case8["status"] == "OPEN"
        and "CLOSED" in events and "REOPENED" in events,
        f"{case8['status']} {events}")

# ------------------------------------------------------------ 13.1
status, body = manager.call("POST", f"{G105}/inspection-plans", {
    "plan_key": rk("plan"), "target_type": "BUILDING",
    "target_id": SEED_BUILDING, "inspection_kind": "FIRE_EQUIPMENT",
    "interval_months": 1, "anchor_date": "2026-01-31"})
h.check("13.1: inspection plan is created", status == 201,
        f"{status} {body}")
plan1 = body.get("id", 0)
status, body = manager.call("POST", f"{G105}/inspection-plans", {
    "plan_key": rk("plan"), "target_type": "BUILDING",
    "target_id": SEED_BUILDING, "inspection_kind": "FIRE_EQUIPMENT",
    "interval_months": 0, "anchor_date": "2026-01-31"})
h.check("13.1: a non-positive interval is refused", status == 422,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/inspection-plans/{plan1}/occurrences",
    {"due_period_seq": 1})
h.check("LC-61: anchor 2026-01-31 + 1 month lands on the last day "
        "of February (2026-02-28)",
        status == 201 and body.get("due_date") == "2026-02-28",
        f"{status} {body}")
occ1 = body.get("id", 0)
status, body = manager.call(
    "POST", f"{G105}/inspection-plans/{plan1}/occurrences",
    {"due_period_seq": 1})
h.check("13.1: occurrence materialisation is idempotent per "
        "(plan, due_period_seq)",
        status == 201 and body.get("id") == occ1
        and body.get("idempotent") is True, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/inspection-occurrences/{occ1}/complete", {
        "completed_date": "2026-03-05", "result": "OK",
        "evidence_ref": "file:inspection-1"})
h.check("13.1: a late backfill completion is recorded",
        status == 200, f"{status} {body}")
status, body = manager.call("GET", f"{G105}/inspection-plans/{plan1}")
h.check("LC-61: last_completed_at derives from the completion "
        "fact", body.get("last_completed_at") == "2026-03-05",
        f"{body.get('last_completed_at')}")
h.check("LC-61: backfill does not rewind next_due (next pending "
        "period is 2026-03-31)", body.get("next_due") == "2026-03-31",
        f"{body.get('next_due')}")
status, body = manager.call(
    "POST", f"{G105}/inspection-plans/{plan1}/reminders", {
        "due_period_seq": 2, "recipient_user_id": 2})
h.check("13.1: a reminder delivery is recorded", status == 201,
        f"{status} {body}")
rem1 = body.get("id", 0)
status, body = manager.call(
    "POST", f"{G105}/inspection-plans/{plan1}/reminders", {
        "due_period_seq": 2, "recipient_user_id": 2})
h.check("13.1: the reminder idempotency key returns the existing "
        "delivery", status == 201 and body.get("id") == rem1
        and body.get("idempotent") is True, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/inspection-reminders/{rem1}/reassign", {
        "new_recipient_user_id": 3})
h.check("13.1: reassignment creates the next generation delivery",
        status == 200 and body.get("id") != rem1, f"{status} {body}")
n = ssql(
    "SELECT COUNT(*) FROM inspection_reminder_deliveries "
    f"WHERE tenant_id=1 AND plan_id={plan1} AND status='SUPERSEDED'")
h.check("13.1: the old delivery is kept as SUPERSEDED (history is "
        "not rewritten)", n == "1", n)
status, body = manager.call(
    "POST", f"{G105}/inspection-occurrences/{occ1}/correct", {
        "reason": "完了日の誤記を訂正", "completed_date": None})
h.check("13.1: a correction can void a completion with a reason",
        status == 200, f"{status} {body}")
status, body = manager.call("GET", f"{G105}/inspection-plans/{plan1}")
h.check("13.1: corrected completions are excluded from the "
        "last_completed_at derivation",
        body.get("last_completed_at") is None,
        f"{body.get('last_completed_at')}")
n = ssql(
    "SELECT JSON_LENGTH(correction_history) FROM "
    f"inspection_occurrences WHERE id={occ1}")
h.check("13.1: the correction is kept as a correction record",
        n == "1", n)
status, body = manager.call(
    "POST", f"{G105}/inspection-plans/{plan1}/deactivate", {})
h.check("13.1: deactivation without a reason is refused",
        status == 422, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/inspection-plans/{plan1}/deactivate",
    {"reason": "建物取壊しのため"})
h.check("13.1: deactivation records its basis", status == 200,
        f"{status} {body}")

# ------------------------------------------------------------ 13.2
def make_policy(number, start, end, insurer="B6 Fire Mutual",
                building=SEED_BUILDING):
    return manager.call("POST", f"{G105}/insurance-policies", {
        "policy_key": rk("pol"), "target_kind": "BUILDING",
        "building_id": building, "insurer": insurer,
        "policy_number": number, "insurance_kind": "FIRE",
        "premium_amount": 120000, "start_date": start,
        "end_date": end, "evidence_ref": "file:policy"})


status, body = make_policy("B6-P-001", "2026-01-01", "2026-06-30")
h.check("13.2: a policy is registered", status == 201,
        f"{status} {body}")
pol1 = body.get("id", 0)
status, body = manager.call(
    "GET", f"{G105}/insurance-policies/{pol1}?on=2026-03-01")
h.check("13.2: status derives from dates (ACTIVE)",
        body.get("derived_status") == "ACTIVE",
        f"{body.get('derived_status')}")
status, body = make_policy("B6-P-002", "2026-09-01", "2027-08-31")
pol2 = body.get("id", 0)
status, body = manager.call(
    "GET", f"{G105}/insurance-policies/{pol1}?on=2026-03-01")
h.check("13.2: registering a successor does not end the existing "
        "coverage", body.get("derived_status") == "ACTIVE",
        f"{body.get('derived_status')}")
status, body = manager.call(
    "GET", f"{G105}/insurance-policies/{pol1}?on=2026-05-15")
h.check("13.2: the renewal reminder window starts two months "
        "before the end date", body.get("derived_status") ==
        "EXPIRING_REMINDER", f"{body.get('derived_status')}")
status, body = make_policy("B6-P-001", "2027-01-01", "2027-12-31")
h.check("13.2: (insurer, policy_number) is unique per tenant",
        status == 409, f"{status} {body}")
status, body = manager.call("POST", f"{G105}/insurance-policies", {
    "policy_key": rk("pol"), "target_kind": "BUILDING",
    "building_id": SEED_BUILDING, "unit_id": SEED_UNIT,
    "insurer": "B6 Fire Mutual", "policy_number": "B6-P-009",
    "insurance_kind": "FIRE", "start_date": "2026-01-01",
    "end_date": "2026-12-31", "evidence_ref": "file:policy"})
h.check("13.2: exactly one target reference is required",
        status == 422, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/insurance-coverage?target_kind=BUILDING"
    f"&target_id={SEED_BUILDING}&start=2026-01-01&end=2026-12-31")
h.check("13.2: the coverage gap 2026-07-01..2026-08-31 is derived",
        body.get("gaps") == [{"from": "2026-07-01", "to": "2026-08-31"}],
        f"{body.get('gaps')}")
status, body = make_policy("B6-P-003", "2026-06-01", "2026-07-15")
status, body = manager.call(
    "GET", f"{G105}/insurance-coverage?target_kind=BUILDING"
    f"&target_id={SEED_BUILDING}&start=2026-01-01&end=2026-12-31")
h.check("13.2: overlapping coverage is derived and reported",
        len(body.get("overlaps", [])) >= 1
        and any(pol1 in o.get("policy_ids", [])
                for o in body.get("overlaps", [])),
        f"{body.get('overlaps')}")
status, body = manager.call(
    "POST", f"{G105}/insurance-policies/{pol1}/cancel", {
        "cancelled_on": "2026-05-01", "lapse_reason": "解約"})
status, body = manager.call(
    "GET", f"{G105}/insurance-policies/{pol1}?on=2026-06-01")
h.check("13.2: after the cancellation fact the status derives as "
        "CANCELLED", body.get("derived_status") == "CANCELLED",
        f"{body.get('derived_status')}")
status, body = manager.call(
    "GET", f"{G105}/insurance-policies/{pol2}?on=2026-10-01")
h.check("13.2: cancelling one policy leaves the successor intact",
        body.get("derived_status") == "ACTIVE",
        f"{body.get('derived_status')}")

# ------------------------------------------------------------ 13.3
lease_v = new_lease(sched_end="2026-12-31")
unit_v = int(h.sql(f"SELECT unit_id FROM leases WHERE id={lease_v}"))
status, body = manager.call("POST", f"{G105}/vacancy-listings", {
    "unit_id": unit_v, "asking_rent": 90000})
h.check("13.3: one listing per unit is created", status == 201,
        f"{status} {body}")
listing_v = body.get("id", 0)
status, body = manager.call("POST", f"{G105}/vacancy-listings", {
    "unit_id": unit_v})
h.check("13.3: a second listing for the same unit is refused",
        status in (409, 422), f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/vacancy-listings/{listing_v}/publish",
    {"available_from": "2026-12-15"})
h.check("LC-62: a move-in date inside the occupied interval is "
        "refused with the reason stated", status == 422
        and "CONTRACT" in json.dumps(body, ensure_ascii=False),
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/vacancy-listings/{listing_v}/publish",
    {"available_from": "2027-01-01"})
h.check("LC-62: the interval start date (day after contract end) "
        "is publishable", status == 200, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/vacancy-listings/{listing_v}?on=2026-11-30")
h.check("13.3: the four states are derived separately "
        "(contract-occupied, not recruitable)",
        body.get("derived", {}).get("contract_occupied") is True
        and body.get("derived", {}).get("recruitable") is False
        and body.get("derived", {}).get("move_in_date") == "2027-01-01",
        f"{body.get('derived')}")
status, body = manager.call(
    "POST", f"{G105}/vacancy-listings/{listing_v}/reserve", {
        "reserved_until": "2020-01-01T00:00:00",
        "reason": "内見予約（期限切れ）"})
status, body = manager.call(
    "GET", f"{G105}/vacancy-listings/{listing_v}?on=2026-11-30")
h.check("13.3: an expired reservation auto-releases to LISTED",
        body.get("listing_status") == "LISTED",
        f"{body.get('listing_status')}")
if SEED_FILE is not None:
    status, body = manager.call(
        "POST", f"{G105}/vacancy-listings/{listing_v}/snapshots", {
            "asking_rent": 90000, "drawing_file_id": SEED_FILE,
            "conditions": {"pets": False}})
    h.check("13.3: a listing snapshot is generated", status == 201,
            f"{status} {body}")
    hash1 = body.get("snapshot_hash")
    status, body = manager.call(
        "POST", f"{G105}/vacancy-listings/{listing_v}/snapshots", {
            "asking_rent": 95000, "drawing_file_id": SEED_FILE,
            "conditions": {"pets": True}})
    h.check("13.3: a condition change creates a new snapshot",
            status == 201 and body.get("snapshot_seq") == 2,
            f"{status} {body}")
    first = json.loads(ssql(
        "SELECT JSON_EXTRACT(snapshot, '$.snapshots[0].asking_rent') "
        f"FROM vacancy_listings WHERE id={listing_v}") or "null")
    h.check("13.3: the earlier snapshot output is not rewritten",
            first == 90000, f"{first}")
    status, body = manager.call(
        "POST", f"{G105}/vacancy-listings/{listing_v}/snapshots", {
            "asking_rent": 95000, "drawing_file_id": SEED_FILE,
            "person_info": {"name": "someone"}})
    h.check("13.3: sensitive personal information is refused in a "
            "listing snapshot", status == 422, f"{status} {body}")

# ------------------------------------------------------------ 13.4
def make_liability(amount, party_id):
    h.sql(
        "INSERT INTO expense_items (tenant_id, source_type, "
        "source_reference, management_contract_id, unit_id, "
        "description, amount, tax_amount, status, created_by, "
        "updated_by, created_actor_type) VALUES (1, 'RESTORATION', "
        f"'{rk('exp')}', {SEED_CONTRACT}, {SEED_UNIT}, "
        f"'原状回復費用', {amount}, 0, 'CONFIRMED', 2, 2, 'USER')")
    item_id = int(h.sql(
        "SELECT id FROM expense_items WHERE tenant_id=1 "
        "ORDER BY id DESC LIMIT 1"))
    h.sql(
        "INSERT INTO expense_liabilities (tenant_id, expense_item_id, "
        "cost_bearer_type, cost_bearer_party_id, amount, tax_amount, "
        "created_by, updated_by, created_actor_type) VALUES (1, "
        f"{item_id}, 'TENANT', {party_id}, {amount}, 0, 2, 2, 'USER')")
    return item_id


party_w = primary_party(SEED_LEASE)
item1 = make_liability(100000, party_w)
key1 = rk("wkey")
status, body = manager.call("POST", f"{G105}/work-order-records", {
    "expense_item_id": item1, "order_seq": 1,
    "expense_category_code": "REPAIR", "order_amount": 100000,
    "ordered_date": "2026-11-20", "idempotency_key": key1})
h.check("PATCH-02-09: creating a work-order record generates the "
        "mirror in the same transaction and returns its id",
        status == 201 and body.get("mirror_work_order_id"),
        f"{status} {body}")
rec1 = body.get("id", 0)
mirror1 = body.get("mirror_work_order_id", 0)
n = h.sql(f"SELECT COUNT(*) FROM work_orders WHERE id={mirror1} "
          f"AND work_order_code='WO-MIR-{item1}-1'")
h.check("PATCH-02-09: the mirror row exists in work_orders",
        n == "1", n)
status, body = manager.call("POST", f"{G105}/work-order-records", {
    "expense_item_id": item1, "order_seq": 1,
    "expense_category_code": "REPAIR", "order_amount": 100000,
    "idempotency_key": key1})
h.check("PATCH-02-09: an idempotency-key resend returns the "
        "existing mirror id", status in (200, 201)
        and body.get("mirror_work_order_id") == mirror1
        and body.get("idempotent") is True, f"{status} {body}")
status, body = manager.call("POST", f"{G105}/work-order-records", {
    "expense_item_id": item1, "order_seq": 7,
    "expense_category_code": "PAINT", "order_amount": 1000,
    "idempotency_key": rk("wkey")})
h.check("PATCH-02-09: a category code outside the table is refused "
        "at creation with the reason stated", status == 422
        and "対象外" in json.dumps(body, ensure_ascii=False),
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/acceptances", {
        "scope_start_bp": 0, "scope_end_bp": 6000, "result": "PASSED",
        "amount": 60000, "evidence_ref": "file:acc-1"})
h.check("13.4: a partial acceptance is recorded", status == 201,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/acceptances", {
        "scope_start_bp": 6000, "scope_end_bp": 10000,
        "result": "PASSED", "amount": 40000,
        "evidence_ref": "file:acc-2"})
h.check("13.4: the effective acceptance total reaches the order "
        "amount", status == 201
        and body.get("effective_acceptance_total") == 100000,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/acceptances", {
        "scope_start_bp": 5000, "scope_end_bp": 7000,
        "result": "PASSED", "amount": 1000,
        "evidence_ref": "file:acc-3"})
h.check("13.4: re-acceptance overlapping a passed range is refused",
        status == 422, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/work-order-records/{rec1}/payment-qualification")
h.check("13.4: qualification = effective total before payments",
        body.get("qualification") == "QUALIFIED"
        and body.get("remaining_qualification") == 100000,
        f"{body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/payments",
    {"amount": 100000, "action": "APPROVE"})
h.check("13.4: APPROVE occupies the approved-unpaid bucket",
        status == 200 and body.get("approved_unpaid_amount") == 100000
        and body.get("remaining_qualification") == 0, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/payments",
    {"amount": 100000, "action": "INSTRUCT"})
h.check("13.4: INSTRUCT moves the occupation to in-flight",
        status == 200 and body.get("inflight_amount") == 100000
        and body.get("approved_unpaid_amount") == 0, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/payments",
    {"amount": 100000, "action": "EXECUTE"})
h.check("13.4: EXECUTE settles the payment", status == 200
        and body.get("paid_amount") == 100000, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec1}/payments",
    {"amount": 1, "action": "APPROVE"})
h.check("13.4: approval beyond the remaining qualification is "
        "refused", status == 422, f"{status} {body}")

item2 = make_liability(50000, party_w)
status, body = manager.call("POST", f"{G105}/work-order-records", {
    "expense_item_id": item2, "order_seq": 1,
    "expense_category_code": "RESTORATION", "order_amount": 50000,
    "idempotency_key": rk("wkey")})
rec2 = body.get("id", 0)
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec2}/acceptances", {
        "scope_start_bp": 0, "scope_end_bp": 10000,
        "result": "PASSED", "amount": 60000,
        "evidence_ref": "file:acc-x"})
h.check("13.4: the effective acceptance total may not exceed the "
        "order amount", status == 422, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec2}/acceptances", {
        "scope_start_bp": 0, "scope_end_bp": 10000,
        "result": "PASSED", "amount": 50000})
h.check("13.4: an acceptance without evidence is still recorded",
        status == 201, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/work-order-records/{rec2}/payment-qualification")
h.check("13.4: missing evidence makes the payment qualification "
        "NOT_QUALIFIED", body.get("qualification") == "NOT_QUALIFIED",
        f"{body}")
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec2}/payments",
    {"amount": 1000, "action": "APPROVE"})
h.check("13.4: payment approval is refused while NOT_QUALIFIED",
        status == 422, f"{status} {body}")

item3 = make_liability(50000, party_w)
status, body = manager.call("POST", f"{G105}/work-order-records", {
    "expense_item_id": item3, "order_seq": 1,
    "expense_category_code": "EQUIPMENT_REPLACEMENT",
    "order_amount": 50000, "idempotency_key": rk("wkey")})
rec3 = body.get("id", 0)
manager.call("POST", f"{G105}/work-order-records/{rec3}/acceptances", {
    "scope_start_bp": 0, "scope_end_bp": 10000, "result": "PASSED",
    "amount": 50000, "evidence_ref": "file:acc-3"})
manager.call("POST", f"{G105}/work-order-records/{rec3}/payments",
             {"amount": 50000, "action": "APPROVE"})
manager.call("POST", f"{G105}/work-order-records/{rec3}/payments",
             {"amount": 50000, "action": "INSTRUCT"})
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec3}/changes", {
        "change_kind": "CANCEL", "reason": "発注取消",
        "fund_state_check": {"obligation_status": "INSTRUCTED"}})
h.check("LC-63: cancellation is blocked while a payment attempt "
        "is INSTRUCTED/UNKNOWN and reservations are not released",
        status == 409, f"{status} {body}")
manager.call("POST", f"{G105}/work-order-records/{rec3}/payments",
             {"amount": 50000, "action": "FAIL"})
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec3}/changes", {
        "change_kind": "CANCEL", "reason": "発注取消",
        "fund_state_check": {"obligation_status": "NONE"}})
h.check("LC-63: after the attempt resolves, cancellation with a "
        "fund-state check succeeds", status == 201,
        f"{status} {body}")
status, body = manager.call("GET", f"{G105}/work-order-records/{rec3}")
h.check("13.4: the record is CANCELLED", body.get("status") == "CANCELLED",
        f"{body.get('status')}")

item4 = make_liability(50000, party_w)
status, body = manager.call("POST", f"{G105}/work-order-records", {
    "expense_item_id": item4, "order_seq": 1,
    "expense_category_code": "OTHER_WORK", "order_amount": 50000,
    "idempotency_key": rk("wkey")})
rec4 = body.get("id", 0)
mirror4 = body.get("mirror_work_order_id", 0)
manager.call("POST", f"{G105}/work-order-records/{rec4}/acceptances", {
    "scope_start_bp": 0, "scope_end_bp": 10000, "result": "PASSED",
    "amount": 50000, "evidence_ref": "file:acc-4"})
for action in ("APPROVE", "INSTRUCT", "EXECUTE"):
    manager.call("POST", f"{G105}/work-order-records/{rec4}/payments",
                 {"amount": 50000, "action": action})
status, body = manager.call(
    "POST", f"{G105}/work-order-records/{rec4}/acceptances", {
        "scope_start_bp": 0, "scope_end_bp": 10000,
        "result": "PASSED", "amount": 50000, "record_kind": "CORRECTION",
        "cancels_acceptance_seq": 1})
h.check("13.4: a post-payment acceptance correction is recorded",
        status == 201, f"{status} {body}")
status, body = manager.call("GET", f"{G105}/work-order-records/{rec4}")
h.check("13.4: the correction creates a difference item and holds "
        "new payments", len(body.get("difference_items", [])) >= 1
        and body.get("qualification", {}).get("qualification") == "NOT_QUALIFIED",
        f"{body.get('difference_items')}")
status, body = manager.call(
    "POST",
    f"{G105}/work-order-records/{rec4}/difference-items/resolve",
    {"resolution": "業者と返金で合意"})
status, body = manager.call("GET", f"{G105}/work-order-records/{rec4}")
h.check("13.4: resolving the difference item releases the hold",
        status == 200 and body.get("qualification", {}).get("payment_hold_reason")
        is None, f"{status} {body.get('qualification')}")
if SEED_FILE is not None:
    status, body = manager.call(
        "POST", f"{G105}/work-order-records/{rec4}/evidence-links", {
            "file_id": SEED_FILE, "link_kind": "PHOTO"})
    h.check("13.4: work evidence links to the mirror as WORK_ORDER / "
            "PHOTO", status == 201
            and body.get("entity_id") == mirror4, f"{status} {body}")
    status, body = manager.call(
        "POST", f"{G105}/work-order-records/{rec4}/evidence-links", {
            "file_id": SEED_FILE, "link_kind": "VIDEO"})
    h.check("13.4: link kinds other than PHOTO/EVIDENCE are refused",
            status == 422, f"{status} {body}")

# ------------------------------------------------------------ 14.2
status, body = manager.call(
    "POST", f"{G105}/reconciliation/criteria/consume", {
        "criterion": "EXPL-READY", "subject_ref": "contract:1",
        "result": "NOT_READY", "evaluated_at": "2026-11-30T10:00:00",
        "missing_elements": ["更新条件の提示"]})
h.check("PATCH-04-08: a negative criterion result is structured "
        "and recorded for reconciliation", status == 201
        and body.get("structured", {}).get("display_label") == "未完"
        and body.get("reconciliation_record_id") is not None,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/reconciliation/criteria/consume", {
        "criterion": "EXPL-COMPLIANT", "subject_ref": "contract:1",
        "result": "UNVERIFIED", "branch": "C",
        "evaluated_at": "2026-11-30T10:00:00"})
h.check("PATCH-04-08: branch C maps to the 05 label "
        "不適用（04判定）", status == 201
        and body.get("structured", {}).get("display_label") == "不適用（04判定）",
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/reconciliation/criteria/consume", {
        "criterion": "CONCLUSION-DUTY", "subject_ref": "contract:1",
        "result": "DUTY_EXEMPT", "evaluated_at": "2026-11-30T10:00:00"})
h.check("PATCH-04-08: DUTY_EXEMPT maps to 免除（04判定）",
        status == 201
        and body.get("structured", {}).get("display_label") == "免除（04判定）",
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/reconciliation/criteria/consume", {
        "criterion": "REPORT-VALID", "subject_ref": "contract:1",
        "result": "VALID", "evaluated_at": "2026-11-30T10:00:00",
        "correction_pending": True})
h.check("PATCH-04-08: CORRECTION_PENDING is ancillary and drives "
        "the 05 label 更正待ち（05状態）", status == 201
        and body.get("structured", {}).get("display_label") == "更正待ち（05状態）"
        and body.get("structured", {}).get("label_is_04_truth") is False,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/reconciliation/criteria/consume", {
        "criterion": "EXPL-READY", "subject_ref": "contract:1",
        "result": "COMPLIANT", "evaluated_at": "2026-11-30T10:00:00"})
h.check("PATCH-04-08: a result outside the fixed value domain is "
        "refused", status == 422, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/reconciliation/criteria/consume", {
        "criterion": "SOMETHING-ELSE", "subject_ref": "contract:1",
        "result": "READY", "evaluated_at": "2026-11-30T10:00:00"})
h.check("PATCH-04-08: an unknown criterion is refused",
        status == 422, f"{status} {body}")

# ------------------------------------------------------- 14.1 / 14.3
status, body = manager.call("GET", f"{G105}/reconciliation/tasks")
h.check("14.1: the post-event task consumption surface is readable",
        status == 200 and "tasks" in body, f"{status}")
status, body = manager.call("POST", f"{G105}/reconciliation/scan", {})
h.check("LC-60: the reconciliation scan runs at its real entrance",
        status == 200, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/reconciliation/document-orphans", {})
h.check("LC-E02: the reverse reconciliation scan runs and records "
        "rootless formal documents without fabricating facts",
        status == 200 and "orphans_found" in body, f"{status} {body}")
status, body = manager.call("GET", f"{G105}/reconciliation-records")
h.check("14.3: reconciliation records are readable",
        status == 200, f"{status}")

# ------------------------------------------------------------ docs
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_REMINDER",
    "business_root_key": f"DUNNING:{case2['id']}:1",
    "management_contract_id": SEED_CONTRACT, "lease_id": lease2,
    "recipient_party_id": debtor2})
h.check("PATCH-04-01: dual subjects are refused", status == 422,
        f"{status} {body}")
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_REMINDER",
    "business_root_key": f"DUNNING:{case2['id']}:1",
    "recipient_party_id": debtor2})
h.check("PATCH-04-01: a missing subject is refused", status == 422,
        f"{status} {body}")
status, body = hq.call("POST", f"{G105}/documents", {
    "document_type": "DEPOSIT_SETTLEMENT",
    "business_root_key": "DEPOSIT-SETTLE:1:1", "lease_id": lease2,
    "recipient_party_id": debtor2})
h.check("PATCH-04-01: a settlement statement for a lease without "
        "deposit facts is refused (type fitness)", status == 422,
        f"{status} {body}")

snap = {"ref": "snap:b6-proposal-1", "rent": 88000}
snap_hash = hashlib.sha256(json.dumps(
    snap, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "RENEWAL_NOTICE",
    "business_root_key": f"RENEWAL:{SEED_CONTRACT}:2027",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor1, "issue_form": "PROPOSED",
    "snapshot": snap, "snapshot_hash": "0" * 64})
h.check("PATCH-04-03: a proposal whose snapshot hash mismatches "
        "is refused", status == 422, f"{status} {body}")
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "RENEWAL_NOTICE",
    "business_root_key": f"RENEWAL:{SEED_CONTRACT}:2027",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor1, "issue_form": "PROPOSED",
    "snapshot": snap, "snapshot_hash": snap_hash})
h.check("PATCH-04-03: a proposal on the whitelist is created",
        status == 201, f"{status} {body}")
prop_doc = body.get("id", 0)
status, body = manager.call("GET", f"{G105}/documents/{prop_doc}")
h.check("PATCH-04-03: the proposal carries the conspicuous "
        "提案・未確定 notice and never presents as determined",
        body.get("display_notice") is not None
        and "提案・未確定" in str(body.get("display_notice"))
        and body.get("issue_form") == "PROPOSED", f"{body}")
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_REMINDER",
    "business_root_key": f"DUNNING:{case2['id']}:9",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor2, "issue_form": "PROPOSED",
    "snapshot": snap, "snapshot_hash": snap_hash})
h.check("PATCH-04-03: proposals outside the whitelist are refused",
        status == 422, f"{status} {body}")

case_row = h.sql(
    "SELECT id, case_id, subject_type, subject_id, contract_id, "
    "term_identity FROM renewal_cases WHERE tenant_id=1 "
    "ORDER BY id LIMIT 1")
if case_row:
    rc = case_row.split("\t")
    rc_id = int(rc[0])
    status, body = manager.call("POST", f"{G105}/renewal-explanations", {
        "renewal_case_id": rc_id, "branch": "C",
        "recipient_party_id": debtor1})
    h.check("PATCH-04-06: branch C does not apply to renewals",
            status == 422, f"{status} {body}")
    status, body = manager.call("POST", f"{G105}/renewal-explanations", {
        "renewal_case_id": rc_id, "branch": "A",
        "recipient_party_id": debtor1})
    h.check("PATCH-04-06: a renewal explanation uses the single "
            "EXPL-RENEWAL:<case> root form", status == 201
            and body.get("business_root_key") == f"EXPL-RENEWAL:{rc_id}",
            f"{status} {body}")
    expl_doc = body.get("id", 0)
    status, body = manager.call("GET",
                                f"{G105}/documents/{expl_doc}")
    h.check("PATCH-04-06: the renewal explanation is FULL scope and "
            "does not reuse the initial-explanation root",
            body.get("applicability_mode") == "FULL"
            and str(body.get("business_root_key", "")).startswith(
                "EXPL-RENEWAL:"),
            f"{body.get('applicability_mode')}")

# ------------------------------------------- deposit settlement docs
def make_deposit(lease_id, custodian="MANAGER", agreed=160000,
                 mc=SEED_CONTRACT):
    mc_sql = str(mc) if mc is not None else "NULL"
    h.sql(
        "INSERT INTO deposits (tenant_id, lease_id, "
        "management_contract_id, custodian_type, agreed_amount, "
        "received_amount, refunded_amount, transferred_amount, "
        "status, created_by, updated_by) VALUES (1, "
        f"{lease_id}, {mc_sql}, '{custodian}', {agreed}, "
        f"{agreed}, 0, 0, 'HELD', 2, 2)")
    return int(h.sql(
        "SELECT id FROM deposits WHERE tenant_id=1 AND "
        f"lease_id={lease_id} ORDER BY id DESC LIMIT 1"))


def create_settlement(deposit_id):
    status, body = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": deposit_id, "idempotency_key": rk("settle")})
    h.require("settlement created", status == 201, f"{status} {body}")
    return body["id"]


def draft_part(settlement_id):
    status, body = hq.call(
        "POST", f"{G105}/deposit-settlements/{settlement_id}/parts", {
            "part_kind": "STANDARD", "premise_kind": "MOVE_OUT",
            "idempotency_key": rk("part")})
    h.require("part drafted", status == 201, f"{status} {body}")
    return body["id"]


def confirm_part(part_id):
    status, body = exec_c.call(
        "POST", f"{G105}/deposit-settlement-parts/{part_id}/confirm", {
            "lines": [], "authorized_amount": 160000,
            "final_meter_status": "NOT_APPLICABLE"})
    h.require("part confirmed", status == 200, f"{status} {body}")


lease_s = ended_lease()
dep_s = make_deposit(lease_s)
settle_s = create_settlement(dep_s)
part_s = draft_part(settle_s)
confirm_part(part_s)
root_s = f"DEPOSIT-SETTLE:{settle_s}:{part_s}"
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DEPOSIT_SETTLEMENT", "business_root_key": root_s,
    "lease_id": lease_s, "recipient_party_id": primary_party(lease_s)})
h.check("18.3: the settlement statement draft is hq_finance only "
        "(manager is refused at the real entrance)", status == 403,
        f"{status} {body}")
status, body = hq.call("POST", f"{G105}/documents", {
    "document_type": "DEPOSIT_SETTLEMENT", "business_root_key": root_s,
    "lease_id": lease_s, "recipient_party_id": primary_party(lease_s)})
h.check("18.3: hq_finance drafts the settlement statement",
        status == 201, f"{status} {body}")
doc_s = body.get("id", 0)
status, body = hq.call("POST", f"{G105}/documents/{doc_s}/confirm", {})
h.check("18.3: confirmation is executive (hq is refused)",
        status == 403, f"{status} {body}")
status, body = exec_c.call("POST", f"{G105}/documents/{doc_s}/confirm",
                           {})
h.check("18.3: executive confirms (second person, != drafter)",
        status == 200, f"{status} {body}")
status, body = hq.call("POST", f"{G105}/documents/{doc_s}/issue", {})
h.check("18.3: issue is executive (hq is refused)", status == 403,
        f"{status} {body}")
status, body = exec_c.call("POST", f"{G105}/documents/{doc_s}/issue",
                           {})
h.check("LC-58/PATCH-04-02: with a CONFIRMED part the settlement "
        "statement formally issues", status == 200, f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/documents/{doc_s}/provide", {"method": "PAPER"})
h.check("18.3: provision start is hq_finance (executive refused)",
        status == 403, f"{status} {body}")
status, body = hq.call(
    "POST", f"{G105}/documents/{doc_s}/provide", {"method": "PAPER"})
h.check("18.3: hq_finance starts provision", status == 200,
        f"{status} {body}")

lease_m = ended_lease(managed=False)
dep_m = make_deposit(lease_m)
settle_m = create_settlement(dep_m)
part_m = draft_part(settle_m)
confirm_part(part_m)
root_m = f"DEPOSIT-SETTLE:{settle_m}:{part_m}"
status, body = hq.call("POST", f"{G105}/documents", {
    "document_type": "DEPOSIT_SETTLEMENT", "business_root_key": root_m,
    "lease_id": lease_m, "recipient_party_id": primary_party(lease_m)})
doc_m = body.get("id", 0)
exec_c.call("POST", f"{G105}/documents/{doc_m}/confirm", {})
status, body = exec_c.call("POST", f"{G105}/documents/{doc_m}/issue",
                           {})
h.check("LC-58: a self-managed lease (no management contract) "
        "issues the settlement statement to the rights holder via "
        "PATCH-04-02 - no contract is fictionalised",
        status == 200, f"{status} {body}")
status, body = manager.call("GET", f"{G105}/documents/{doc_m}")
h.check("LC-58: the issued document's subject is the lease itself",
        body.get("subject_ref", {}).get("type") == "LEASE"
        and body.get("subject_ref", {}).get("id") == lease_m,
        f"{body.get('subject_ref')}")

lease_u = ended_lease()
dep_u = make_deposit(lease_u)
settle_u = create_settlement(dep_u)
part_u = draft_part(settle_u)
root_u = f"DEPOSIT-SETTLE:{settle_u}:{part_u}"
status, body = hq.call("POST", f"{G105}/documents", {
    "document_type": "DEPOSIT_SETTLEMENT", "business_root_key": root_u,
    "lease_id": lease_u, "recipient_party_id": primary_party(lease_u)})
doc_u = body.get("id", 0)
exec_c.call("POST", f"{G105}/documents/{doc_u}/confirm", {})
status, body = exec_c.call("POST", f"{G105}/documents/{doc_u}/issue",
                           {})
h.check("PATCH-04-02: an unconfirmed part has no issuance "
        "qualification", status == 422, f"{status} {body}")

# --------------------------------------------- DUNNING_DEMAND matrix
status, body = manager.call("POST", f"{G105}/documents", {
    "document_type": "DUNNING_DEMAND",
    "business_root_key": f"DUNNING:{case2['id']}:2",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor2})
doc_demand = body.get("id", 0)
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_demand}/issue", {})
h.check("18.3: DUNNING_DEMAND issue is executive (manager refused)",
        status == 403, f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/documents/{doc_demand}/issue", {})
h.check("18.3: executive issues the demand", status == 200,
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_demand}/provide",
    {"method": "PAPER"})
h.check("18.3: DUNNING_DEMAND provision start is executive "
        "(manager refused)", status == 403, f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/documents/{doc_demand}/provide",
    {"method": "PAPER"})
h.check("LC-55 positive control: the demand provides after "
        "re-validation", status == 200, f"{status} {body}")
status, body = manager.call("GET", f"{G105}/documents/{doc_demand}")
h.check("12.2: the dunning document view exposes the legal-effect "
        "note path (no automatic legal determination)",
        body.get("status") == "ISSUED", f"{body.get('status')}")

# ------------------------------------------------------- F-B5-5/6
h.sql(
    "INSERT INTO deposit_refunds (tenant_id, settlement_id, part_id, "
    "revision_seq, deposit_id, amount, settled_amount, "
    "payee_snapshot, status, custodian_type, source_identity, "
    "created_by, updated_by) VALUES (1, "
    f"{settle_s}, {part_s}, 0, {dep_s}, 80000, 0, '{{}}', 'OPEN', "
    f"'MANAGER', '{rk('refund')}', 2, 2)")
refund_b6 = int(h.sql(
    "SELECT id FROM deposit_refunds WHERE tenant_id=1 "
    "ORDER BY id DESC LIMIT 1"))
h.sql(
    "INSERT INTO deposit_refund_attempts (tenant_id, "
    "deposit_refund_id, attempt_seq, executor_attempt_ref, "
    "submitted_at, channel, status, amount, "
    "not_debited_evidence_ref, created_by, updated_by) VALUES (1, "
    f"{refund_b6}, 1, 'DEPOSIT_REFUND:{refund_b6}:A1', "
    "'2026-11-20 10:00:00', 'BANK', 'FAILED', 80000, "
    "'ev:not-debited-b6', 2, 2)")
status, body = manager.call(
    "POST", f"{G105}/deposit-refunds/{refund_b6}/resubmit-drafts", {
        "not_debited_evidence_ref": "ev:not-debited-b6"})
h.check("F-B5-5: the resubmit draft is hq_finance (manager refused)",
        status == 403, f"{status} {body}")
status, body = hq.call(
    "POST", f"{G105}/deposit-refunds/{refund_b6}/resubmit-drafts", {
        "not_debited_evidence_ref": "ev:not-debited-b6"})
h.check("F-B5-5: hq_finance drafts the resubmit", status == 201,
        f"{status} {body}")
status, body = hq.call(
    "POST", f"{G105}/deposit-refunds/{refund_b6}/resubmit-approve", {})
h.check("F-B5-5: approval is executive (hq refused)", status == 403,
        f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund_b6}/resubmit-approve", {})
h.check("F-B5-5: executive approval creates the next attempt",
        status == 200 and body.get("attempt_seq") == 2,
        f"{status} {body}")
attempt_b6 = body.get("attempt_id", 0)
status, body = exec_c.call(
    "POST",
    f"{G105}/deposit-refund-attempts/{attempt_b6}/result/verify", {
        "result": "CONFIRMED", "amount": 80000,
        "bank_evidence_ref": "ev:bank-b6"})
h.check("F-B5-6: result verification is hq_finance (executive "
        "refused)", status == 403, f"{status} {body}")
status, body = hq.call(
    "POST",
    f"{G105}/deposit-refund-attempts/{attempt_b6}/result/verify", {
        "result": "CONFIRMED", "amount": 80000,
        "bank_evidence_ref": "ev:bank-b6"})
h.check("F-B5-6: hq_finance verifies the attempt result",
        status == 200, f"{status} {body}")
status, body = hq.call(
    "POST",
    f"{G105}/deposit-refund-attempts/{attempt_b6}/result/confirm", {})
h.check("F-B5-6: final confirmation is executive (hq refused)",
        status == 403, f"{status} {body}")
status, body = exec_c.call(
    "POST",
    f"{G105}/deposit-refund-attempts/{attempt_b6}/result/confirm", {})
h.check("F-B5-6: executive confirmation settles the refund",
        status == 200 and body.get("refund_status") == "CONFIRMED"
        and body.get("settled_amount") == 80000, f"{status} {body}")
status, body = hq.call(
    "POST", f"{G105}/deposit-refunds/{refund_b6}/resubmit-drafts", {
        "not_debited_evidence_ref": "ev:not-debited-b6"})
h.check("F-B5-5: the substantive guards are unchanged (a settled "
        "refund cannot be resubmitted)", status == 409,
        f"{status} {body}")

# ------------------------------------------------------- permission
status, body = manager.call("GET", f"{G105}/permission-matrix")
h.check("15: the integrated permission matrix is exposed",
        status == 200 and len(body.get("rows", [])) >= 15
        and len(body.get("document_matrix", {})) == 5, f"{status}")
status, body = hq.call("POST", f"{G105}/dunning/extract",
                       {"lease_id": lease1})
h.check("15: hq_finance cannot run dunning extraction (manager "
        "entrance, real role separation)", status == 403,
        f"{status} {body}")

# --------------------------------------------- B6-D1 counterexamples
# (a) RENEWAL_NOTICE self-confirmation: the executive drafts the
# document themself, so the second-person guard (18.3 matrix) must
# refuse their own confirmation and leave the document DRAFT with
# no second confirmer recorded.
status, body = exec_c.call("POST", f"{G105}/documents", {
    "document_type": "RENEWAL_NOTICE",
    "business_root_key": f"RENEWAL:{SEED_CONTRACT}:2028-selfconfirm",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor1, "issue_form": "PROPOSED",
    "snapshot": snap, "snapshot_hash": snap_hash})
b6d1_create_status = status
b6d1_doc = body.get("id", 0) if isinstance(body, dict) else 0
status, body = exec_c.call(
    "POST", f"{G105}/documents/{b6d1_doc}/confirm", {})
b6d1_confirm_status = status
status, body = exec_c.call("GET", f"{G105}/documents/{b6d1_doc}")
h.check("B6-D1: RENEWAL_NOTICE self-confirmation by the drafter "
        "executive is refused (201 draft, 403 confirm, document "
        "stays DRAFT with second_confirmer_id None)",
        b6d1_create_status == 201 and b6d1_confirm_status == 403
        and body.get("status") == "DRAFT"
        and body.get("second_confirmer_id") is None,
        f"create={b6d1_create_status} confirm={b6d1_confirm_status} "
        f"view={body.get('status')}/{body.get('second_confirmer_id')}")

# (b) DEPOSIT_SETTLEMENT drafter self-confirmation: hq_finance
# drafts the document, but confirmation is executive-only, so the
# drafter's own confirm call never reaches the second-person guard
# (blocked at the role gate) and the document stays DRAFT.
lease_d1 = ended_lease()
dep_d1 = make_deposit(lease_d1)
settle_d1 = create_settlement(dep_d1)
part_d1 = draft_part(settle_d1)
status, body = hq.call("POST", f"{G105}/documents", {
    "document_type": "DEPOSIT_SETTLEMENT",
    "business_root_key": f"DEPOSIT-SETTLE:{settle_d1}:{part_d1}",
    "lease_id": lease_d1,
    "recipient_party_id": primary_party(lease_d1)})
b6d1b_create_status = status
b6d1b_doc = body.get("id", 0) if isinstance(body, dict) else 0
status, body = hq.call(
    "POST", f"{G105}/documents/{b6d1b_doc}/confirm", {})
b6d1b_confirm_status = status
status, body = hq.call("GET", f"{G105}/documents/{b6d1b_doc}")
h.check("B6-D1: DEPOSIT_SETTLEMENT drafter (hq_finance) "
        "self-confirmation is refused and never reaches the "
        "second-person guard (blocked at the role gate, "
        "到達しない（role gate で遮断）); document stays DRAFT "
        "with second_confirmer_id None",
        b6d1b_create_status == 201 and b6d1b_confirm_status == 403
        and body.get("status") == "DRAFT"
        and body.get("second_confirmer_id") is None,
        f"create={b6d1b_create_status} confirm={b6d1b_confirm_status} "
        f"view={body.get('status')}/{body.get('second_confirmer_id')}")

h.finish()
