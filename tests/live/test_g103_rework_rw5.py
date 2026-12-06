"""G1-03 RW-5 live tests: metering / reports / month-close / opening
rework (M-08, M-11, M-12, M-27, M-28, M-29, M-30, M-32, M-36).

Runs LAST among the g103 suites. Stack: g103test.
Exit = failure count.
"""
import subprocess
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from b4harness import *  # noqa: F401,F403

activate_cutover()
account_id = make_account("RW5-MAIN")
profile_id = make_profile()
manager = demo(2)  # store_manager -> manager role
_existing = sql("SELECT id FROM remittance_destinations "
                f"WHERE payee_party_id={PAYEE_PARTY} "
                "AND status='ACTIVE' ORDER BY id LIMIT 1")
dest_id = int(_existing) if _existing else \
    make_destination(PAYEE_PARTY, "ﾔﾏﾀﾞﾀﾛｳ")
sql("DELETE FROM month_closes WHERE period IN ('2027-05','2027-06')")


def opening_import(payload):
    """M-32 lifecycle driver (register -> validate -> confirm)."""
    items = payload["items"]
    control = {"count": len(items),
               "amount": sum(int(i["amount"]) for i in items)}
    status, body = finance.call("POST", f"{G103}/opening-imports",
                                {**payload, "control_totals": control})
    assert status == 201, (status, body)
    if not body.get("registered"):
        return 201, body
    batch_id = body["batch_id"]
    s2, b2 = finance.call(
        "POST", f"{G103}/opening-imports/{batch_id}/validate", {})
    assert s2 == 200, (s2, b2)
    s3, b3 = exec1.call(
        "POST", f"{G103}/opening-imports/{batch_id}/confirm", {})
    assert s3 == 201, (s3, b3)
    return s3, b3


def insert_skipped(contract_id, month):
    sql(f"""INSERT INTO contract_month_dispositions
            (tenant_id, management_contract_id, period_month, revision,
             result, reason, evidence_snapshot, registered_by,
             confirmed_by, status)
            VALUES (1, {contract_id}, '{month}', 1, 'SKIPPED', '対象なし',
                    '{{"charges":0}}', 3, 4, 'CONFIRMED')""")


def skipped_status(contract_id, month):
    return sql("SELECT status FROM contract_month_dispositions "
               f"WHERE management_contract_id={contract_id} "
               f"AND period_month='{month}' ORDER BY id DESC LIMIT 1")


# =====================================================================
# M-08: SKIPPED invalidation covers the fact's actual evidence range
# =====================================================================
c08 = clone_contract("RW5M08")
insert_skipped(c08, "2026-11-01")
insert_skipped(c08, "2026-12-01")
pay08, _ = make_payment(account_id, profile_id, "TXN-RW5-M08",
                        "2027/04/05", 10000, TENANT_NAME)
attribute(pay08, c08)
check("RW5-M08a attribution (contract-wide evidence) invalidates the "
      "SKIPPED of the payment's own month",
      skipped_status(c08, "2026-11-01") == "INVALIDATED")
check("RW5-M08b the SAME fact also invalidates the other month's "
      "SKIPPED (evidence is contract-wide, not only this row)",
      skipped_status(c08, "2026-12-01") == "INVALIDATED")

c08b = clone_contract("RW5M08B")
charge08 = clone_charge(c08b, 5000, "2026-11-01", "RW5M08B")
pay08b, _ = make_payment(account_id, profile_id, "TXN-RW5-M08B",
                         "2027/04/06", 5000, TENANT_NAME)
attribute(pay08b, c08b)
insert_skipped(c08b, "2026-11-01")
insert_skipped(c08b, "2026-12-01")
allocate(pay08b, charge08, 5000)
check("RW5-M08c a month-bound fact (allocation) invalidates its own "
      "month's SKIPPED",
      skipped_status(c08b, "2026-11-01") == "INVALIDATED")
check("RW5-M08d ...and leaves the other month's SKIPPED untouched "
      "(range follows the evidence, no wider)",
      skipped_status(c08b, "2026-12-01") == "CONFIRMED")

# =====================================================================
# M-27: management-fee segmentation from frozen truth
# =====================================================================
def generate_fee(contract_id, month):
    return finance.call("POST", f"{G103}/management-fees/generate",
                        {"management_contract_id": contract_id,
                         "period_month": month})


# (a) snapshot truth beats a later ACTIVE plan version with another rate
c27 = clone_contract("RW5F1")
p27a = make_plan("RW5F1", 1, "0.050000", effective_from="2026-11-01",
                 effective_to="2026-11-16")
p27b = make_plan("RW5F1", 2, "0.500000", effective_from="2026-11-16")
set_terms(c27, p27a, plan_snapshot(p27a, "RW5F1", 1, "0.050000"),
          effective_from="2026-11-01", effective_to="2026-11-16",
          terms_version=1)
set_terms(c27, p27b, plan_snapshot(p27b, "RW5F1", 2, "0.060000"),
          effective_from="2026-11-16", terms_version=2)
clone_charge(c27, 300000, "2026-11-01", "RW5F1")
status, body = generate_fee(c27, "2026-11-01")
check("RW5-M27a fee uses each segment's FROZEN snapshot plan "
      "(150000x5% + 150000x6% = 16500), not the ACTIVE 50% version",
      status == 200 and body["results"][0]["amount"] == 16500,
      str(body)[:240])
root27 = body["results"][0]["accrual_id"]
status, fam = finance.call("GET", f"{G103}/management-fees/{root27}")
segs27 = fam["basis_detail"]["segments"]
check("RW5-M27b basis_detail records the frozen source per segment",
      len(segs27) == 2
      and all(sg["plan_source"] == "TERMS_SNAPSHOT" for sg in segs27)
      and segs27[0]["rate"] == "0.050000"
      and segs27[1]["rate"] == "0.060000", str(segs27)[:240])

