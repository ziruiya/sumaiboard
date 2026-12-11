"""G1-05 B5 live suite: move-out inspections + revisions (9.2),
final-meter open_items closure (9.3), deposit settlements with the
four-amount model Q = min(B - D - H - R, A) (9.4/9.5, PATCH-03-09
lock order, PATCH-03-01 DEPOSIT_REFUND category, PATCH-02-02
normative-debt mapping), disputes, recovery claims + PATCH-03-10
application/offset interface, restoration determinations (9.6),
recontract deposit carry-over (9.7, conversion_group), and the
PATCH-04-02 document qualification binding.

LC coverage: LC-13 / LC-14 / LC-40 (deposit part) / LC-46 (+return
sub-scenario) / LC-47 / LC-48 / LC-49 / LC-50 / LC-51 / LC-52 /
LC-E15 / LC-E17 / LC-E18. Wiring evidence for acceptance 14.6-3
(a) correction hold, (b) consumer gate guards, (c) pre-handover
refund ineligibility is exercised at the real entrances.

Snapshot discipline: unified snapshot structure, with
auto_link_evidence=False stated explicitly -- no evidence is ever
auto-linked by this suite.
"""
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


def rk(tag):
    return f"B5-{tag}-{uuid.uuid4().hex[:10]}"


def new_lease(status="OCCUPIED", start="2026-11-01", sched_end=None,
              rent=85000):
    code = rk("lease")
    unit_number = rk("unit")
    new_unit = h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{unit_number}'",
    }, f"unit_number='{unit_number}'")
    h.sql(
        "INSERT INTO management_contract_units (tenant_id, "
        "management_contract_id, unit_id, valid_from, valid_to, "
        "created_by, updated_by) VALUES "
        f"(1, {SEED_CONTRACT}, {new_unit}, '2020-01-01', NULL, 2, 2)")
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
        f"'g105-b5:{key}', '{key}', "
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


def primary_party(lease_id):
    return int(h.sql(
        "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
        f"AND lease_id={lease_id} AND party_role='LESSEE' "
        "AND is_primary=1 LIMIT 1"))


def make_deposit(lease_id, custodian="MANAGER", agreed=160000,
                 received=160000):
    h.sql(
        "INSERT INTO deposits (tenant_id, lease_id, "
        "management_contract_id, custodian_type, agreed_amount, "
        "received_amount, refunded_amount, transferred_amount, "
        "status, created_by, updated_by) VALUES (1, "
        f"{lease_id}, {SEED_CONTRACT}, '{custodian}', {agreed}, "
        f"{received}, 0, 0, 'HELD', 2, 2)")
    return int(h.sql(
        "SELECT id FROM deposits WHERE tenant_id=1 AND "
        f"lease_id={lease_id} ORDER BY id DESC LIMIT 1"))


def make_charge(lease_id, amount, due="2026-11-30", debtor=None):
    ref = rk("chg")
    cid = h.clone_row("rent_charges", SEED_CHARGE, {
        "charge_code": f"'{ref}'", "lease_id": str(lease_id),
        "management_contract_id": str(SEED_CONTRACT),
        "charge_type_id": str(RENT_TYPE),
        "service_month": "'2026-11-01'", "service_from": "'2026-11-01'",
        "service_to": "'2026-11-30'", "due_date": f"'{due}'",
        "amount": str(amount), "tax_amount": "0",
        "source_type": "'MANUAL'", "source_reference": f"'{ref}'",
        "status": "'UNPAID'",
        "debtor_party_id": (str(debtor) if debtor else "NULL"),
        "creditor_party_id": "NULL", "creditor_source": "NULL",
        "cancellation_reason": "NULL",
    }, f"charge_code='{ref}'")
    return cid


def make_liability(amount, party_id, description="原状回復費用"):
    h.sql(
        "INSERT INTO expense_items (tenant_id, source_type, "
        "source_reference, management_contract_id, unit_id, "
        "description, amount, tax_amount, status, created_by, "
        "updated_by, created_actor_type) VALUES (1, 'RESTORATION', "
        f"'{rk('exp')}', {SEED_CONTRACT}, {SEED_UNIT}, "
        f"'{description}', {amount}, 0, 'CONFIRMED', 2, 2, 'USER')")
    item_id = int(h.sql(
        "SELECT id FROM expense_items WHERE tenant_id=1 "
        "ORDER BY id DESC LIMIT 1"))
    h.sql(
        "INSERT INTO expense_liabilities (tenant_id, expense_item_id, "
        "cost_bearer_type, cost_bearer_party_id, amount, tax_amount, "
        "created_by, updated_by, created_actor_type) VALUES (1, "
        f"{item_id}, 'TENANT', {party_id}, {amount}, 0, 2, 2, 'USER')")
    lid = int(h.sql(
        "SELECT id FROM expense_liabilities WHERE tenant_id=1 "
        "ORDER BY id DESC LIMIT 1"))
    return item_id, lid


def pay_charge(charge_id, amount, payer_party_id):
    code = rk("pay")
    pid = h.clone_row("payments", SEED_PAYMENT, {
        "payment_code": f"'{code}'", "received_date": "'2026-12-01'",
        "amount": str(amount), "payer_party_id": str(payer_party_id),
        "fund_account_id": str(FUND_ACCOUNT),
        "management_contract_id": str(SEED_CONTRACT),
        "idempotency_key": f"'{code}'", "status": "'RECEIVED'",
        "external_reference": "NULL",
    }, f"payment_code='{code}'")
    key = rk("alloc")
    h.clone_row("payment_allocations", SEED_ALLOC, {
        "payment_id": str(pid), "charge_id": str(charge_id),
        "allocation_date": "'2026-12-01'", "amount": str(amount),
        "idempotency_key": f"'{key}'", "reversal_of_id": "NULL",
    }, f"idempotency_key='{key}'")
    return pid


def make_payment(payer_party_id, amount):
    code = rk("pay")
    return h.clone_row("payments", SEED_PAYMENT, {
        "payment_code": f"'{code}'", "received_date": "'2026-12-05'",
        "amount": str(amount), "payer_party_id": str(payer_party_id),
        "fund_account_id": str(FUND_ACCOUNT),
        "management_contract_id": str(SEED_CONTRACT),
        "idempotency_key": f"'{code}'", "status": "'RECEIVED'",
        "external_reference": "NULL",
    }, f"payment_code='{code}'")


def ended_lease(move_out=True, legal_end="2026-11-30"):
    lid = new_lease(status="ENDED")
    add_case(lid, legal_end=legal_end)
    if move_out:
        add_event(lid, "MOVE_OUT_COMPLETED", legal_end)
    add_event(lid, "TERMINATION_EFFECTIVE", legal_end)
    return lid


