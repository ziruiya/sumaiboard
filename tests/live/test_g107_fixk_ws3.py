"""G1-07 FIX-K WS-3 live suite: LC-55 provide-time stage revalidation
must evaluate the stage as of the business date frozen in the case's
extraction_snapshot (F-R5-07, ruling K-5 form A).

Red form (baseline be8ea70): a REMINDER created against a business
as_of is refused with 409 at provide time once the execution date has
crossed the stage boundary (the stage is recomputed with the
execution date). Missing snapshot as_of silently falls back to the
execution date on the baseline.

Stack: main (127.0.0.1:19399, pinned clock 2026-11-30). Exit = failures.
"""
import json
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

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

G105 = "/api/rental/g105"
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
    return f"FIXK3-{tag}-{uuid.uuid4().hex[:10]}"


def new_lease():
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
        "application_id": "NULL", "status": "'OCCUPIED'",
        "start_date": "'2026-11-01'", "scheduled_end_date": "NULL",
        "rent_amount": "85000", "common_fee_amount": "0",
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


def primary_party(lease_id):
    return int(h.sql(
        "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
        f"AND lease_id={lease_id} AND party_role='LESSEE' "
        "AND is_primary=1 LIMIT 1"))


def other_party(exclude):
    return int(h.sql(
        "SELECT id FROM parties WHERE tenant_id=1 "
        f"AND id<>{exclude} ORDER BY id LIMIT 1"))


def make_charge(lease_id, amount, due, debtor, creditor):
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
        "creditor_source": "'ORIGINAL_LANDLORD'",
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


def extract(lease_id, as_of=None):
    payload = {"lease_id": lease_id}
    if as_of:
        payload["as_of"] = as_of
    status, body = manager.call("POST", f"{G105}/dunning/extract", payload)
    assert status == 200, (status, body)
    return body


def case_of(lease_id):
    status, body = manager.call("GET", f"{G105}/dunning-cases")
    for case in body if isinstance(body, list) else []:
        if case["lease_id"] == lease_id:
            return case
    raise AssertionError(f"no case for lease {lease_id}")


def make_doc(case_id, debtor, doc_type="DUNNING_REMINDER", seq=1,
             client=None):
    client = client or manager
    status, body = client.call("POST", f"{G105}/documents", {
        "document_type": doc_type,
        "business_root_key": f"DUNNING:{case_id}:{seq}",
        "management_contract_id": SEED_CONTRACT,
        "recipient_party_id": debtor})
    assert status == 201, (status, body)
    doc_id = body["id"]
    status, body = client.call(
        "POST", f"{G105}/documents/{doc_id}/issue", {})
    assert status == 200, (status, body)
    return doc_id


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


# ---------------------------------------------------------------------------
# Case A (direction 1): as_of stage 1 (30 days), execution date stage 2.
# due 2026-09-30; as_of 2026-10-30 -> 30 days -> stage 1 (REMINDER).
# execution 2026-11-30 -> 61 days -> stage 2. Baseline: provide 409.
# ---------------------------------------------------------------------------
lease_a = new_lease()
debtor_a = primary_party(lease_a)
make_charge(lease_a, 40000, "2026-09-30", debtor_a, other_party(debtor_a))
extract(lease_a, as_of="2026-10-30")
case_a = case_of(lease_a)
snap_a = json.loads(case_a["extraction_snapshot"])
check("FIXK3-A0 extraction froze the business as_of in the snapshot",
      snap_a.get("as_of") == "2026-10-30", f"{snap_a.get('as_of')}")
doc_a = make_doc(case_a["id"], debtor_a)
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_a}/provide", {"method": "PAPER"})
check("FIXK3-A1 provide succeeds: stage is revalidated as of the "
      "frozen extraction as_of (stage 1), not the execution date "
      "(stage 2) -- baseline refuses with 409 here",
      status == 200 and body.get("provision_started") is True,
      f"{status} {body}")

# ---------------------------------------------------------------------------
# Case B (direction 2): as_of stage 2, execution date stage 1.
# due 2026-11-14; as_of 2026-12-15 -> 31 days -> stage 2 (DEMAND).
# execution 2026-11-30 -> 16 days -> stage 1. DEMAND is executive-issued.
# ---------------------------------------------------------------------------
lease_b = new_lease()
debtor_b = primary_party(lease_b)
make_charge(lease_b, 40000, "2026-11-14", debtor_b, other_party(debtor_b))
extract(lease_b, as_of="2026-12-15")
case_b = case_of(lease_b)
doc_b = make_doc(case_b["id"], debtor_b, doc_type="DUNNING_DEMAND",
                 client=exec_c)
status, body = exec_c.call(
    "POST", f"{G105}/documents/{doc_b}/provide", {"method": "PAPER"})
check("FIXK3-B1 DEMAND provides: stage revalidation uses the frozen "
      "as_of (stage 2) even though the execution date is only stage 1 "
      "-- baseline refuses with 409 here",
      status == 200 and body.get("provision_started") is True,
      f"{status} {body}")

# ---------------------------------------------------------------------------
# Case C: extraction_snapshot without as_of -> fail-closed explicit 409.
# due 2026-11-10: execution stage is 1, so the baseline provide SUCCEEDS
# (silent fallback); the fixed form must refuse explicitly.
# ---------------------------------------------------------------------------
lease_c = new_lease()
debtor_c = primary_party(lease_c)
make_charge(lease_c, 40000, "2026-11-10", debtor_c, other_party(debtor_c))
extract(lease_c, as_of="2026-11-30")
case_c = case_of(lease_c)
h.sql("UPDATE dunning_cases SET extraction_snapshot='{}' "
      f"WHERE id={case_c['id']}")
doc_c = make_doc(case_c["id"], debtor_c)
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_c}/provide", {"method": "PAPER"})
check("FIXK3-C1 missing extraction as_of is fail-closed: provide is "
      "refused explicitly (409), never a silent execution-date fallback "
      "-- baseline provides normally here",
      status == 409, f"{status} {body}")

# ---------------------------------------------------------------------------
# Case D: revalidation is NOT weakened -- once the unpaid amount is
# gone, provide still 409s under the frozen-as_of evaluation.
# ---------------------------------------------------------------------------
lease_d = new_lease()
debtor_d = primary_party(lease_d)
charge_d = make_charge(lease_d, 40000, "2026-09-30", debtor_d,
                       other_party(debtor_d))
extract(lease_d, as_of="2026-10-30")
case_d = case_of(lease_d)
doc_d = make_doc(case_d["id"], debtor_d)
pay_charge(charge_d, 40000, debtor_d)
status, body = manager.call(
    "POST", f"{G105}/documents/{doc_d}/provide", {"method": "PAPER"})
check("FIXK3-D1 LC-55 other elements intact: with the unpaid amount "
      "extinguished, provide still refuses with 409",
      status == 409, f"{status} {body}")

h.finish()