# (b) segment base from the charge's REAL applicable interval
c27b = clone_contract("RW5F2")
p27c = make_plan("RW5F2", 1, "0.050000", effective_from="2026-11-01",
                 effective_to="2026-11-16")
p27d = make_plan("RW5F2", 2, "0.060000", effective_from="2026-11-16")
set_terms(c27b, p27c, plan_snapshot(p27c, "RW5F2", 1, "0.050000"),
          effective_from="2026-11-01", effective_to="2026-11-16",
          terms_version=1)
set_terms(c27b, p27d, plan_snapshot(p27d, "RW5F2", 2, "0.060000"),
          effective_from="2026-11-16", terms_version=2)
charge27 = clone_charge(c27b, 150000, "2026-11-01", "RW5F2")
sql(f"""UPDATE rent_charges SET service_from='2026-11-01',
        service_to='2026-11-15' WHERE id={charge27}""")
status, body = generate_fee(c27b, "2026-11-01")
check("RW5-M27c a charge really applicable 11-01..11-15 is based "
      "wholly in segment 1 (150000x5% = 7500); the monthly total is "
      "never smeared across both segments by day ratio",
      status == 200 and body["results"][0]["amount"] == 7500,
      str(body)[:240])

# (c) grouping rounds by the group's frozen rounding_rule
c27c = clone_contract("RW5F3")
p27e = make_plan("RW5F3", 1, "0.050000")
snap27 = plan_snapshot(p27e, "RW5F3", 1, "0.050000")
snap27["rounding_rule"] = "ROUND"
set_terms(c27c, p27e, snap27)
clone_charge(c27c, 100050, "2026-11-01", "RW5F3")
status, body = generate_fee(c27c, "2026-11-01")
check("RW5-M27d group rounding follows the frozen ROUND rule "
      "(100050x5% = 5002.5 -> 5003, not FLOOR 5002)",
      status == 200 and body["results"][0]["amount"] == 5003,
      str(body)[:240])

# =====================================================================
# M-36: rent segmentation -- every segment its own frozen snapshot
# =====================================================================
def ensure_terms_coverage():
    """Fixture hygiene: the pre-existing M-01 whole-run guard aborts
    global generation when ANY candidate lease has no terms version
    at all. One earlier-batch fixture lease (B4-LEASE-C) was created
    without versions; give every such lease a minimal EFFECTIVE
    version so the RW-5 generation calls can run. Additive only."""
    bad = sql("""SELECT GROUP_CONCAT(l.id) FROM leases l
        WHERE l.status IN ('SIGNED','OCCUPIED','TERMINATION_PENDING',
                           'ENDED')
          AND COALESCE(l.actual_move_in_date,l.start_date)<='2026-11-30'
          AND COALESCE(l.actual_move_out_date,
                       l.scheduled_move_out_date,l.scheduled_end_date,
                       '2026-11-30')>='2026-11-01'
          AND NOT EXISTS (SELECT 1 FROM lease_terms_versions v
              WHERE v.contract_id=l.id
                AND v.version_status<>'SUPERSEDED'
                AND v.effective_from<=LEAST('2026-11-30',
                    COALESCE(l.actual_move_out_date,
                             l.scheduled_move_out_date,
                             l.scheduled_end_date,'2026-11-30'))
                AND (v.effective_to IS NULL OR v.effective_to>
                     GREATEST('2026-11-01',
                              COALESCE(l.actual_move_in_date,
                                       l.start_date))))""")
    if not bad:
        return
    tmpl = int(sql("SELECT id FROM lease_terms_versions "
                   "ORDER BY id LIMIT 1"))
    snap = {"rent_amount": 50000, "common_fee_amount": 0,
            "proration_rule": "ACTUAL_DAYS_FLOOR", "payment_due_day": 1}
    for lid in bad.split(","):
        clone_row("lease_terms_versions", tmpl, {
            "contract_id": lid, "terms_version": "1",
            "effective_from": "'2026-11-01'", "effective_to": "NULL",
            "version_status": "'EFFECTIVE'",
            "source_amendment_id": "NULL",
            "supersedes_version_id": "NULL",
            "terms_snapshot":
                f"'{sql_escape(json.dumps(snap))}'"},
            f"contract_id={lid} AND terms_version=1")


def whole_month_lease(offset):
    """A lease with a single EFFECTIVE version spanning November."""
    return int(sql(f"""SELECT l.id FROM leases l
        WHERE l.status IN ('SIGNED','OCCUPIED')
          AND EXISTS (SELECT 1 FROM lease_terms_versions v
              WHERE v.contract_id=l.id AND v.version_status='EFFECTIVE'
                AND v.effective_from<='2026-11-01'
                AND (v.effective_to IS NULL OR v.effective_to>'2026-11-30'))
          AND NOT EXISTS (SELECT 1 FROM rent_charges rc
              JOIN payment_allocations pa ON pa.charge_id=rc.id
              WHERE rc.lease_id=l.id AND rc.service_month='2026-11-01')
        ORDER BY l.id LIMIT 1 OFFSET {offset}"""))


def lease_versions(lease_id):
    rows = sql(f"""SELECT id FROM lease_terms_versions
                   WHERE contract_id={lease_id}
                     AND version_status='EFFECTIVE'
                     AND effective_from<='2026-11-30'
                     AND (effective_to IS NULL OR effective_to>'2026-11-01')
                   ORDER BY effective_from, terms_version""")
    return [int(x) for x in rows.split("\n") if x.strip()]