def create_settlement(deposit_id):
    status, body = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": deposit_id, "idempotency_key": rk("settle")})
    h.require("settlement created", status == 201, f"{status} {body}")
    return body["id"]


def draft_part(settlement_id, part_kind="STANDARD",
               premise_kind="MOVE_OUT", basis_ref=None):
    payload = {"part_kind": part_kind, "premise_kind": premise_kind,
               "idempotency_key": rk("part")}
    if basis_ref:
        payload["basis_ref"] = basis_ref
    status, body = hq.call(
        "POST", f"{G105}/deposit-settlements/{settlement_id}/parts",
        payload)
    h.require("part drafted", status == 201, f"{status} {body}")
    return body["id"]


def confirm_part(part_id, lines, authorized, meter="NOT_APPLICABLE",
                 **extra):
    payload = {"lines": lines, "authorized_amount": authorized,
               "final_meter_status": meter}
    payload.update(extra)
    return exec_c.call(
        "POST", f"{G105}/deposit-settlement-parts/{part_id}/confirm",
        payload)


def get_settlement(settlement_id):
    status, body = manager.call(
        "GET", f"{G105}/deposit-settlements/{settlement_id}")
    h.require("settlement readable", status == 200, f"{status} {body}")
    return body


def deposit_row(deposit_id):
    out = h.sql(
        "SELECT received_amount, refunded_amount, transferred_amount "
        f"FROM deposits WHERE id={deposit_id}")
    r, f, t = out.split("\t")
    return int(r), int(f), int(t)


def charge_unpaid(charge_id):
    amt = int(h.sql(f"SELECT amount FROM rent_charges WHERE id={charge_id}"))
    paid = h.sql(
        "SELECT COALESCE(SUM(amount),0) FROM payment_allocations "
        f"WHERE tenant_id=1 AND charge_id={charge_id} "
        "AND reversal_of_id IS NULL")
    applied = h.sql(
        "SELECT COALESCE(SUM(amount),0) FROM deposit_applications "
        f"WHERE tenant_id=1 AND applied_to_kind='CHARGE' "
        f"AND applied_to_id={charge_id} AND reversal_of_id IS NULL")
    return amt - int(paid) - int(applied)


# ================================================================
# 9.1 three-layer verification
# ================================================================
lease0 = new_lease()
dep0 = make_deposit(lease0, agreed=160000, received=80000)
status, body = manager.call("GET", f"{G105}/deposits/{dep0}/three-layer")
h.check("9.1 three-layer readback", status == 200, f"{status} {body}")
if status == 200:
    h.check("9.1 agreed layer carries amount + custodian",
            body["agreed"]["amount"] == 160000
            and body["agreed"]["custodian_type"] == "MANAGER",
            str(body))
    h.check("9.1 partial receipt is a normal recorded state",
            body["received"]["amount"] == 80000
            and body["received"]["state"] == "PARTIAL",
            str(body))

# ================================================================
# 9.2 inspections + LC-E15
# ================================================================
lease_i = ended_lease(move_out=False)
case_i = int(h.sql(
    "SELECT id FROM termination_cases WHERE tenant_id=1 AND "
    f"subject_id={lease_i} ORDER BY id DESC LIMIT 1"))
status, body = manager.call("POST", f"{G105}/move-out-inspections", {
    "lease_id": lease_i, "scheduled_at": "2026-11-30 10:00:00"})
h.check("9.2 PLANNED requires termination_case_id",
        status == 422, f"{status} {body}")
status, body = manager.call("POST", f"{G105}/move-out-inspections", {
    "lease_id": lease_i, "termination_case_id": case_i,
    "scheduled_at": "2026-11-30 10:00:00"})
h.check("9.2 PLANNED created with the three required fields",
        status == 201, f"{status} {body}")
insp = body["id"] if status == 201 else 0
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/conduct", {
        "conducted_at": "2026-11-30 10:05:00",
        "attendees": ["manager"], "checklist_result": {"walls": "ok"},
        "key_return": "RETURNED", "conductor_user_id": 2})
h.check("9.2 CONDUCTED requires tenant_confirmation",
        status == 422, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/conduct", {
        "conducted_at": "2026-11-30 10:05:00",
        "attendees": ["manager"], "checklist_result": {"walls": "ok"},
        "key_return": "RETURNED", "tenant_confirmation": "UNAVAILABLE",
        "conductor_user_id": 2})
h.check("9.2 UNAVAILABLE requires the reason",
        status == 422, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/conduct", {
        "conducted_at": "2026-11-30 10:05:00",
        "attendees": ["manager"], "checklist_result": {"walls": "ok"},
        "key_return": "RETURNED", "tenant_confirmation": "UNAVAILABLE",
        "unavailable_reason": "不在（連絡不能）", "conductor_user_id": 999})
h.check("9.2 conduct record is by the conductor himself (section 15)",
        status in (400, 403), f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/conduct", {
        "conducted_at": "2026-11-30 10:05:00",
        "attendees": ["manager"], "checklist_result": {"walls": "ok"},
        "key_return": "RETURNED", "tenant_confirmation": "UNAVAILABLE",
        "unavailable_reason": "不在（連絡不能）", "conductor_user_id": 2})
h.check("LC-E15 absence inspection can be conducted and recorded",
        status == 200, f"{status} {body}")
# LC-E15: the conducted inspection alone does not satisfy the
# settlement premise (no MOVE_OUT_COMPLETED fact yet).
dep_i = make_deposit(lease_i)
set_i = create_settlement(dep_i)
part_i = draft_part(set_i)
status, body = confirm_part(part_i, [], 0)
h.check("LC-E15 inspection is not move-out evidence (premise fails)",
        status == 409, f"{status} {body}")
add_event(lease_i, "MOVE_OUT_COMPLETED", "2026-11-30")
status, body = confirm_part(part_i, [], 160000)
h.check("LC-E15 premise met only by the independent move-out fact",
        status == 200, f"{status} {body}")
# revisions: ordered replay + hash chain
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/revise", {
        "reason": "壁の傷を追記", "changed_fields": {
            "checklist_result": {"walls": "scratch", "floor": "ok"}}})
h.check("9.2 revision 1 appended", status == 201, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/revise", {
        "reason": "床の状態を訂正", "changed_fields": {
            "checklist_result": {"walls": "scratch", "floor": "worn"}}})
