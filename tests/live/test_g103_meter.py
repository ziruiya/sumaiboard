"""G1-03 B4 live tests: metering (section 11, E-03 option 1).

EX-28 basic fee once per metering unit, EX-29 attribution order
(month-end lease first, then last valid lease of the month),
EX-30 revision-only correction of readings, EX-31 missing reading
blocks without estimation. Also spec EX-11 arithmetic (4,125).
Stack: g103test. Exit = failure count.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

sql("DELETE FROM month_closes WHERE period IN ('2026-11','2026-12')")
manager = demo(2)  # store_manager -> manager role

CHARGE_TYPE_ID = int(sql("SELECT id FROM charge_types ORDER BY id LIMIT 1"))
status, plan = exec1.call("POST", f"{G103}/utility-tariff-plans", {
    "meter_type": "WATER", "charge_type_id": CHARGE_TYPE_ID,
    "basic_fee_amount": 1000, "unit_price": "250.0000",
    "rounding_rule": "FLOOR", "effective_from": "2026-01-01"})
if status != 201:
    existing = sql("SELECT COUNT(*) FROM utility_tariff_plans WHERE "
                   "meter_type='WATER' AND basic_fee_amount=1000 "
                   "AND status='ACTIVE'")
    assert existing >= "1", (status, plan)

# pick a unit + lease valid across 2026-11 with a management contract
row = sql("""SELECT l.id, l.unit_id FROM leases l
             JOIN management_contract_units cu ON cu.unit_id=l.unit_id
             WHERE l.start_date<='2026-11-01'
               AND (l.actual_move_out_date IS NULL
                    OR l.actual_move_out_date>='2026-11-30')
               AND cu.valid_from<='2026-11-30'
               AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
             LIMIT 1""")
lease_a, unit_a = [int(x) for x in row.split("\t")]

def make_meter(code, unit_id):
    import random
    code = f"{code}-{random.randint(100, 999)}"
    status, body = finance.call("POST", f"{G103}/utility-meters", {
        "meter_code": code, "unit_id": unit_id, "meter_type": "WATER",
        "installed_from": "2026-01-01"})
    assert status == 201, (status, body)
    return body["id"]

def make_reading(meter_id, lease_id, previous, current, month="2026-11-01",
                 day="2026-11-30"):
    status, body = manager.call("POST", f"{G103}/meter-readings", {
        "meter_id": meter_id, "lease_id": lease_id, "reading_date": day,
        "service_month": month, "previous_value": previous,
        "current_value": current})
    assert status == 201, (status, body)
    return body["id"]

# --- EX-11 arithmetic + EX-30 revision discipline ----------------------------
meter_a = make_meter("B4-M-A", unit_a)
reading_a = make_reading(meter_a, lease_a, "100.0", "112.5")
status, body = manager.call("POST", f"{G103}/meter-readings/{reading_a}/edit",
                            {"current_value": "112.5"})
check("EX-30a DRAFT reading can still be edited",
      status == 200, str(body)[:160])
manager.call("POST", f"{G103}/meter-readings/{reading_a}/confirm", {})
status, body = manager.call("POST", f"{G103}/meter-readings/{reading_a}/edit",
                            {"current_value": "113.0"})
check("EX-30b confirmed reading refuses direct edit (revision only)",
      status == 409, str(status))
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_a, "meter_type": "WATER", "service_month": "2026-11-01"})
check("EX-11 usage 12.5 x 250 + basic 1000 = 4,125 charge",
      status == 201 and len(body["charges"]) == 1
      and body["charges"][0]["amount"] == 4125
      and body["charges"][0]["basic_fee"] == 1000, str(body)[:300])
charge_a = body["charges"][0]["charge_id"]
status, rev = manager.call("POST", f"{G103}/meter-readings/{reading_a}/revise",
                           {"current_value": "113.0"})
check("EX-30c correction is a new revision superseding the old",
      status == 201 and rev["revision"] == 2
      and sql(f"SELECT status FROM meter_readings WHERE id={reading_a}")
      == "SUPERSEDED", str(rev)[:200])
check("EX-30d revision cancels the old charge (no silent rewrite)",
      sql(f"SELECT status FROM rent_charges WHERE id={charge_a}")
      == "CANCELLED")
manager.call("POST", f"{G103}/meter-readings/{rev['id']}/confirm", {})
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_a, "meter_type": "WATER", "service_month": "2026-11-01"})
check("EX-30e re-finalize charges the revised usage 13.0 -> 4,250",
      status == 201 and body["charges"][0]["amount"] == 4250,
      str(body)[:240])

# --- EX-28: basic fee once per metering unit ----------------------------------
row = sql("""SELECT l.id, l.unit_id FROM leases l
             JOIN management_contract_units cu ON cu.unit_id=l.unit_id
             WHERE l.id<>{} AND l.start_date<='2026-11-01'
               AND (l.actual_move_out_date IS NULL
                    OR l.actual_move_out_date>='2026-11-30')
               AND cu.valid_from<='2026-11-30'
               AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
             LIMIT 1""".format(lease_a))
lease_b, unit_b = [int(x) for x in row.split("\t")]
meter_b1 = make_meter("B4-M-B1", unit_b)
meter_b2 = make_meter("B4-M-B2", unit_b)
r_b1 = make_reading(meter_b1, lease_b, "0", "13")
r_b2 = make_reading(meter_b2, lease_b, "0", "5")
manager.call("POST", f"{G103}/meter-readings/{r_b1}/confirm", {})
manager.call("POST", f"{G103}/meter-readings/{r_b2}/confirm", {})
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_b, "meter_type": "WATER", "service_month": "2026-11-01"})
check("EX-28 two meters, one billing unit: basic fee charged exactly once "
      "(1000 + (13+5)x250 = 5,500)",
      status == 201 and len(body["charges"]) == 1
      and body["charges"][0]["amount"] == 5500
      and body["charges"][0]["basic_fee"] == 1000, str(body)[:300])

# --- EX-29 / EX-33: month-end vacancy -> last valid lease of the month --------
unit_c = int(sql("""SELECT cu.unit_id FROM management_contract_units cu
             WHERE cu.valid_from<='2026-11-30'
               AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
               AND NOT EXISTS (SELECT 1 FROM leases l WHERE l.unit_id=cu.unit_id
                 AND l.start_date<='2026-11-30'
                 AND (l.actual_move_out_date IS NULL
                      OR l.actual_move_out_date>='2026-11-30'))
             LIMIT 1"""))
lease_c = clone_row("leases", lease_a, {
    "lease_code": "'B4-LEASE-C'", "unit_id": str(unit_c),
    "application_id": "NULL",
    "start_date": "'2026-11-01'", "actual_move_out_date": "'2026-11-20'",
    "scheduled_end_date": "'2026-11-20'", "status": "'ENDED'"},
    "lease_code='B4-LEASE-C'")
meter_c = make_meter("B4-M-C", unit_c)
r_c = make_reading(meter_c, lease_c, "100.0", "108.0", day="2026-11-20")
manager.call("POST", f"{G103}/meter-readings/{r_c}/confirm", {})
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_c, "meter_type": "WATER", "service_month": "2026-11-01"})
check("EX-29/33 no month-end lease: basic fee lands on the month's last "
      "valid (already ended) lease; charge 3,000 is generated",
      status == 201 and body["basic_fee_attributed_lease_id"] == lease_c
      and body["charges"][0]["amount"] == 3000
      and body["charges"][0]["lease_id"] == lease_c, str(body)[:300])

# --- EX-31: missing reading blocks, no estimation ------------------------------
row = sql("""SELECT l.id, l.unit_id FROM leases l
             JOIN management_contract_units cu ON cu.unit_id=l.unit_id
             WHERE l.id NOT IN ({},{},{}) AND cu.valid_from<='2026-11-30'
               AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
             LIMIT 1""".format(lease_a, lease_b, unit_c))
lease_d, unit_d = [int(x) for x in row.split("\t")]
meter_d = make_meter("B4-M-D", unit_d)
status, body = finance.call("POST", f"{G103}/utility/finalize-month", {
    "unit_id": unit_d, "meter_type": "WATER", "service_month": "2026-11-01"})
check("EX-31 missing reading is a blocker, never estimated",
      status == 422 and any("欠測" in b for b in blockers_of(body)),
      str(body)[:240])
check("EX-31b no charge was created for the missing-reading unit",
      sql("SELECT COUNT(*) FROM rent_charges WHERE source_type="
          f"'UTILITY_METERING' AND lease_id={lease_d}") == "0")

finish()