def nth_lease(n):
    return int(sql(f"""SELECT DISTINCT c.lease_id FROM rent_charges c
                       WHERE c.management_contract_id={BASE_CONTRACT}
                       ORDER BY c.lease_id LIMIT 1 OFFSET {n}"""))


def split_lease_versions(lease_id, snap2_mutator):
    """Split the lease's covering version at 2026-11-16; mutator edits
    the second segment's snapshot dict. Returns (v1_id, v2_id)."""
    lv = sql(f"""SELECT id, terms_snapshot FROM lease_terms_versions
                 WHERE contract_id={lease_id} AND version_status='EFFECTIVE'
                   AND effective_from<='2026-11-01'
                   AND (effective_to IS NULL OR effective_to>'2026-11-01')
                 ORDER BY effective_from DESC LIMIT 1""")
    lv_id, lv_snap = lv.split("\t", 1)
    snap = json.loads(lv_snap)
    sql(f"""UPDATE lease_terms_versions SET version_status='SUPERSEDED'
            WHERE contract_id={lease_id} AND id<>{lv_id}
              AND version_status='EFFECTIVE'
              AND effective_from<='2026-11-30'
              AND (effective_to IS NULL OR effective_to>'2026-11-01')""")
    sql(f"UPDATE lease_terms_versions SET effective_to='2026-11-16' "
        f"WHERE id={lv_id}")
    snap2 = dict(snap)
    snap2_mutator(snap2)
    v2 = clone_row("lease_terms_versions", int(lv_id), {
        "terms_version": "terms_version+200",
        "effective_from": "'2026-11-16'", "effective_to": "'2026-12-01'",
        "version_status": "'EFFECTIVE'",
        "terms_snapshot": f"'{sql_escape(json.dumps(snap2))}'"},
        f"contract_id={lease_id} AND effective_from='2026-11-16'")
    sql(f"""UPDATE lease_terms_versions SET terms_snapshot=
            JSON_SET(terms_snapshot, '$.rent_amount', 100000,
                     '$.common_fee_amount', 0)
            WHERE id={lv_id}""")
    return int(lv_id), v2


def rent_total(lease_id):
    return sql(f"""SELECT COALESCE(SUM(amount),0) FROM rent_charges rc
                   JOIN charge_types t ON t.id=rc.charge_type_id
                   WHERE rc.lease_id={lease_id}
                     AND rc.service_month='2026-11-01'
                     AND rc.source_type='MONTHLY_RECURRING'
                     AND rc.status<>'CANCELLED'
                     AND t.charge_code='RENT'""")


def drop_recurring(lease_id):
    sql(f"""DELETE FROM rent_charges WHERE lease_id={lease_id}
            AND service_month='2026-11-01'
            AND source_type='MONTHLY_RECURRING'""")


ensure_terms_coverage()

# (a) per-segment amounts + provenance
lease36a = nth_lease(1)
drop_recurring(lease36a)
v1a, v2a = split_lease_versions(
    lease36a, lambda sn: sn.update({"rent_amount": 200000,
                                    "common_fee_amount": 0}))
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2026-11-01"})
check("RW5-M36a segmented generation succeeds", status == 200,
      str(body)[:200])
check("RW5-M36b rent priced per segment snapshot: "
      "100000x15/30 + 200000x15/30 = 150000",
      rent_total(lease36a) == "150000", rent_total(lease36a))
prov = sql(f"""SELECT beneficiary_snapshot FROM rent_charges rc
               JOIN charge_types t ON t.id=rc.charge_type_id
               WHERE rc.lease_id={lease36a}
                 AND rc.service_month='2026-11-01'
                 AND rc.source_type='MONTHLY_RECURRING'
                 AND rc.status<>'CANCELLED' AND t.charge_code='RENT'
               LIMIT 1""")
prov_snap = json.loads(prov)
seg_list = prov_snap.get("rent_segments") or []
check("RW5-M36c the charge saves reproducible per-segment provenance "
      "(version + monthly amount source per segment)",
      len(seg_list) == 2
      and [sg["monthly_amount"] for sg in seg_list] == [100000, 200000]
      and seg_list[0]["terms_version"] != seg_list[1]["terms_version"],
      str(seg_list)[:240])

# (b) the segment's own proration_rule, never the lease mirror's
lease36b = clone_row("leases", lease36a, {
    "lease_code": "'RW5M36B'", "application_id": "NULL",
    "start_date": "'2026-11-16'", "actual_move_in_date": "'2026-11-16'",
    "actual_move_out_date": "NULL", "status": "'OCCUPIED'"},
    "lease_code='RW5M36B'")
tmpl_version = int(sql("SELECT id FROM lease_terms_versions "
                       "ORDER BY id LIMIT 1"))
snap36b = {"rent_amount": 100000, "common_fee_amount": 0,
           "proration_rule": "FULL_MONTH", "payment_due_day": 1}
clone_row("lease_terms_versions", tmpl_version, {
    "contract_id": str(lease36b), "terms_version": "1",
    "effective_from": "'2026-11-01'", "effective_to": "NULL",
    "version_status": "'EFFECTIVE'", "source_amendment_id": "NULL",
    "supersedes_version_id": "NULL",
    "terms_snapshot": f"'{sql_escape(json.dumps(snap36b))}'"},
    f"contract_id={lease36b} AND terms_version=1")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2026-11-01"})
check("RW5-M36d generation succeeds for the mid-month move-in lease",
      status == 200, str(body)[:200])
check("RW5-M36e the segment's frozen proration_rule (FULL_MONTH) is "
      "used: full 100000 for 11-16..11-30, not the lease mirror's "
      "ACTUAL_DAYS_FLOOR proration (50000)",
      rent_total(lease36b) == "100000", rent_total(lease36b))