h.check("9.2 revision 2 appended", status == 201, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/move-out-inspections/{insp}/current")
h.check("9.2 current value is the ordered replay of all revisions",
        status == 200
        and body["current"]["checklist_result"]["floor"] == "worn"
        and body["current"]["checklist_result"]["walls"] == "scratch",
        f"{status} {body}")
h.sql(
    "UPDATE move_out_inspection_revisions SET changed_fields="
    "'{\"checklist_result\": {\"walls\": \"tampered\"}}' "
    f"WHERE inspection_id={insp} AND revision_seq=1")
status, body = manager.call(
    "GET", f"{G105}/move-out-inspections/{insp}/current")
h.check("9.2 broken hash chain is an anomaly, never adopted",
        status == 409, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/close", {})
h.check("9.2 CLOSED with UNAVAILABLE needs reason re-confirmation "
        "or a dispute reference", status == 409, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/move-out-inspections/{insp}/close",
    {"reason_reconfirmed": True})
h.check("9.2 CLOSED after reason re-confirmation",
        status == 200, f"{status} {body}")

# ================================================================
# LC-13 basic settlement + LC-47/48 atomicity & idempotency
# ================================================================
lease1 = ended_lease()
party1 = primary_party(lease1)
dep1 = make_deposit(lease1, agreed=160000, received=160000)
c1a = make_charge(lease1, 32000, debtor=party1)
_, l1a = make_liability(58000, party1)
set1 = create_settlement(dep1)
part1 = draft_part(set1)
status, body = confirm_part(part1, [
    {"target_kind": "CHARGE", "target_id": c1a, "applied_amount": 32000},
    {"target_kind": "EXPENSE_LIABILITY", "target_id": l1a,
     "applied_amount": 58000}], 160000)
h.check("LC-13 confirm succeeds", status == 200, f"{status} {body}")
if status == 200:
    h.check("LC-13 D = 32,000 + 58,000 = 90,000",
            body["amount_d"] == 90000, str(body))
    h.check("LC-13 refund obligation Q = 160,000 - 90,000 = 70,000",
            body["amount_q"] == 70000, str(body))
    refund1 = body["refund_id"]
else:
    refund1 = 0
view = get_settlement(set1)
h.check("LC-13 refund obligation record exists in the same commit",
        any(r["amount"] == 70000 for r in view["refunds"]), str(view))
h.check("LC-13 charges settled through the application chain",
        charge_unpaid(c1a) == 0, str(charge_unpaid(c1a)))
h.check("LC-13 deposit balance after deduction is 70,000",
        deposit_row(dep1)[0] - 90000 == 70000
        and int(h.sql(
            "SELECT COALESCE(SUM(amount),0) FROM deposit_applications "
            f"WHERE tenant_id=1 AND deposit_id={dep1} "
            "AND reversal_of_id IS NULL")) == 90000, "")
tasks = h.sql(
    "SELECT COUNT(*) FROM post_event_tasks WHERE tenant_id=1 AND "
    "task_kind LIKE 'DEPOSIT_REFUND%'")
h.check("LC-13 refund tracking task persisted with the obligation",
        int(tasks) >= 1, tasks)
# LC-47: replaying the same confirmation changes nothing.
lines_before = h.sql(
    "SELECT COUNT(*) FROM deposit_settlement_lines "
    f"WHERE tenant_id=1 AND part_id={part1}")
status, body = confirm_part(part1, [
    {"target_kind": "CHARGE", "target_id": c1a, "applied_amount": 32000},
    {"target_kind": "EXPENSE_LIABILITY", "target_id": l1a,
     "applied_amount": 58000}], 160000)
h.check("LC-47 duplicate confirmation is an idempotent replay",
        status == 200 and body.get("amount_q") == 70000,
        f"{status} {body}")
h.check("LC-47 no duplicate lines are created",
        h.sql("SELECT COUNT(*) FROM deposit_settlement_lines "
              f"WHERE tenant_id=1 AND part_id={part1}") == lines_before,
        "")
# LC-48: a stale trial (target paid in between) is refused atomically.
lease48 = ended_lease()
party48 = primary_party(lease48)
dep48 = make_deposit(lease48)
c48 = make_charge(lease48, 50000, debtor=party48)
set48 = create_settlement(dep48)
part48 = draft_part(set48)
status, body = manager.call(
    "POST", f"{G105}/deposit-settlement-parts/{part48}/trial",
    {"lines": [{"target_kind": "CHARGE", "target_id": c48,
                "applied_amount": 50000}]})
h.check("LC-48 trial computes against the current unpaid amount",
        status == 200 and body["lines"][0]["original_unpaid_amount"]
        == 50000, f"{status} {body}")
pay_charge(c48, 50000, party48)
status, body = confirm_part(part48, [
    {"target_kind": "CHARGE", "target_id": c48,
     "applied_amount": 50000}], 160000)
h.check("LC-48 changed amounts stop the confirmation (re-trial)",
        status == 409, f"{status} {body}")
h.check("LC-48 refusal is atomic: no lines, no applications",
        int(h.sql(
            "SELECT COUNT(*) FROM deposit_settlement_lines "
            f"WHERE tenant_id=1 AND part_id={part48}")) == 0
        and int(h.sql(
            "SELECT COUNT(*) FROM deposit_applications da "
            "JOIN deposit_settlement_lines x ON x.application_id=da.id "
            f"WHERE x.part_id={part48}")) == 0, "")

# ================================================================
# LC-14 shortfall + LC-52 zero
# ================================================================
lease14 = ended_lease()
party14 = primary_party(lease14)
dep14 = make_deposit(lease14, agreed=80000, received=80000)
c14 = make_charge(lease14, 85000, debtor=party14)
_, l14 = make_liability(40000, party14)
charges_before = int(h.sql("SELECT COUNT(*) FROM rent_charges "
                           "WHERE tenant_id=1"))
set14 = create_settlement(dep14)
part14 = draft_part(set14)
status, body = confirm_part(part14, [
    {"target_kind": "CHARGE", "target_id": c14,
     "applied_amount": 80000}], 80000)
h.check("LC-14 confirm succeeds", status == 200, f"{status} {body}")
view = get_settlement(set14)
h.check("LC-14 remaining debts 5,000 + 40,000 = shortfall 45,000",
        view["shortfall_amount"] == 45000, str(view))
h.check("LC-14 status is SHORTFALL_DETERMINED",
        view["status"] == "SHORTFALL_DETERMINED", str(view))
h.check("LC-14 no fictitious new charge is created",
        int(h.sql("SELECT COUNT(*) FROM rent_charges "
                  "WHERE tenant_id=1")) == charges_before, "")
h.check("LC-14 no zero-amount refund obligation is created",
        len(view["refunds"]) == 0, str(view))
status, body = manager.call(
    "POST", f"{G105}/deposit-settlements/{set14}/shortfall-present", {})
h.check("LC-14 shortfall presentation recorded",
        status == 200 and body["status"] == "SHORTFALL_PRESENTED",
        f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/deposit-settlements/{set14}/shortfall-transfer",
    {"target_ref": "dunning:B6"})
h.check("LC-14 transfer to tracking carries a transfer record",
        status == 200 and body["status"] == "SHORTFALL_TRACKING"
        and body.get("transfer_id"), f"{status} {body}")

lease52 = ended_lease()
# LC-52 is the true zero case: it needs a tenant party with no
# outstanding liabilities anywhere (liabilities are party-scoped in
# this data model; earlier sections leave the shared seed party
# with an unpaid 40,000 liability by design of LC-14).
clean_party = int(h.sql(
    "SELECT id FROM parties WHERE tenant_id=1 AND id NOT IN "
    "(SELECT cost_bearer_party_id FROM expense_liabilities "
    "WHERE cost_bearer_party_id IS NOT NULL) AND id NOT IN "
    "(SELECT debtor_party_id FROM rent_charges "
    "WHERE debtor_party_id IS NOT NULL) ORDER BY id LIMIT 1"))
h.sql(f"UPDATE leases SET tenant_party_id={clean_party} "
      f"WHERE id={lease52}")
dep52 = make_deposit(lease52, agreed=0, received=0)
set52 = create_settlement(dep52)
part52 = draft_part(set52)
status, body = confirm_part(part52, [], 0)
view = get_settlement(set52)
h.check("LC-52 zero case closes as ZERO_COMPLETED",
        status == 200 and view["status"] == "ZERO_COMPLETED",
        f"{status} {view}")
h.check("LC-52 no refund and no fictitious collection",
        len(view["refunds"]) == 0 and view["shortfall_amount"] == 0,
        str(view))

# ================================================================
# LC-49 normative mapping (PATCH-02-02) + restoration (9.6)
# ================================================================
lease49 = ended_lease()
party49 = primary_party(lease49)
dep49 = make_deposit(lease49)
item49, l49 = make_liability(58000, party49)
c49 = make_charge(lease49, 58000, debtor=party49)
h.sql(f"UPDATE expense_liabilities SET converted_charge_id={c49} "
      f"WHERE id={l49}")
h.sql(f"UPDATE rent_charges SET source_liability_id={l49} "
      f"WHERE id={c49}")
status, body = manager.call(
    "GET", f"{G105}/leases/{lease49}/settlement-debts")
h.check("LC-49 converted pair resolves to the charge as normative",
        status == 200 and any(
            d["target_id"] == c49 and d["normative"]
            for d in body["debts"])
        and any(d["target_id"] == l49 and not d["normative"]
                for d in body["debts"]), f"{status} {body}")
set49 = create_settlement(dep49)
part49 = draft_part(set49)
status, body = confirm_part(part49, [
    {"target_kind": "EXPENSE_LIABILITY", "target_id": l49,
     "applied_amount": 58000}], 160000)
h.check("LC-49 deduction against the non-normative side is refused",
        status == 409, f"{status} {body}")
status, body = confirm_part(part49, [
    {"target_kind": "CHARGE", "target_id": c49,
     "applied_amount": 58000}], 160000)
h.check("LC-49 deduction against the normative charge succeeds once",
        status == 200 and body["amount_d"] == 58000,
        f"{status} {body}")
# suspected duplicate with no conversion fields -> confirmation queue
_, l49b = make_liability(30000, party49)
c49b = make_charge(lease49, 30000, debtor=party49)
status, body = manager.call(
    "GET", f"{G105}/leases/{lease49}/settlement-debts"
    f"?suspect_charge_id={c49b}&suspect_liability_id={l49b}")
h.check("LC-49 unrecorded suspected identity goes to the queue",
        status == 200 and body.get("suspected_pair_status")
        == "CONFIRMATION_QUEUE", f"{status} {body}")
part49b = draft_part(set49)
status, body = confirm_part(part49b, [
    {"target_kind": "CHARGE", "target_id": c49b,
     "applied_amount": 30000}], 160000,
    suspect_liability_id=l49b)
h.check("LC-49 confirmation stops instead of guessing a side",
        status == 409, f"{status} {body}")
# 9.6 restoration determination without move-in evidence
status, body = manager.call("POST", f"{G105}/restoration-determinations", {
    "expense_item_id": item49, "cause_kind": "NEGLIGENCE",
    "area": "壁", "basis": "退去時写真のみ"})
h.check("9.6 no move-in evidence means attribution UNDETERMINED",
        status == 201
        and body["attribution_status"] == "UNDETERMINED",
        f"{status} {body}")
fid49 = h.make_stored_file("movein")[0]
status, body = manager.call("POST", f"{G105}/restoration-determinations", {
    "expense_item_id": item49, "cause_kind": "NEGLIGENCE",
    "area": "壁", "basis": "入居時写真と対照",
    "move_in_evidence_ref": fid49, "evidence_ref": fid49})
h.check("9.6 determination with move-in evidence is DETERMINED",
        status == 201 and body["attribution_status"] == "DETERMINED",
        f"{status} {body}")

# ================================================================
# LC-50 OWNER_HELD external confirmation record
# ================================================================
lease50 = ended_lease()
party50 = primary_party(lease50)
dep50 = make_deposit(lease50, custodian="OWNER")
c50 = make_charge(lease50, 30000, debtor=party50)
set50 = create_settlement(dep50)
part50 = draft_part(set50)
status, body = confirm_part(part50, [
    {"target_kind": "CHARGE", "target_id": c50,
     "applied_amount": 30000}], 160000)
h.check("LC-50 OWNER_HELD deduction without owner evidence is refused",
        status == 409, f"{status} {body}")
fid50 = h.make_stored_file("owner-confirm")[0]
status, body = confirm_part(part50, [
    {"target_kind": "CHARGE", "target_id": c50,
     "applied_amount": 30000}], 160000, external_evidence_ref=fid50)
h.check("LC-50 OWNER_HELD deduction with evidence is a confirmation "
        "record", status == 200 and body["amount_d"] == 30000,
        f"{status} {body}")

# ================================================================
# LC-51 / LC-E17 four-amount model with a dispute reserve
# ================================================================
lease51 = ended_lease()
party51 = primary_party(lease51)
dep51 = make_deposit(lease51)
c51a = make_charge(lease51, 60000, debtor=party51)
c51b = make_charge(lease51, 40000, debtor=party51)
set51 = create_settlement(dep51)
status, body = manager.call("POST", f"{G105}/deposit-settlement-disputes", {
    "settlement_id": set51, "target_kind": "CHARGE", "target_id": c51b,
    "content": "原状回復費の負担割合に異議", "disputed_amount": 40000,
    "reserved_amount": 40000, "reserve_basis_ref": "agreement:tenant-51"})
h.check("9.5 dispute on an unconfirmed candidate is registrable",
        status == 201 and body["settlement_line_id"] is None,
        f"{status} {body}")
disp51 = body["id"] if status == 201 else 0
status, body = manager.call("POST", f"{G105}/deposit-settlement-disputes", {
    "settlement_id": set51, "target_kind": "CHARGE", "target_id": c51b,
    "content": "過大な分割", "disputed_amount": 90000,
    "reserved_amount": 90000, "reserve_basis_ref": "x"})
h.check("9.5 split amounts never exceed the item amount",
        status == 422, f"{status} {body}")
part51a = draft_part(set51)
status, body = confirm_part(part51a, [
    {"target_kind": "CHARGE", "target_id": c51b,
     "applied_amount": 40000}], 160000)
h.check("9.5 an OPEN-disputed item is excluded from confirmation",
        status == 409, f"{status} {body}")
status, body = confirm_part(part51a, [
    {"target_kind": "CHARGE", "target_id": c51a,
     "applied_amount": 60000}], 160000)
h.check("LC-E17 part 1: Q = 160,000 - 60,000 - 0 - 40,000 = 60,000",
        status == 200 and body["amount_q"] == 60000
        and body["amount_r"] == 40000, f"{status} {body}")
refund51 = body["refund_id"] if status == 200 else 0
status, body = manager.call(
    "POST", f"{G105}/deposit-settlement-disputes/{disp51}/resolve",
    {"resolution_ref": "agreement:tenant-51-final"})
h.check("9.5 dispute resolved by agreement", status == 200,
        f"{status} {body}")
part51b = draft_part(set51)
status, body = confirm_part(part51b, [
    {"target_kind": "CHARGE", "target_id": c51b,
     "applied_amount": 40000}], 160000)
h.check("LC-E17 part 2: B=100,000 H=60,000 R=0, Q = 0",
        status == 200 and body["amount_b"] == 100000
        and body["amount_h"] == 60000 and body["amount_q"] == 0,
        f"{status} {body}")
view = get_settlement(set51)
total_d = sum(p["amount_d"] for p in view["parts"]
              if p["status"] == "CONFIRMED")
total_q = sum(r["amount"] for r in view["refunds"])
h.check("LC-E17 cumulative deductions + obligations = 160,000",
        total_d + total_q == 160000, f"{total_d} {total_q}")
# LC-51: the H of an earlier part binds later parts (no over-obligation)
lease51b = ended_lease()
dep51b = make_deposit(lease51b, agreed=50000, received=50000)
set51b = create_settlement(dep51b)
p51b1 = draft_part(set51b, part_kind="EARLY_RETURN",
                   premise_kind="EARLY_RETURN",
                   basis_ref="agreement:early-51b")
status, body = confirm_part(p51b1, [], 40000)
h.check("LC-51 first part obligates only its authorised 40,000",
        status == 200 and body["amount_q"] == 40000,
        f"{status} {body}")
party51b = primary_party(lease51b)
c51b = make_charge(lease51b, 20000, debtor=party51b)
p51b2 = draft_part(set51b)
status, body = confirm_part(p51b2, [
    {"target_kind": "CHARGE", "target_id": c51b,
     "applied_amount": 20000}], 50000)
h.check("LC-51 negative Q (50,000-20,000-40,000) refuses as anomaly",
        status == 409, f"{status} {body}")
# LC-E18 sub-scenario: EARLY_RETURN authorised for only 60,000
lease18 = new_lease(status="OCCUPIED")
dep18 = make_deposit(lease18)
set18 = create_settlement(dep18)
p18 = draft_part(set18, part_kind="EARLY_RETURN",
                 premise_kind="EARLY_RETURN",
                 basis_ref="agreement:early-18")
status, body = confirm_part(p18, [], 60000)
h.check("LC-E18 Q = min(160,000, A = 60,000) = 60,000",
        status == 200 and body["amount_q"] == 60000
        and body["amount_r"] == 0, f"{status} {body}")
view = get_settlement(set18)
h.check("LC-E18 the remaining 100,000 simply stays in the balance",
        view["balance_b"] == 160000, str(view))

# ================================================================
# LC-46 refund attempts: UNKNOWN, returns, resubmission limits
# ================================================================
def execute_refund(refund_id):
    status, body = hq.call(
        "POST", f"{G105}/deposit-refunds/{refund_id}/instruct", {})
    h.require("refund instructed", status == 200, f"{status} {body}")
    return exec_c.call(
        "POST", f"{G105}/deposit-refunds/{refund_id}/execute", {})


status, body = execute_refund(refund1)
h.check("LC-46 refund execution creates a tracked attempt (mirror)",
        status == 200 and body.get("attempt_id"), f"{status} {body}")
att1 = body["attempt_id"] if status == 200 else 0
h.check("PATCH-03-01 source identity is DEPOSIT_REFUND:<id>",
        body.get("source_identity") == f"DEPOSIT_REFUND:{refund1}",
        str(body))
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att1}/result",
    {"result": "UNKNOWN"})
