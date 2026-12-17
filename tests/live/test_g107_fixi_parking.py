"""G1-07 FIX-I WS2 live suite: parking dimension of rent_charges (F-R5-02).

Contract: sumaiboard-g107-fixi-contract-20261217.md section 2 / 3.2.
Red form (baseline ed40708): rent_charges has no parking_contract_id
column and generate creates zero parking charges.

Dataset (small; the contract's illustrative set plus the one extra
building that check 4 -- a parking contract on a building with NO
management contract -- structurally requires):
- buildings B1/B2/B3; management contracts MC1 (covers BOTH units of
  B1) and MC2 (covers B2's unit); B3 has no management contract;
- parking lots L1/L2 on B1, L3 on B2, L4 on B3;
- parking contracts PK1 (L1, JPY 8,000, start day 15), PK2 (L2,
  JPY 12,000, start day 31 -> due date clamps to month end), PK3 (L3,
  JPY 9,000, MC2), PK4 (L4, no management contract -> not generated,
  counted as NO_MANAGEMENT_CONTRACT);
- one ordinary lease on a B1 unit as the lease-side control case.
"""
import json
import subprocess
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


class _B(dict):
    def __missing__(self, key):
        return None


_orig_client_call = h.Client.call


def _wrapped_call(self, method, path, payload=None):
    status, body = _orig_client_call(self, method, path, payload)
    if isinstance(body, dict) and not isinstance(body, _B):
        body = _B(body)
    return status, body


h.Client.call = _wrapped_call

h.guard_environment()
manager = h.demo(2)          # user 2, manager
finance = h.demo(3)          # user 3, finance
exec_c = h.guest()           # user 4, executive

TAG = uuid.uuid4().hex[:8]
MONTH = "2026-11"


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience
        return ""


def sql_try(statement):
    out = subprocess.run(
        ["docker", "exec", h.MYSQL_CONTAINER, "mysql",
         "--default-character-set=utf8mb4", f"-u{h.DB_USER}",
         f"-p{h.DB_PASS}", h.DB_NAME, "-N", "-e", statement],
        capture_output=True, text=True, timeout=60)
    return out.returncode


def esc(text):
    return h.sql_escape(str(text))


def ins(statement):
    return h.sql(statement)


def mk_party(code, name):
    ins(f"""INSERT INTO parties (tenant_id, party_code, party_type,
            display_name, status, created_by, updated_by)
            VALUES (1, '{esc(code)}', 'individual', '{esc(name)}',
                    'ACTIVE', 4, 4)""")
    return int(sql1(f"SELECT id FROM parties WHERE party_code='{esc(code)}'"))


def mk_building(code):
    ins(f"""INSERT INTO buildings (tenant_id, building_code, building_name,
            address, building_type, status, created_by, updated_by)
            VALUES (1, '{esc(code)}', 'FIXIP Building {esc(code)}',
                    'Nagoya', 'APARTMENT', 'ACTIVE', 4, 4)""")
    return int(sql1(f"SELECT id FROM buildings WHERE building_code='{esc(code)}'"))


def mk_unit(building, number, owner):
    ins(f"""INSERT INTO units (tenant_id, building_id, unit_number,
            owner_party_id, advertised_rent, advertised_common_fee,
            management_status, occupancy_status, created_by, updated_by)
            VALUES (1, {building}, '{number}', {owner}, 50000, 5000,
                    'MANAGED', 'VACANT', 4, 4)""")
    return int(sql1(f"""SELECT id FROM units WHERE building_id={building}
                        AND unit_number='{number}' ORDER BY id DESC LIMIT 1"""))


def assign(mc, unit):
    ins(f"""INSERT INTO management_contract_units
            (tenant_id, management_contract_id, unit_id, valid_from,
             valid_to, created_by, updated_by)
            VALUES (1, {mc}, {unit}, '2025-01-01', NULL, 4, 4)""")


CONTRACT_SNAP = """JSON_OBJECT('contract_code', contract_code,
    'owner_party_id', owner_party_id, 'principal_party_id', principal_party_id,
    'payee_party_id', payee_party_id,
    'start_date', DATE_FORMAT(start_date, '%Y-%m-%d'),
    'end_date', DATE_FORMAT(end_date, '%Y-%m-%d'),
    'fee_plan_id', fee_plan_id, 'fee_plan_version', fee_plan_version,
    'fee_plan_snapshot', fee_plan_snapshot,
    'charge_rule_snapshot', charge_rule_snapshot,
    'settlement_cutoff_day', settlement_cutoff_day,
    'remittance_day', remittance_day, 'deposit_custodian', deposit_custodian,
    'branch_id', branch_id)"""