# (c) a segment missing its amount is a hard failure (no mirror fallback)
lease36c = whole_month_lease(5)
drop_recurring(lease36c)
v1c, v2c = split_lease_versions(
    lease36c, lambda sn: sn.pop("rent_amount", None))
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2026-11-01"})
check("RW5-M36f a segment whose snapshot lacks the amount refuses "
      "the whole generation (no lease-mirror fallback)",
      status == 422, str(status) + str(body)[:200])
check("RW5-M36g no charge was generated for the broken lease",
      rent_total(lease36c) == "0", rent_total(lease36c))
sql(f"UPDATE lease_terms_versions SET version_status='SUPERSEDED' "
    f"WHERE id={v2c}")
sql(f"UPDATE lease_terms_versions SET effective_to=NULL WHERE id={v1c}")

# (d) overlapping versions cannot double-price a day
lease36d = whole_month_lease(6)
drop_recurring(lease36d)
lv36d = lease_versions(lease36d)
snap36d = json.loads(sql(
    f"SELECT terms_snapshot FROM lease_terms_versions WHERE id={lv36d[0]}"))
v2d = clone_row("lease_terms_versions", lv36d[0], {
    "terms_version": "terms_version+300",
    "effective_from": "'2026-11-16'", "effective_to": "'2026-12-01'",
    "version_status": "'EFFECTIVE'",
    "terms_snapshot": f"'{sql_escape(json.dumps(snap36d))}'"},
    f"contract_id={lease36d} AND effective_from='2026-11-16'")
status, body = finance.call("POST", "/api/rental/charges/generate",
                            {"service_month": "2026-11-01"})
check("RW5-M36h overlapping terms versions refuse generation "
      "(a day must never be priced twice)",
      status == 422, str(status) + str(body)[:200])
check("RW5-M36i no charge was generated for the overlapping lease",
      rent_total(lease36d) == "0", rent_total(lease36d))
sql(f"UPDATE lease_terms_versions SET version_status='SUPERSEDED' "
    f"WHERE id={v2d}")

# =====================================================================
# M-11 / M-12: metering series identity and basic-fee attribution
# =====================================================================
status, plan = exec1.call("POST", f"{G103}/utility-tariff-plans", {
    "meter_type": "GAS", "charge_type_id": int(sql(
        "SELECT id FROM charge_types ORDER BY id LIMIT 1")),
    "basic_fee_amount": 2000, "unit_price": "100.0000",
    "rounding_rule": "FLOOR", "effective_from": "2026-01-01"})
assert status == 201, (status, plan)


def make_meter(code, unit_id):
    import random
    status, body = finance.call("POST", f"{G103}/utility-meters", {
        "meter_code": f"{code}-{random.randint(100, 999)}",
        "unit_id": unit_id, "meter_type": "GAS",
        "installed_from": "2026-01-01"})
    assert status == 201, (status, body)
    return body["id"]


def make_reading(meter_id, lease_id, previous, current,
                 day="2026-11-30"):
    status, body = manager.call("POST", f"{G103}/meter-readings", {
        "meter_id": meter_id, "lease_id": lease_id, "reading_date": day,
        "service_month": "2026-11-01", "previous_value": previous,
        "current_value": current})
    assert status == 201, (status, body)
    return body["id"]


def finalize_gas(unit_id):
    return finance.call("POST", f"{G103}/utility/finalize-month", {
        "unit_id": unit_id, "meter_type": "GAS",
        "service_month": "2026-11-01"})


row = sql("""SELECT l.id, l.unit_id FROM leases l
             JOIN management_contract_units cu ON cu.unit_id=l.unit_id
             WHERE l.start_date<='2026-11-01'
               AND (l.actual_move_out_date IS NULL
                    OR l.actual_move_out_date>='2026-11-30')
               AND cu.valid_from<='2026-11-30'
               AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
             LIMIT 1""")
lease_m, unit_m = [int(x) for x in row.split("\t")]
m1 = make_meter("RW5-G1", unit_m)
m2 = make_meter("RW5-G2", unit_m)
r1 = make_reading(m1, lease_m, "0", "10")
r2 = make_reading(m2, lease_m, "0", "5")
manager.call("POST", f"{G103}/meter-readings/{r1}/confirm", {})
manager.call("POST", f"{G103}/meter-readings/{r2}/confirm", {})
status, body = finalize_gas(unit_m)
check("RW5-M11a two meters, one billing unit: one charge "
      "(15x100 + basic 2000 = 3500)",
      status == 201 and len(body["charges"]) == 1
      and body["charges"][0]["amount"] == 3500, str(body)[:240])
charge_v1 = body["charges"][0]["charge_id"]
check("RW5-M11b billing_unit_key is the frozen series identity "
      "lease+meter_type+month (meter_id is NOT in it)",
      sql(f"SELECT billing_unit_key FROM meter_readings WHERE id={r1}")
      == f"{lease_m}:GAS:2026-11-01"
      and sql(f"SELECT billing_unit_key FROM meter_readings WHERE id={r2}")
      == f"{lease_m}:GAS:2026-11-01")
# revise meter 1 (usage unchanged) -> series rev (2,1); finalize again
status, rev = manager.call("POST", f"{G103}/meter-readings/{r1}/revise",
                           {"current_value": "10"})
manager.call("POST", f"{G103}/meter-readings/{rev['id']}/confirm", {})
status, body = finalize_gas(unit_m)
charge_v2 = body["charges"][0]["charge_id"]
check("RW5-M11c revising one meter replaces the series charge "
      "through the correction path (old charge CANCELLED)",
      status == 201 and charge_v2 != charge_v1
      and sql(f"SELECT status FROM rent_charges WHERE id={charge_v1}")
      == "CANCELLED", str(body)[:240])