h.check("LC-46 UNKNOWN is recorded without touching the balance",
        status == 200 and deposit_row(dep1)[1] == 0,
        f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund1}/resubmit",
    {"not_debited_evidence_ref": "bank:unknown-pending"})
h.check("LC-46 no resubmission while UNKNOWN",
        status == 409, f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att1}/result",
    {"result": "CONFIRMED", "amount": 70000,
     "bank_evidence_ref": "bank:out-70000"})
h.check("LC-46 confirmed bank OUT settles the obligation atomically",
        status == 200 and deposit_row(dep1)[1] == 70000,
        f"{status} {body}")
# sub-scenario: partial return restores only the returned fragment
lease46 = ended_lease()
dep46 = make_deposit(lease46, agreed=70000, received=70000)
set46 = create_settlement(dep46)
part46 = draft_part(set46)
status, body = confirm_part(part46, [], 70000)
refund46 = body["refund_id"] if status == 200 else 0
status, body = execute_refund(refund46)
att46 = body["attempt_id"] if status == 200 else 0
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att46}/result",
    {"result": "CONFIRMED", "amount": 70000,
     "bank_evidence_ref": "bank:out-46"})
h.check("LC-46 sub: full confirmation first",
        status == 200 and deposit_row(dep46)[1] == 70000,
        f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att46}/result",
    {"result": "RETURNED", "amount": 20000,
     "bank_evidence_ref": "bank:return-46"})