def mk_contract_terms(mc):
    ins(f"""INSERT INTO contract_terms_versions (tenant_id, contract_id,
            terms_version, terms_snapshot, effective_from, source,
            created_by, updated_by, created_actor_type)
            SELECT 1, id, 1, {CONTRACT_SNAP}, start_date, 'MIGRATION',
                   4, 4, 'MIGRATION' FROM management_contracts
            WHERE id={mc}""")


LEASE_SNAP = """JSON_OBJECT('lease_code', lease_code, 'unit_id', unit_id,
    'tenant_party_id', tenant_party_id, 'guarantor_party_id', guarantor_party_id,
    'contract_type', contract_type,
    'start_date', DATE_FORMAT(start_date, '%Y-%m-%d'),
    'scheduled_end_date', DATE_FORMAT(scheduled_end_date, '%Y-%m-%d'),
    'rent_amount', rent_amount, 'common_fee_amount', common_fee_amount,
    'deposit_amount', deposit_amount, 'key_money_amount', key_money_amount,
    'payment_due_day', payment_due_day, 'proration_rule', proration_rule)"""


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------
owner = mk_party(f"FXIP-OWN-{TAG}", "FIXIP Owner")
B1, B2, B3 = mk_building(f"FXIP-B1-{TAG}"), mk_building(f"FXIP-B2-{TAG}"), \
    mk_building(f"FXIP-B3-{TAG}")
U1, U2 = mk_unit(B1, "101", owner), mk_unit(B1, "102", owner)
U3 = mk_unit(B2, "101", owner)
U4 = mk_unit(B3, "101", owner)
MC1 = h.clone_contract(f"FXIP1-{TAG}", owner_party_id=owner,
                       extra_overrides={"start_date": "'2025-01-01'",
                                        "end_date": "NULL"})
MC2 = h.clone_contract(f"FXIP2-{TAG}", owner_party_id=owner,
                       extra_overrides={"start_date": "'2025-01-01'",
                                        "end_date": "NULL"})
assign(MC1, U1)
assign(MC1, U2)
assign(MC2, U3)
mk_contract_terms(MC1)
mk_contract_terms(MC2)

lease_tenant = mk_party(f"FXIP-LT-{TAG}", "FIXIP Lease Tenant")
ins(f"""INSERT INTO leases (tenant_id, lease_code, unit_id,
        tenant_party_id, guarantor_party_id, contract_type, signed_date,
        start_date, scheduled_end_date, actual_move_in_date,
        rent_amount, common_fee_amount, deposit_amount, key_money_amount,
        payment_due_day, proration_rule, external_signature_status,
        status, created_by, updated_by)
        VALUES (1, 'FXIP-L-{TAG}', {U1}, {lease_tenant}, NULL, 'STANDARD',
                '2026-01-01', '2026-01-01', '2027-12-31', '2026-01-05',
                50000, 5000, 100000, 50000, 27, 'ACTUAL_DAYS_FLOOR',
                'NOT_STARTED_SAMPLE', 'OCCUPIED', 4, 4)""")
LEASE = int(sql1(f"SELECT id FROM leases WHERE lease_code='FXIP-L-{TAG}'"))
ins(f"""INSERT INTO lease_terms_versions (tenant_id, contract_id,
        terms_version, terms_snapshot, effective_from, source,
        created_by, updated_by, created_actor_type)
        SELECT 1, id, 1, {LEASE_SNAP}, start_date, 'MIGRATION', 4, 4,
               'MIGRATION' FROM leases WHERE id={LEASE}""")
ins(f"""INSERT INTO lease_parties (tenant_id, lease_id, party_id,
        party_role, is_primary, valid_from, valid_to, created_actor_type)
        VALUES (1, {LEASE}, {lease_tenant}, 'LESSEE', 1, '2026-01-01',
                NULL, 'MIGRATION')""")


def mk_lot(code, building, rent):
    ins(f"""INSERT INTO parking_lots (tenant_id, lot_code, building_id,
            monthly_rent, status, created_by, updated_by)
            VALUES (1, '{esc(code)}', {building}, {rent}, 'ACTIVE', 4, 4)""")
    return int(sql1(f"SELECT id FROM parking_lots WHERE lot_code='{esc(code)}'"))