# revise meter 2 (the revision-1 meter) -> max(revision) stays 2 while
# usage changes: the GPT counter-example to max-based identity.
status, rev = manager.call("POST", f"{G103}/meter-readings/{r2}/revise",
                           {"current_value": "7"})
manager.call("POST", f"{G103}/meter-readings/{rev['id']}/confirm", {})
status, body = finalize_gas(unit_m)
check("RW5-M11d revising the rev-1 meter (max revision unchanged at "
      "2) still reprices the series: (10+7)x100 + 2000 = 3700, old "
      "charge cancelled, exactly one live charge",
      status == 201 and body["charges"][0]["amount"] == 3700
      and sql(f"SELECT status FROM rent_charges WHERE id={charge_v2}")
      == "CANCELLED"
      and sql("SELECT COUNT(*) FROM rent_charges WHERE "
              "source_type='UTILITY_METERING' AND status<>'CANCELLED' "
              f"AND lease_id={lease_m} AND service_month='2026-11-01' "
              "AND source_reference LIKE "
              f"'UM:{lease_m}:GAS:2026-11-01:%'")
      == "1", str(body)[:300])

# M-12: basic fee lands on the month-end lease even with no readings
unit_c = int(sql("""SELECT cu.unit_id FROM management_contract_units cu
             WHERE cu.valid_from<='2026-11-30'
               AND (cu.valid_to IS NULL OR cu.valid_to>='2026-11-01')
               AND NOT EXISTS (SELECT 1 FROM leases l WHERE l.unit_id=cu.unit_id
                 AND l.start_date<='2026-11-30'
                 AND (l.actual_move_out_date IS NULL
                      OR l.actual_move_out_date>='2026-11-30'))
             LIMIT 1"""))
lease_old = clone_row("leases", lease_m, {
    "lease_code": "'RW5-OLD'", "unit_id": str(unit_c),
    "application_id": "NULL", "start_date": "'2026-11-01'",
    "actual_move_out_date": "'2026-11-15'",
    "scheduled_end_date": "'2026-11-15'", "status": "'ENDED'"},
    "lease_code='RW5-OLD'")
lease_new = clone_row("leases", lease_m, {
    "lease_code": "'RW5-NEW'", "unit_id": str(unit_c),
    "application_id": "NULL", "start_date": "'2026-11-16'",
    "actual_move_out_date": "NULL", "status": "'OCCUPIED'"},
    "lease_code='RW5-NEW'")
meter_c = make_meter("RW5-GC", unit_c)
r_old = make_reading(meter_c, lease_old, "0", "10", day="2026-11-15")
manager.call("POST", f"{G103}/meter-readings/{r_old}/confirm", {})
status, body = finalize_gas(unit_c)
by_lease = {c["lease_id"]: c for c in body.get("charges", [])}
check("RW5-M12a basic fee is attributed independently of the readings "
      "grouping: the month-end lease (no readings) gets a basic-only "
      "charge of 2000",
      status == 201 and body["basic_fee_attributed_lease_id"] == lease_new
      and by_lease.get(lease_new, {}).get("amount") == 2000
      and by_lease.get(lease_new, {}).get("basic_fee") == 2000,
      str(body)[:300])
check("RW5-M12b the reading lease is charged usage only (10x100, "
      "basic 0) -- the fee is charged exactly once per metering unit",
      by_lease.get(lease_old, {}).get("amount") == 1000
      and by_lease.get(lease_old, {}).get("basic_fee") == 0,
      str(body)[:300])

# =====================================================================
# M-28 / M-29: annual two-axis attribution + PDF reports
# =====================================================================
c28, stl28, _ = build_finalized_settlement(
    "RW5R1", 100000, month="2026-12-01", pay_date="2027/04/16",
    account_id=account_id, profile_id=profile_id)
ob28 = obligation_of(stl28)
payable28 = int(sql(f"SELECT payable_amount FROM owner_settlements "
                    f"WHERE id={stl28}"))
status, batch = finance.call("POST", f"{G103}/remittance-batches/draft", {
    "fund_account_id": account_id, "transfer_date": "2027-01-10",
    "obligation_ids": [ob28["id"]]})
batch28 = batch["id"]
attempt28 = batch["lines"][0]["id"]
exec1.call("POST", f"{G103}/remittance-batches/{batch28}/approve", {})
finance.call("POST", f"{G103}/remittance-batches/{batch28}/generate-file",
             {})
finance.call("POST", f"{G103}/remittance-batches/{batch28}/submit", {})
import_result([{"attempt_id": attempt28, "result": "SUCCEEDED",
                "actual_amount": payable28, "debit_confirmed": True,
                "bank_value_date": "2027-01-15"}])
status, annual26 = finance.call(
    "GET", f"{G103}/reports/annual-summary?"
    f"management_contract_id={c28}&year=2026")
dec = [m for m in annual26["months"] if m["period_month"] == "2026-12-01"]
check("RW5-M28a settlement amounts sit in the settlement year "
      "(Dec 2026 payable), with NO cash mixed in (value date is 2027)",
      len(dec) == 1 and dec[0]["payable_amount"] == payable28
      and dec[0]["bank_debit_amount"] == 0
      and annual26["cash_year"]["bank_debit_amount"] == 0
      and annual26["totals"]["payable_amount"] == payable28,
      str(annual26)[:300])
status, annual27 = finance.call(
    "GET", f"{G103}/reports/annual-summary?"
    f"management_contract_id={c28}&year=2027")