h.check("LC-46 sub: a return is a dedicated reversal record",
        status == 200 and body.get("reversal_record_id"),
        f"{status} {body}")
h.check("LC-46 sub: only the returned 20,000 is restored",
        deposit_row(dep46)[1] == 50000, str(deposit_row(dep46)))
status, body = manager.call("GET", f"{G105}/deposit-refunds/{refund46}")
h.check("LC-46 sub: restored fragment is executable again",
        status == 200 and body["outstanding_amount"] == 20000
        and body["status"] == "PARTIALLY_SETTLED", f"{status} {body}")
status, body = execute_refund(refund46)
att46b = body["attempt_id"] if status == 200 else 0
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att46b}/result",
    {"result": "CONFIRMED", "amount": 20000,
     "bank_evidence_ref": "bank:out-46b"})
h.check("LC-46 sub: re-payment within the restored fragment only",
        status == 200 and deposit_row(dep46)[1] == 70000,
        f"{status} {body}")
# resubmission cap of 3 (FAILED + not-debited evidence)
lease46c = ended_lease()
dep46c = make_deposit(lease46c, agreed=30000, received=30000)
set46c = create_settlement(dep46c)
part46c = draft_part(set46c)
status, body = confirm_part(part46c, [], 30000)
refund46c = body["refund_id"] if status == 200 else 0
status, body = execute_refund(refund46c)
att = body["attempt_id"] if status == 200 else 0
ok_cap = True
for i in range(3):
    status, body = exec_c.call(
        "POST", f"{G105}/deposit-refund-attempts/{att}/result",
        {"result": "FAILED",
         "not_debited_evidence_ref": f"bank:nd-{i}"})
    if status != 200:
        ok_cap = False
        break
    status, body = exec_c.call(
        "POST", f"{G105}/deposit-refunds/{refund46c}/resubmit",
        {"not_debited_evidence_ref": f"bank:nd-{i}"})
    if status != 200:
        ok_cap = False
        break
    att = body["attempt_id"]