def mk_pcontract(code, lot, tenant, start, rent):
    ins(f"""INSERT INTO parking_contracts (tenant_id, contract_code,
            parking_lot_id, tenant_party_id, start_date, end_date,
            monthly_rent, status, created_by, updated_by)
            VALUES (1, '{esc(code)}', {lot}, {tenant}, '{start}', NULL,
                    {rent}, 'ACTIVE', 4, 4)""")
    return int(sql1(
        f"SELECT id FROM parking_contracts WHERE contract_code='{esc(code)}'"))


L1 = mk_lot(f"FXIP-P1-{TAG}", B1, 8000)
L2 = mk_lot(f"FXIP-P2-{TAG}", B1, 12000)
L3 = mk_lot(f"FXIP-P3-{TAG}", B2, 9000)
L4 = mk_lot(f"FXIP-P4-{TAG}", B3, 7000)
TP1 = mk_party(f"FXIP-T1-{TAG}", "FIXIP Parking Tenant 1")
TP2 = mk_party(f"FXIP-T2-{TAG}", "FIXIP Parking Tenant 2")
TP3 = mk_party(f"FXIP-T3-{TAG}", "FIXIP Parking Tenant 3")
TP4 = mk_party(f"FXIP-T4-{TAG}", "FIXIP Parking Tenant 4")
PK1 = mk_pcontract(f"FXIP-PK1-{TAG}", L1, TP1, "2026-01-15", 8000)
PK2 = mk_pcontract(f"FXIP-PK2-{TAG}", L2, TP2, "2026-01-31", 12000)
PK3 = mk_pcontract(f"FXIP-PK3-{TAG}", L3, TP3, "2026-01-10", 9000)
PK4 = mk_pcontract(f"FXIP-PK4-{TAG}", L4, TP4, "2026-01-10", 7000)

RENT_ID = sql1("SELECT id FROM charge_types WHERE charge_code='RENT'")
RENT_TAX = sql1("SELECT tax_category FROM charge_types WHERE charge_code='RENT'")

# ---------------------------------------------------------------------------
# 1. Migration 37 schema shape + CHECK enforcement
# ---------------------------------------------------------------------------
check("FIXIP-01 migration 37 shape: rent_charges.parking_contract_id is "
      "BIGINT NULL and lease_id is nullable",
      sql1("""SELECT CONCAT(COLUMN_TYPE, '/', IS_NULLABLE)
              FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
              AND TABLE_NAME='rent_charges'
              AND COLUMN_NAME='parking_contract_id'""") == "bigint/YES"
      and sql1("""SELECT IS_NULLABLE FROM information_schema.COLUMNS
                  WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rent_charges'
                  AND COLUMN_NAME='lease_id'""") == "YES",
      "column shape mismatch")
check("FIXIP-02 parking-side UNIQUE (tenant_id, parking_contract_id, "
      "charge_type_id, recurring_month) is in place",
      sql1("""SELECT COUNT(*) FROM (SELECT INDEX_NAME
              FROM information_schema.STATISTICS
              WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rent_charges'
                AND NON_UNIQUE=0 GROUP BY INDEX_NAME
              HAVING GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)=
                'tenant_id,parking_contract_id,charge_type_id,recurring_month'
              ) x""") != "0",
      "unique missing")
check("FIXIP-03 CHECK ck_g107_fixi_charge_subject exists and is ENFORCED",
      "ENFORCED=YES" in (sql1("""SELECT CONCAT('ENFORCED=', tc.ENFORCED)
              FROM information_schema.CHECK_CONSTRAINTS cc
              JOIN information_schema.TABLE_CONSTRAINTS tc
                ON tc.CONSTRAINT_SCHEMA=cc.CONSTRAINT_SCHEMA
               AND tc.CONSTRAINT_NAME=cc.CONSTRAINT_NAME
              WHERE cc.CONSTRAINT_SCHEMA=DATABASE()
                AND cc.CONSTRAINT_NAME='ck_g107_fixi_charge_subject'""")
                          or ""),
      "check missing or not enforced")
check("FIXIP-04 migration version 37 is recorded as applied",
      sql1("SELECT COUNT(*) FROM rental_schema_migrations WHERE version=37")
      == "1", "version 37 missing")

BASE_INS = """INSERT INTO rent_charges (tenant_id, charge_code, lease_id,
    parking_contract_id, management_contract_id, charge_type_id,
    service_month, due_date, amount, tax_category, tax_amount,
    beneficiary_snapshot, source_type, source_reference, status)
    VALUES (1, '{code}', {lease}, {park}, {mc}, {rt}, '{month}-01',
            '{month}-27', 1000, '{tax}', 0, '{{}}', 'MANUAL',
            '{ref}', 'UNPAID')"""