jan = [m for m in annual27["months"] if m["period_month"] == "2027-01-01"]
check("RW5-M28b cash is counted in the bank_value_date year (2027): "
      "debit + confirmed there, payable stays 0",
      annual27["cash_year"]["bank_debit_amount"] == payable28
      and annual27["cash_year"]["confirmed_amount"] == payable28
      and annual27["totals"]["payable_amount"] == 0
      and len(jan) == 1 and jan[0]["bank_debit_amount"] == payable28,
      str(annual27)[:300])
status, body = opening_import({
    "batch_code": "RW5-OPEN-28",
    "items": [{"source_identity_key": "rw5:OPENING_OBLIGATION:R1",
               "object_category": "OPENING_OBLIGATION", "amount": 7777,
               "management_contract_id": c28,
               "settlement_month": "2026-10-01",
               "payee_destination_id": dest_id,
               "fund_account_id": account_id}]})
opening_stl = int(body["posted"][0]["target"].split(":")[1])
status, annual26b = finance.call(
    "GET", f"{G103}/reports/annual-summary?"
    f"management_contract_id={c28}&year=2026")
check("RW5-M28c OPENING settlements are excluded from annual "
      "income/expense (payable total unchanged) and listed as excluded",
      annual26b["totals"]["payable_amount"] == payable28
      and opening_stl in annual26b["opening_excluded_settlement_ids"],
      str(annual26b["totals"])[:200])

# SUPPLEMENTARY counted exactly once, in its settlement year
c28s = clone_contract("RW5S1", {"end_date": "'2026-11-30'"})
plan_s = make_plan("RW5S1P", 1, "0.050000")
set_terms(c28s, plan_s, plan_snapshot(plan_s, "RW5S1P"))
charge_s = clone_charge(c28s, 50000, "2026-11-01", "RW5S1")
pay_s, _ = make_payment(account_id, profile_id, "TXN-RW5-S1",
                        "2027/04/07", 50000, TENANT_NAME)
attribute(pay_s, c28s)
allocate(pay_s, charge_s, 50000)
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": c28s,
                             "period_month": "2026-11-01"})
stl_s = body["id"]
finance.call("POST", f"{G103}/settlements/{stl_s}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl_s}/approve", {})
finance.call("POST", f"{G103}/settlements/{stl_s}/finalize", {})
status, body = finance.call("POST", f"{G103}/settlements/supplementary", {
    "original_settlement_id": stl_s, "accounting_month": "2026-12-01"})
supp_s = body["id"]
finance.call("POST", f"{G103}/settlements/{supp_s}/submit", {})
exec1.call("POST", f"{G103}/settlements/{supp_s}/approve", {})
finance.call("POST", f"{G103}/settlements/{supp_s}/finalize", {})
supp_payable = int(sql(f"SELECT payable_amount FROM owner_settlements "
                       f"WHERE id={supp_s}"))
final_payable = int(sql(f"SELECT payable_amount FROM owner_settlements "
                        f"WHERE id={stl_s}"))
status, annual_s = finance.call(
    "GET", f"{G103}/reports/annual-summary?"
    f"management_contract_id={c28s}&year=2026")
check("RW5-M28d SUPPLEMENTARY is counted exactly once in its "
      "settlement year (FINAL + SUPPLEMENTARY payables, no double)",
      annual_s["totals"]["payable_amount"] == final_payable + supp_payable
      and len([m for m in annual_s["months"]
               if m["period_month"] == "2026-11-01"]) == 1,
      str(annual_s["totals"])[:200] + f" final={final_payable} "
      f"supp={supp_payable}")

# --- M-29: PDF generation, stored_files + REPORT link + history ------
status, rep1 = finance.call(
    "POST", f"{G103}/reports/remittance-statement/generate",
    {"settlement_id": stl28})
check("RW5-M29a remittance statement generates a real PDF stored in "
      "stored_files",
      status == 201 and rep1["size_bytes"] > 0
      and len(rep1["sha256"]) == 64
      and sql(f"SELECT mime_type FROM stored_files WHERE id={rep1['file_id']}")
      == "application/pdf", str(rep1)[:240])
head = subprocess.run(
    ["docker", "exec", "g103test-app", "head", "-c", "4",
     f"/app/attachments/{rep1['storage_key']}"],
    capture_output=True, text=True).stdout
check("RW5-M29b the stored file's bytes are a PDF (%PDF header)",
      head == "%PDF", head)
check("RW5-M29c the file is linked to the settlement with link_role "
      "REPORT and carries source metadata",
      sql("SELECT COUNT(*) FROM file_links WHERE entity_type='SETTLEMENT' "
          f"AND entity_id={stl28} AND link_role='REPORT' "
          f"AND file_id={rep1['file_id']}") == "1"
      and rep1["metadata"]["source_settlement_ids"] == [stl28])
status, rep2 = finance.call(
    "POST", f"{G103}/reports/remittance-statement/generate",
    {"settlement_id": stl28})
status, files = finance.call(
    "GET", f"{G103}/reports/files?entity_type=SETTLEMENT"
    f"&entity_id={stl28}")
check("RW5-M29d regeneration creates a NEW version; history keeps "
      "both files (no silent replacement)",
      status == 200 and len(files["items"]) == 2
      and rep2["file_id"] != rep1["file_id"]
      and {i["file_id"] for i in files["items"]}
      == {rep1["file_id"], rep2["file_id"]}, str(files)[:240])
status, rep3 = finance.call(
    "POST", f"{G103}/reports/annual-summary/generate",
    {"management_contract_id": c28, "year": 2026})
status, files = finance.call(
    "GET", f"{G103}/reports/files?entity_type=MANAGEMENT_CONTRACT"
    f"&entity_id={c28}")
check("RW5-M29e annual summary PDF generates and is listed in the "
      "contract's report history",
      status == 200 and len(files["items"]) == 1
      and rep3["metadata"]["statistics_as_of"], str(rep3)[:200])