h.check("PATCH-03-01 resubmission up to 3 times with evidence",
        ok_cap, "")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att}/result",
    {"result": "FAILED", "not_debited_evidence_ref": "bank:nd-3"})
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund46c}/resubmit",
    {"not_debited_evidence_ref": "bank:nd-3"})
h.check("PATCH-03-01 beyond 3 resubmissions needs an executive ruling",
        status == 409, f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund46c}/resubmit",
    {"not_debited_evidence_ref": "bank:nd-3",
     "executive_decision_ref": "ruling:exec-46c"})
h.check("PATCH-03-01 executive ruling reopens resubmission",
        status == 200, f"{status} {body}")
# bank evidence belongs to exactly one attempt
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att1}/result",
    {"result": "CONFIRMED", "amount": 1,
     "bank_evidence_ref": "bank:out-46"})
h.check("PATCH-03-01 bank evidence cannot be reused across attempts",
        status in (400, 409), f"{status} {body}")

# ================================================================
# 9.3 open_items completion predicate
# ================================================================
lease93 = ended_lease()
party93 = primary_party(lease93)
dep93 = make_deposit(lease93, agreed=50000, received=50000)
set93 = create_settlement(dep93)
part93 = draft_part(set93)
status, body = confirm_part(part93, [], 50000, meter="EXCLUDED",
                            open_items=[{
                                "description": "最終検針の変動費",
                                "planned_route": "通常の未収として請求"}])
h.check("9.3 excluded meter item is persisted as an open_item",
        status == 200 and body.get("open_item_ids"), f"{status} {body}")
oi = body["open_item_ids"][0] if status == 200 else 0
status, body = manager.call(
    "GET", f"{G105}/deposit-settlements/{set93}/meter-closure")
h.check("9.3 meter closure is incomplete while items are open",
        status == 200 and body["meter_complete"] is False,
        f"{status} {body}")
status, body = manager.call("POST", f"{G105}/open-items/{oi}/complete", {
    "completion_basis": "RECOVERED"})
h.check("9.3 'billed' alone never completes an open item",
        status == 409, f"{status} {body}")
c93 = make_charge(lease93, 8000, debtor=party93)
pay_charge(c93, 8000, party93)
status, body = manager.call("POST", f"{G105}/open-items/{oi}/complete", {
    "completion_basis": "RECOVERED", "final_charge_id": c93})
h.check("9.3 completion by generated + recovered final charge",
        status == 200, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/deposit-settlements/{set93}/meter-closure")
h.check("9.3 meter closure completes when every item satisfies "
        "the predicate", status == 200
        and body["meter_complete"] is True, f"{status} {body}")

# ================================================================
# PATCH-04-02 document qualification
# ================================================================
status, body = manager.call(
    "GET", f"{G105}/deposit-settlement-parts/{part1}"
    "/document-qualification")
h.check("PATCH-04-02 qualification binds part + revision + snapshot",
        status == 200 and body["eligible"] is True
        and body["business_root_key"]
        == f"DEPOSIT-SETTLE:{set1}:{part1}"
        and body["source_fact_ref"]["snapshot_hash"],
        f"{status} {body}")
snap_hash = body["source_fact_ref"]["snapshot_hash"] \
    if status == 200 else ""
status, body = manager.call(
    "POST", f"{G105}/deposit-settlements/{set1}/attach-document",
    {"part_id": part1, "revision_seq": 0, "snapshot_hash": "0" * 64,
     "document_instance_id": 12345})
h.check("PATCH-04-02 a mismatched snapshot hash is refused",
        status == 409, f"{status} {body}")
status, body = manager.call(
    "POST", f"{G105}/deposit-settlements/{set1}/attach-document",
    {"part_id": part1, "revision_seq": 0, "snapshot_hash": snap_hash,
     "document_instance_id": 12345})
h.check("PATCH-04-02 document attaches only to the qualified part",
        status == 200, f"{status} {body}")
status, body = manager.call(
    "GET", f"{G105}/deposit-settlement-parts/{part51a}"
    "/document-qualification")
h.check("PATCH-04-02 each part carries its own document root",
        status == 200 and body["business_root_key"]
        == f"DEPOSIT-SETTLE:{set51}:{part51a}", f"{status} {body}")

# ================================================================
# 14.6-3 (a) correction hold blocks confirm + execution at the
# real entrances; (b) consumer-gate guard locks at commit points;
# positive control: bank-result registration is never blocked.
# ================================================================
lease_h = ended_lease()
party_h = primary_party(lease_h)
dep_h = make_deposit(lease_h)
set_h = create_settlement(dep_h)
part_h = draft_part(set_h)
case_h = int(h.sql(
    "SELECT id FROM termination_cases WHERE tenant_id=1 AND "
    f"subject_id={lease_h} ORDER BY id DESC LIMIT 1"))
root_h = int(h.sql(
    "SELECT root_event_id FROM lifecycle_events WHERE tenant_id=1 "
    f"AND subject_id={lease_h} AND event_kind='TERMINATION_EFFECTIVE' "
    "ORDER BY id DESC LIMIT 1"))
corr_h = add_event(lease_h, "TERMINATION_EFFECTIVE", "2026-11-30",
                   supersedes=root_h)
status, body = manager.call(
    "POST", f"{G105}/termination-cases/{case_h}/correction-intake",
    {"correction_event_id": corr_h})
h.check("14.6-3(a) fixture: B3 correction hold engages",
        status == 201 and body.get("hold_active"), f"{status} {body}")
status, body = confirm_part(part_h, [], 160000)
h.check("14.6-3(a) correction hold blocks settlement confirmation",
        status == 409, f"{status} {body}")
# a refund under the same contract is blocked at execution, while
# registering an already-occurred bank result is not blocked.
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund51}/execute", {})
h.check("14.6-3(a) correction hold blocks refund execution",
        status == 409, f"{status} {body}")