check("FIXIP-05 CHECK rejects a charge with BOTH subjects NULL",
      sql_try(BASE_INS.format(code=f"FXIP-X1-{TAG}", lease="NULL",
                              park="NULL", mc=MC1, rt=RENT_ID,
                              month=MONTH, tax=RENT_TAX,
                              ref=f"fxip-x1-{TAG}")) != 0,
      "both-NULL insert was accepted")
check("FIXIP-06 CHECK rejects a charge with BOTH subjects set",
      sql_try(BASE_INS.format(code=f"FXIP-X2-{TAG}", lease=LEASE,
                              park=PK1, mc=MC1, rt=RENT_ID,
                              month=MONTH, tax=RENT_TAX,
                              ref=f"fxip-x2-{TAG}")) != 0,
      "both-set insert was accepted")

# ---------------------------------------------------------------------------
# 2. Generation
# ---------------------------------------------------------------------------
status, body = manager.call("POST", "/api/rental/charges/generate",
                            {"service_month": MONTH})
pgen = body.get("parking_generated_count")
preasons = body.get("parking_skip_reasons") or {}
check("FIXIP-07 generate succeeds and creates exactly the 3 attributable "
      "parking charges; the no-contract one is counted, not dropped",
      status == 200 and pgen == 3
      and preasons.get("NO_MANAGEMENT_CONTRACT") == 1,
      f"{status} parking_generated={pgen} reasons={preasons}")


def prow(pk):
    return sql1(f"""SELECT CONCAT(amount, '|', management_contract_id, '|',
                   COALESCE(debtor_party_id, -1), '|', due_date, '|',
                   COALESCE(lease_id, -1), '|', service_from, '|',
                   service_to, '|', status, '|',
                   (SELECT charge_code FROM charge_types
                    WHERE id=rent_charges.charge_type_id))
                   FROM rent_charges WHERE parking_contract_id={pk}
                     AND service_month='{MONTH}-01'
                     AND source_type='MONTHLY_RECURRING'""")


check("FIXIP-08 PK1 charge: amount=monthly_rent 8000, attributed to MC1, "
      "debtor is the parking contract's tenant_party_id, due_date is the "
      "contract start day (15th), lease_id NULL, full-month service period",
      prow(PK1) == f"8000|{MC1}|{TP1}|{MONTH}-15|-1|{MONTH}-01|{MONTH}-30"
                   f"|UNPAID|RENT",
      prow(PK1))
check("FIXIP-09 PK2 due_date clamps the 31st to month end (30th) under "
      "MC1; PK3 is attributed to MC2 with amount 9000 due on the 10th",
      prow(PK2) == f"12000|{MC1}|{TP2}|{MONTH}-30|-1|{MONTH}-01|{MONTH}-30"
                   f"|UNPAID|RENT"
      and prow(PK3) == f"9000|{MC2}|{TP3}|{MONTH}-10|-1|{MONTH}-01"
                       f"|{MONTH}-30|UNPAID|RENT",
      f"PK2={prow(PK2)} PK3={prow(PK3)}")
snap_raw = sql1(f"""SELECT beneficiary_snapshot FROM rent_charges
                    WHERE parking_contract_id={PK1}
                      AND service_month='{MONTH}-01'""")
try:
    snap = json.loads(snap_raw) if snap_raw else {}
except Exception:  # noqa: BLE001
    snap = {}
check("FIXIP-10 the parking charge beneficiary_snapshot identifies the "
      "subject (parking_contract_id + contract_code)",
      snap.get("parking_contract_id") == PK1
      and snap.get("contract_code") == f"FXIP-PK1-{TAG}",
      f"snapshot={snap_raw[:200]}")
check("FIXIP-11 the no-management-contract parking contract (PK4) "
      "produces no charge row",
      sql1(f"""SELECT COUNT(*) FROM rent_charges
               WHERE parking_contract_id={PK4}""") == "0",
      "PK4 charge exists")
check("FIXIP-12 lease-side control: the ordinary lease still generates "
      "RENT 50000 and COMMON_FEE 5000 for the month",
      sql1(f"""SELECT COUNT(*) FROM rent_charges c
               JOIN charge_types t ON t.id=c.charge_type_id
               WHERE c.lease_id={LEASE} AND c.service_month='{MONTH}-01'
                 AND ((t.charge_code='RENT' AND c.amount=50000)
                   OR (t.charge_code='COMMON_FEE' AND c.amount=5000))""")
      == "2",
      "lease control charges missing")

# ---------------------------------------------------------------------------
# 3. Idempotent regeneration
# ---------------------------------------------------------------------------
status, body = manager.call("POST", "/api/rental/charges/generate",
                            {"service_month": MONTH})