# =====================================================================
# M-30: month-close state machine, snapshot, close blockers
# =====================================================================
status, body = finance.call("POST", f"{G103}/month-closes/2027-05/prepare",
                            {})
check("RW5-M30a prepare from OPEN succeeds", status == 201,
      str(body)[:160])
snap = sql("SELECT snapshot_json FROM month_closes "
           "WHERE period='2027-05'")
check("RW5-M30b the prepare snapshot is a COMPLETE financial fact "
      "snapshot (settlements, ledger balances, open credits, "
      "reconciliations -- not just scope/period/origin)",
      '"settlements"' in snap and '"ledger_balances"' in snap
      and '"fee_credits_open"' in snap and '"reconciliations"' in snap,
      snap[:200])
status, body = finance.call(
    "POST", f"{G103}/month-closes/2027-05/cancel-prepare",
    {"reason": "RW5 取消テスト"})
check("RW5-M30c cancel restores OPEN and KEEPS the record (no DELETE) "
      "with the snapshot marked invalidated",
      status == 200 and body["status"] == "OPEN"
      and sql("SELECT COUNT(*) FROM month_closes WHERE period='2027-05'")
      == "1"
      and '"snapshot_invalidated": true' in sql(
          "SELECT snapshot_json FROM month_closes "
          "WHERE period='2027-05'"), str(body)[:200])
status, body = finance.call("POST", f"{G103}/month-closes/2027-05/prepare",
                            {})
check("RW5-M30d re-prepare after cancel works (version increments)",
      status == 201 and body["snapshot_version"] == 2, str(body)[:160])
finance.call("POST", f"{G103}/month-closes/2027-05/cancel-prepare",
             {"reason": "RW5 後片付け"})

# close blockers: open fee credit + UNVERIFIABLE obligation
c30 = clone_contract("RW5C1")
plan30 = make_plan("RW5C1P", 1, "0.050000")
set_terms(c30, plan30, plan_snapshot(plan30, "RW5C1P"),
          effective_from="2027-06-01")
charge30 = clone_charge(c30, 85000, "2027-06-01", "RW5C1")
pay30, _ = make_payment(account_id, profile_id, "TXN-RW5-C1",
                        "2027/06/15", 85000, TENANT_NAME)
attribute(pay30, c30)
allocate(pay30, charge30, 85000)
status, body = generate_fee(c30, "2027-06-01")
root30 = body["results"][0]["accrual_id"]
status, body = finance.call("POST", f"{G103}/settlements/generate",
                            {"management_contract_id": c30,
                             "period_month": "2027-06-01"})
stl30 = body["id"]
finance.call("POST", f"{G103}/settlements/{stl30}/submit", {})
exec1.call("POST", f"{G103}/settlements/{stl30}/approve", {})
finance.call("POST", f"{G103}/settlements/{stl30}/finalize", {})
status, body = finance.call("POST", f"{G103}/management-fee-corrections", {
    "root_accrual_id": root30, "accrual_kind": "DIFFERENCE",
    "amount": -5000, "tax_amount": 0, "reason": "RW5 超收発生",
    "idempotency_key": "rw5-c30-corr"})
corr30 = body["id"]
exec1.call("POST", f"{G103}/management-fee-corrections/{corr30}/approve",
           {})
check("RW5-M30e fixture: an open management-fee credit of 5000 exists",
      sql("SELECT COUNT(*) FROM management_fee_credits c JOIN "
          "management_fee_accruals a ON a.id=c.root_accrual_id "
          f"WHERE a.management_contract_id={c30} AND c.amount=5000") == "1")
status, body = opening_import({
    "batch_code": "RW5-OPEN-30",
    "items": [{"source_identity_key": "rw5:OPENING_UNKNOWN:C1",
               "object_category": "OPENING_REMITTANCE_UNKNOWN",
               "amount": 10000, "management_contract_id": c30,
               "settlement_month": "2027-06-01",
               "payee_destination_id": dest_id,
               "debit_evidence_status": "UNVERIFIABLE",
               "fund_account_id": account_id}]})
finance.call("POST", f"{G103}/month-closes/2027-06/prepare", {})
status, body = exec1.call("POST", f"{G103}/month-closes/2027-06/close", {})
bl = blockers_of(body)
check("RW5-M30f close is blocked by the unredeemed management-fee "
      "credit (recomputed L > 0)",
      status == 422 and any("管理費超收義務" in b for b in bl),
      str(bl)[:300])
check("RW5-M30g close is blocked by the undecided UNVERIFIABLE "
      "obligation",
      any("UNVERIFIABLE" in b for b in bl), str(bl)[:300])
finance.call("POST", f"{G103}/month-closes/2027-06/cancel-prepare",
             {"reason": "RW5 後片付け"})

# =====================================================================
# M-32: opening import lifecycle
# =====================================================================
acct32 = make_account("RW5-OPEN")
status, body = finance.call("POST", f"{G103}/opening-imports", {
    "batch_code": "RW5-NOCT",
    "items": [{"source_identity_key": "rw5:OPENING_BALANCE:NOCT",
               "object_category": "OPENING_BALANCE", "amount": 1000,
               "fund_account_id": acct32}]})
check("RW5-M32a registration without control totals is refused "
      "(empty control totals are banned)",
      status == 422, str(status) + str(body)[:160])

item32 = {"source_identity_key": "rw5:OPENING_BALANCE:B1",
          "object_category": "OPENING_BALANCE", "amount": 500000,
          "fund_account_id": acct32}
status, body = finance.call("POST", f"{G103}/opening-imports", {
    "batch_code": "RW5-OB1", "control_totals": {"count": 1,
                                                "amount": 500000},
    "items": [item32]})