rel_ok = True
for domain in ("CONTRACT", "EVENT_ROOT"):
    status, body = exec_c.call(
        "POST", f"{G105}/termination-cases/{case_h}/correction-release",
        {"domain": domain, "root_event_id": root_h,
         "release_reason_code": "CORRECTION_REJECTED"})
    rel_ok = rel_ok and status == 200
h.check("14.6-3(a) fixture: hold released per domain",
        rel_ok, f"{status} {body}")
status, body = confirm_part(part_h, [], 160000)
h.check("14.6-3(a) confirmation proceeds after release",
        status == 200, f"{status} {body}")
refund_h = body["refund_id"] if status == 200 else 0
# (b) consumer gate: a blocked SETTLEMENT guard stops execution at
# the commit point; result registration stays open (positive control
# uses refund51's in-flight attempt below).
h.sql(
    "INSERT INTO block_registry (tenant_id, block_id, target_type, "
    "target_id, is_blocked, block_reason, set_by, set_at, "
    "set_reason, created_by, updated_by) VALUES (1, "
    f"(SELECT COALESCE(MAX(block_id),0)+1 FROM block_registry b), "
    f"'SETTLEMENT', {set_h}, 1, 'CORRECTION_PENDING', 2, "
    "UTC_TIMESTAMP(6), 'test', 2, 2) ON DUPLICATE KEY UPDATE "
    "is_blocked=1, block_reason='CORRECTION_PENDING'")
status, body = execute_refund(refund_h)
h.check("14.6-3(b) consumer gate blocks refund execution under a "
        "blocked guard", status == 409, f"{status} {body}")
h.sql(
    "UPDATE block_registry SET is_blocked=0 WHERE tenant_id=1 AND "
    f"target_type='SETTLEMENT' AND target_id={set_h}")
status, body = execute_refund(refund_h)
h.check("14.6-3(b) execution proceeds once the guard clears",
        status == 200 and body.get("attempt_id"), f"{status} {body}")
att_h = body["attempt_id"] if status == 200 else 0
h.sql(
    "UPDATE block_registry SET is_blocked=1 WHERE tenant_id=1 AND "
    f"target_type='SETTLEMENT' AND target_id={set_h}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refund-attempts/{att_h}/result",
    {"result": "CONFIRMED", "amount": 160000,
     "bank_evidence_ref": "bank:out-hold-positive"})
h.check("14.6-3 positive control: occurred bank results register "
        "even under a hold", status == 200, f"{status} {body}")
h.sql(
    "UPDATE block_registry SET is_blocked=0 WHERE tenant_id=1 AND "
    f"target_type='SETTLEMENT' AND target_id={set_h}")

# ================================================================
# LC-40 deposit side: handover paths (a) and (b)
# ================================================================
old_a = new_lease(status="TERMINATION_PENDING", start="2024-12-01")
new_a = new_lease(status="SIGNED", start="2026-12-01")
add_case(old_a, legal_end="2026-12-01")
dep_a = make_deposit(old_a, agreed=100000, received=100000)
fid_a = h.make_stored_file("handover-a")[0]
status, body = manager.call(
    "POST", f"{G105}/leases/{old_a}/handover-arrangement", {
        "new_lease_id": new_a, "deposit_path": "RETURN",
        "evidence_ref": f"stored_file:{fid_a}", "effective_date": "2026-12-01"})
h.check("LC-40(a) handover arrangement recorded first",
        status == 201, f"{status} {body}")
set_a = create_settlement(dep_a)
part_a = draft_part(set_a, premise_kind="RECONTRACT")
status, body = confirm_part(part_a, [], 100000)
h.check("LC-40(a) branch (ii) part confirms on the arrangement "
        "alone (no handover event yet)",
        status == 200 and body["amount_q"] == 100000,
        f"{status} {body}")
refund_a = body["refund_id"] if status == 200 else 0
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund_a}/execute", {})
h.check("14.6-3(c) pre-handover refund has no execution eligibility",
        status == 409, f"{status} {body}")
status, body = manager.call("POST", f"{G105}/recontract-handover", {
    "old_lease_id": old_a, "new_lease_id": new_a,
    "effective_date": "2026-12-01"})
h.check("LC-40(a) handover atomic commit completes",
        status == 200, f"{status} {body}")
status, body = execute_refund(refund_a)
h.check("LC-40(a) refund becomes executable after the handover",
        status == 200 and body.get("attempt_id"), f"{status} {body}")
# path (b): conversion inside one conversion_group
old_b = new_lease(status="TERMINATION_PENDING", start="2024-12-01")
new_b = new_lease(status="SIGNED", start="2026-12-01")
add_case(old_b, legal_end="2026-12-01")
dep_b = make_deposit(old_b, agreed=100000, received=100000)
dep_b_new = make_deposit(new_b, agreed=100000, received=0)
fid_b = h.make_stored_file("handover-b")[0]
status, body = manager.call(
    "POST", f"{G105}/leases/{old_b}/handover-arrangement", {
        "new_lease_id": new_b, "deposit_path": "CONVERSION",
        "evidence_ref": f"stored_file:{fid_b}", "effective_date": "2026-12-01"})
h.check("LC-40(b) conversion arrangement recorded",
        status == 201, f"{status} {body}")
set_b = create_settlement(dep_b)
part_b = draft_part(set_b, premise_kind="RECONTRACT")
status, body = confirm_part(part_b, [], 100000)
refund_b = body["refund_id"] if status == 200 else 0
h.check("LC-40(b) branch (ii) part confirms",
        status == 200 and refund_b, f"{status} {body}")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund_b}/convert",
    {"new_deposit_id": dep_b_new})
h.check("LC-40(b) conversion applies inside one transaction",
        status == 200 and body.get("conversion_group_id"),
        f"{status} {body}")
h.check("LC-40(b) old decrease = obligation offset = new increase",
        deposit_row(dep_b)[2] == 100000
        and deposit_row(dep_b_new)[0] == 100000, "")
status, body = exec_c.call(
    "POST", f"{G105}/deposit-refunds/{refund_b}/convert",
    {"new_deposit_id": dep_b_new})
h.check("LC-40(b) one arrangement yields exactly one conversion "
        "group", status == 409, f"{status} {body}")

# ================================================================
# 9.5 recovery claims + PATCH-03-10 (application / offset / caps)
# ================================================================
# over-refund: pay refund1 out fully is already done (70,000). Revise
# part1 down to A=40,000 -> the refunded excess becomes recoverable
# only with an independent basis.
status, body = exec_c.call(
    "POST", f"{G105}/deposit-settlement-parts/{part1}/revise", {
        "lines": [
            {"target_kind": "CHARGE", "target_id": c1a,
             "applied_amount": 32000},
            {"target_kind": "EXPENSE_LIABILITY", "target_id": l1a,
             "applied_amount": 58000}],
        "authorized_amount": 40000, "reason": "合意による更正"})