check("FIXIP-13 regeneration creates no duplicates: parking_generated=0, "
      "ALREADY_EXISTS=3 and the parking row count stays 3",
      status == 200 and body.get("parking_generated_count") == 0
      and (body.get("parking_skip_reasons") or {}).get("ALREADY_EXISTS") == 3
      and sql1(f"""SELECT COUNT(*) FROM rent_charges
                   WHERE parking_contract_id IN ({PK1},{PK2},{PK3},{PK4})
                     AND service_month='{MONTH}-01'""") == "3",
      f"{status} {body.get('parking_generated_count')} "
      f"{body.get('parking_skip_reasons')}")

# ---------------------------------------------------------------------------
# 4. Read paths
# ---------------------------------------------------------------------------
PK1_CHARGE = sql1(f"""SELECT id FROM rent_charges
                      WHERE parking_contract_id={PK1}
                        AND service_month='{MONTH}-01'""")
found = []
status = 0
for _off in range(0, 2000, 100):
    status, rows = manager.call(
        "GET", f"/api/rental/charges?service_month={MONTH}"
               f"&limit=100&offset={_off}")
    if status != 200 or not rows:
        break
    found = [r for r in rows if str(r.get("id")) == str(PK1_CHARGE)]
    if found:
        break
check("FIXIP-14 query_charges lists the parking charge with its parking "
      "contract/lot codes and a NULL lease_code",
      status == 200 and len(found) == 1
      and found[0].get("parking_contract_code") == f"FXIP-PK1-{TAG}"
      and found[0].get("parking_lot_code") == f"FXIP-P1-{TAG}"
      and found[0].get("lease_code") is None,
      f"{status} found={found}")
status, detail = manager.call("GET", f"/api/rental/charges/{PK1_CHARGE}")
check("FIXIP-15 charge_detail returns the parking charge (not dropped "
      "by the leases JOIN) with parking_contract_id set",
      status == 200 and str(detail.get("parking_contract_id")) == str(PK1)
      and detail.get("parking_contract_code") == f"FXIP-PK1-{TAG}",
      f"{status} {str(detail)[:200]}")

# ---------------------------------------------------------------------------
# 5. Payment -> allocation -> settlement of the attributed contract
# ---------------------------------------------------------------------------
ESCROW = sql1("SELECT id FROM fund_accounts WHERE account_code='ESCROW'")
status, pay = finance.call("POST", "/api/rental/payments", {
    "received_date": f"{MONTH}-20", "amount": 8000,
    "payer_name": "FIXIP Parking Tenant 1", "payer_party_id": TP1,
    "payment_source": "TENANT", "fund_account_id": int(ESCROW or 0),
    "idempotency_key": f"fixip-pay-{TAG}",
    "management_contract_id": MC1})
PAY = pay.get("id") if isinstance(pay, dict) else None
check("FIXIP-16a a payment for the parking charge amount is created "
      "against MC1", status == 201 and PAY, f"{status} {pay}")
status, alloc = finance.call("POST", f"/api/rental/payments/{PAY}/allocate", {
    "charge_id": int(PK1_CHARGE or 0), "amount": 8000,
    "idempotency_key": f"fixip-alloc-{TAG}",
    "payment_version": 1, "charge_version": 1})
ALLOC = alloc.get("id") if isinstance(alloc, dict) else None
check("FIXIP-16b the parking charge is allocated through the regular "
      "payment path and becomes PAID",
      status == 201 and ALLOC
      and sql1(f"SELECT status FROM rent_charges WHERE id={PK1_CHARGE}")
      == "PAID",
      f"{status} {alloc}")
status, stl = exec_c.call("POST", "/api/rental/settlements/generate", {
    "management_contract_id": MC1, "settlement_month": MONTH})
check("FIXIP-17 the attributed contract's settlement includes the "
      "parking receipt: an INCOME line for the allocation exists and "
      "collected_income is the parking amount 8000",
      status == 201
      and sql1(f"""SELECT COUNT(*) FROM settlement_lines l
                   JOIN owner_settlements s ON s.id=l.settlement_id
                   WHERE s.management_contract_id={MC1}
                     AND s.settlement_month='{MONTH}-01'
                     AND l.line_type='INCOME'
                     AND l.source_type='payment_allocation'
                     AND l.source_id={ALLOC or -1}""") == "1"
      and sql1(f"""SELECT collected_income FROM owner_settlements
                   WHERE management_contract_id={MC1}
                     AND settlement_month='{MONTH}-01'""") == "8000",
      f"{status} {str(stl)[:200]}")

h.finish()