batch32 = body["batch_id"]
check("RW5-M32b registration creates a DRAFT batch and books NOTHING",
      status == 201 and body["status"] == "DRAFT"
      and sql("SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
              "WHERE source_type='OPENING_BALANCE' "
              f"AND fund_account_id={acct32}") == "0", str(body)[:240])
status, body = exec1.call(
    "POST", f"{G103}/opening-imports/{batch32}/confirm", {})
check("RW5-M32c confirm before validation is refused",
      status == 409, str(status))
status, body = finance.call(
    "POST", f"{G103}/opening-imports/{batch32}/validate", {})
check("RW5-M32d validation passes and marks the batch VALIDATED",
      status == 200 and body["status"] == "VALIDATED", str(body)[:160])
status, body = exec1.call(
    "POST", f"{G103}/opening-imports/{batch32}/confirm", {})
check("RW5-M32e the second person's confirm posts atomically "
      "(cash lands exactly once)",
      status == 201 and body["totals"]["posted_count"] == 1
      and sql("SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
              "WHERE source_type='OPENING_BALANCE' "
              f"AND fund_account_id={acct32}") == "500000",
      str(body)[:240])
check("RW5-M32f batch is POSTED by the confirmer (a real second "
      "person, not a registrant-filled field)",
      sql(f"SELECT CONCAT(status,':',created_by,':',posted_by) FROM "
          f"migration_batches WHERE id={batch32}") == "POSTED:3:4")
status, body = finance.call("POST", f"{G103}/opening-imports", {
    "batch_code": "RW5-OB1", "control_totals": {"count": 1,
                                                "amount": 500000},
    "items": [item32]})
check("RW5-M32g a POSTED batch refuses appends/rewrites",
      status == 409, str(status))
status, body = finance.call(
    "POST", f"{G103}/opening-imports/{batch32}/corrections",
    {"source_identity_key": "rw5:OPENING_BALANCE:B1",
     "reason": "RW5 更正登記"})
check("RW5-M32h corrections exist only as CORRECTION rows; the POSTED "
      "root stays untouched",
      status == 201 and body["correction_seq"] == 1
      and sql("SELECT CONCAT(result,':',posted_amount) FROM "
              "migration_batch_items WHERE root_identity_key="
              "'rw5:OPENING_BALANCE:B1'") == "POSTED:500000",
      str(body)[:200])

status, body = finance.call("POST", f"{G103}/opening-imports", {
    "batch_code": "RW5-OB2", "control_totals": {"count": 1,
                                                "amount": 999},
    "items": [{"source_identity_key": "rw5:OPENING_BALANCE:B2",
               "object_category": "OPENING_BALANCE", "amount": 1000,
               "fund_account_id": acct32}]})
batch32b = body["batch_id"]
status, body = finance.call(
    "POST", f"{G103}/opening-imports/{batch32b}/validate", {})
check("RW5-M32i control-total mismatch blocks validation; the batch "
      "stays DRAFT and nothing is booked",
      status == 422
      and sql(f"SELECT status FROM migration_batches WHERE id={batch32b}")
      == "DRAFT"
      and sql("SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
              "WHERE source_type='OPENING_BALANCE' "
              f"AND fund_account_id={acct32}") == "500000",
      str(body)[:200])

c32x = clone_contract("RW5AT")  # no terms versions -> no fee plan
status, body = finance.call("POST", f"{G103}/opening-imports", {
    "batch_code": "RW5-OB3",
    "control_totals": {"count": 2, "amount": 5250},
    "items": [
        {"source_identity_key": "rw5:OPENING_BALANCE:B3",
         "object_category": "OPENING_BALANCE", "amount": 1000,
         "fund_account_id": acct32},
        {"source_identity_key": "rw5:OPENING_FEE_ACCRUAL:F3",
         "object_category": "OPENING_FEE_ACCRUAL", "amount": 4250,
         "management_contract_id": c32x, "period_month": "2026-10-01"}]})
batch32c = body["batch_id"]
finance.call("POST", f"{G103}/opening-imports/{batch32c}/validate", {})
status, body = exec1.call(
    "POST", f"{G103}/opening-imports/{batch32c}/confirm", {})
check("RW5-M32j a posting-time blocker aborts the WHOLE posting "
      "(no per-row capture-and-continue): the valid first item is "
      "rolled back too",
      status == 422
      and sql("SELECT COALESCE(SUM(amount),0) FROM fund_ledger_entries "
              "WHERE source_type='OPENING_BALANCE' "
              f"AND fund_account_id={acct32}") == "500000"
      and sql(f"SELECT status FROM migration_batches WHERE id={batch32c}")
      == "VALIDATED"
      and sql("SELECT COUNT(*) FROM migration_batch_items "
              f"WHERE batch_id={batch32c} AND result='POSTED'") == "0",
      str(status) + str(body)[:240])

sql("""INSERT INTO migration_batches (tenant_id, batch_code,
       migration_kind, source_description, cutoff_date, first_open_month,
       status, control_totals, created_actor_type, created_by, updated_by)
       VALUES (1, 'RW5-SELF', 'INITIAL_ONBOARDING', 'RW5 self-confirm',
               '2026-12-01', '2026-12-01', 'VALIDATED',
               '{"count": 0, "amount": 0}', 'USER', 4, 4)""")
self_batch = int(sql("SELECT id FROM migration_batches "
                     "WHERE batch_code='RW5-SELF'"))
status, body = exec1.call(
    "POST", f"{G103}/opening-imports/{self_batch}/confirm", {})
check("RW5-M32k the registrant cannot confirm their own batch "
      "(dual control is a real second person's act)",
      status == 422, str(status) + str(body)[:160])

finish()