h.check("9.5 part revision recomputes the obligation (70,000 -> "
        "40,000)", status == 200 and body["amount_q"] == 40000,
        f"{status} {body}")
charges_before = int(h.sql("SELECT COUNT(*) FROM rent_charges "
                           "WHERE tenant_id=1"))
status, body = manager.call("POST", f"{G105}/recovery-claims", {
    "part_id": part1, "revision_seq": 1,
    "basis_kind": "AGREEMENT_EVENT", "basis_id": 0, "amount": 30000,
    "debtor_party_id": party1, "source_fund_category": "DEPOSIT"})
h.check("9.5 manual claim creation is refused (SYSTEM only)",
        status == 403, f"{status} {body}")
ev_rc = add_event(lease1, "RECOVERY_CLAIM_BASIS", "2026-12-05")
status, body = svc.call("POST", f"{G105}/recovery-claims", {
    "part_id": part1, "revision_seq": 1,
    "basis_kind": "AGREEMENT_EVENT", "basis_id": ev_rc,
    "amount": 30000, "debtor_party_id": party1,
    "source_fund_category": "DEPOSIT"})
h.check("9.5 claim generated from a new agreement fact",
        status == 201, f"{status} {body}")
claim1 = body["id"] if status == 201 else 0
status, body = svc.call("POST", f"{G105}/recovery-claims", {
    "part_id": part1, "revision_seq": 1,
    "basis_kind": "AGREEMENT_EVENT", "basis_id": ev_rc,
    "amount": 30000, "debtor_party_id": party1,
    "source_fund_category": "DEPOSIT"})
h.check("9.5 the (revision, basis) pair is unique: no double claim",
        status == 409, f"{status} {body}")
h.check("9.5 claim generation never creates a charge",
        int(h.sql("SELECT COUNT(*) FROM rent_charges "
                  "WHERE tenant_id=1")) == charges_before, "")
pay_other = make_payment(party1, 10000)
other_party = h.clone_row("parties", party1, {
    "party_code": f"'{rk('pty')}'",
    "display_name": "'別人 太郎'"}, "display_name='別人 太郎'")
pay_wrong = make_payment(other_party, 10000)
status, body = hq.call(
    "POST", f"{G105}/recovery-claims/{claim1}/apply-payment",
    {"payment_id": pay_wrong, "amount": 10000,
     "attribution_fund_account_id": FUND_ACCOUNT})
h.check("PATCH-03-10 three-way mismatch (payer) refuses application",
        status == 409, f"{status} {body}")
status, body = hq.call(
    "POST", f"{G105}/recovery-claims/{claim1}/apply-payment",
    {"payment_id": pay_other, "amount": 10000,
     "attribution_fund_account_id": FUND_ACCOUNT})
h.check("PATCH-03-10 payment application is a first-class target",
        status == 200 and body["recovered_amount"] == 10000
        and body["remaining_amount"] == 20000, f"{status} {body}")
# spec numeric example: C = 50,000, L = 20,000, H = 0 -> cap 20,000.
# The offset liability is a 20,000 refund obligation owed to the
# same party (party_oc); the claim is generated against that
# party's own settlement part.
lease_oc = ended_lease()
party_oc = primary_party(lease_oc)
dep_oc = make_deposit(lease_oc, agreed=20000, received=20000)
set_oc = create_settlement(dep_oc)
part_oc = draft_part(set_oc)
status, body = confirm_part(part_oc, [], 20000)
refund_oc = body["refund_id"] if status == 200 else 0
ev_rc2 = add_event(lease_oc, "RECOVERY_CLAIM_BASIS", "2026-12-06")
status, body = svc.call("POST", f"{G105}/recovery-claims", {
    "part_id": part_oc, "revision_seq": 0,
    "basis_kind": "AGREEMENT_EVENT", "basis_id": ev_rc2,
    "amount": 50000, "debtor_party_id": party_oc,
    "source_fund_category": "DEPOSIT"})
claim2 = body["id"] if status == 201 else 0
h.check("PATCH-03-10 second claim generated", status == 201,
        f"{status} {body}")
h.sql(
    "INSERT INTO block_registry (tenant_id, block_id, target_type, "
    "target_id, is_blocked, block_reason, set_by, set_at, "
    "set_reason, created_by, updated_by) VALUES (1, "
    "(SELECT COALESCE(MAX(block_id),0)+1 FROM block_registry b), "
    f"'SETTLEMENT', {set_oc}, 1, 'CORRECTION_PENDING', 2, "
    "UTC_TIMESTAMP(6), 'test', 2, 2) ON DUPLICATE KEY UPDATE "
    "is_blocked=1, block_reason='CORRECTION_PENDING'")
status, body = exec_c.call(
    "POST", f"{G105}/recovery-claims/{claim2}/offset",
    {"liability_refund_id": refund_oc, "amount": 50000,
     "legal_basis_ref": "law:offset-51", "drafted_by": HQ_USER})
h.check("14.6-3(b) consumer gate also blocks the offset commit "
        "point", status == 409, f"{status} {body}")
h.sql(
    "UPDATE block_registry SET is_blocked=0 WHERE tenant_id=1 AND "
    f"target_type='SETTLEMENT' AND target_id={set_oc}")
status, body = exec_c.call(
    "POST", f"{G105}/recovery-claims/{claim2}/offset",
    {"liability_refund_id": refund_oc, "amount": 50000,
     "legal_basis_ref": "law:offset-51", "drafted_by": HQ_USER})
h.check("PATCH-03-10 offset is capped at min(C, L - H) = 20,000",
        status == 200 and body["offset_amount"] == 20000
        and body["remaining_amount"] == 30000, f"{status} {body}")
h.check("PATCH-03-10 both sides decrease in the same transaction",
        int(h.sql("SELECT settled_amount FROM deposit_refunds "
                  f"WHERE id={refund_oc}")) == 20000, "")
status, body = manager.call("GET", f"{G105}/recovery-claims/{claim2}")
offset_record = body.get("last_offset_record_id") \
    if status == 200 else None
status, body = exec_c.call(
    "POST", f"{G105}/recovery-claims/{claim2}/reverse",
    {"record_id": offset_record, "amount": 20000})
h.check("PATCH-03-10 offset reversal restores both sides atomically",
        status == 200 and body["remaining_amount"] == 50000,
        f"{status} {body}")
h.check("PATCH-03-10 reversal restores the liability side too",
        int(h.sql("SELECT settled_amount FROM deposit_refunds "
                  f"WHERE id={refund_oc}")) == 0, "")

h.finish()
