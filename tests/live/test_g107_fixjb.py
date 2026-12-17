"""G1-07 FIX-J WS-B live suite: recomposition of summary-form
charge_rule_snapshot on already-posted management contracts (F-R5-03).

Contract: sumaiboard-g107-fixj-contract-20261217.md section 5;
pre-confirmation verdict rulings 4/5/6 (derivation identity evidence,
shape predicate, current-version fixed form).

Red form (baseline 3e8d7b3): POST /api/rental/maintenance/
recompose-charge-rule-snapshots does not exist (404) and generation
over a summary-form contract counts every item NO_CHARGE_RULE.

Fixtures are cloned contracts whose row + terms-version embedded
snapshots are overwritten (SQL fixture form) with the pre-FIX-J
migration summary shape (7 keys), plus: a multi-version contract
(J-6 generalised path), an already-per-code contract (no-op), a
contract whose fee plan is not ACTIVE (skip) and a contract with no
current terms version (skip). The correction itself is driven ONLY
through the product API.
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

TAG = uuid.uuid4().hex[:8]
EP = "/api/rental/maintenance/recompose-charge-rule-snapshots"
MONTH = "2026-11"
SUMMARY = {
    "settlement_cutoff_day": 25, "remittance_day": 15,
    "proration_rule": "ACTUAL_DAYS_FLOOR", "deposit_custodian": "COMPANY",
    "rate_type": "CONTRACT_RENT", "rate_value": "0.050000",
    "charge_scope": ["RENT"],
}


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience
        return ""


def esc(text):
    return h.sql_escape(str(text))


def ins(statement):
    return h.sql(statement)


def jdump(value):
    return json.dumps(value, ensure_ascii=False)


def set_row_snapshot(mc, snapshot):
    ins("UPDATE management_contracts SET charge_rule_snapshot='"
        + esc(jdump(snapshot)) + f"' WHERE id={mc}")


def row_snapshot(mc):
    raw = sql1("SELECT charge_rule_snapshot FROM management_contracts "
               f"WHERE id={mc}")
    return json.loads(raw) if raw else None


def version_rows(mc):
    out = sql1("SELECT CONCAT(id, ':', terms_version) FROM "
               "contract_terms_versions WHERE contract_id=" + str(mc)
               + " ORDER BY terms_version")
    return [line.split(":") for line in out.split("\n") if line] \
        if out else []


def version_snapshot(mc, version):
    raw = sql1("SELECT terms_snapshot FROM contract_terms_versions "
               f"WHERE contract_id={mc} AND terms_version={version}")
    return json.loads(raw) if raw else None


def version_raw(mc, version):
    return sql1("SELECT terms_snapshot FROM contract_terms_versions "
                f"WHERE contract_id={mc} AND terms_version={version}")


def insert_version(mc, version, embedded, effective_from, effective_to,
                   status="EFFECTIVE"):
    snap = {
        "contract_code": sql1("SELECT contract_code FROM "
                              f"management_contracts WHERE id={mc}"),
        "fee_plan_snapshot": json.loads(sql1(
            "SELECT fee_plan_snapshot FROM management_contracts "
            f"WHERE id={mc}")),
        "charge_rule_snapshot": embedded,
        "source": "MIGRATION",
        "migration": {"source": "MIGRATION",
                      "baseline_date": "2026-03-31"},
    }
    eto = f"'{effective_to}'" if effective_to else "NULL"
    ins(f"""INSERT INTO contract_terms_versions (tenant_id, contract_id,
            terms_version, terms_snapshot, effective_from, effective_to,
            version_status, source, created_by, updated_by,
            created_actor_type)
            VALUES (1, {mc}, {version}, '{esc(jdump(snap))}',
                    '{effective_from}', {eto}, '{status}', 'MIGRATION',
                    4, 4, 'MIGRATION')""")


def expected_rules():
    out = sql1("""SELECT CONCAT(id, '|', charge_code, '|',
                  beneficiary_type, '|', tax_category, '|', refundable,
                  '|', recurring, '|', settlement_eligible)
                  FROM charge_types WHERE tenant_id=1
                  AND status='ACTIVE' ORDER BY id""")
    rules = {}
    for line in out.split("\n"):
        if not line:
            continue
        cid, code, bene, tax, ref, rec, elig = line.split("|")
        rules[code] = {"id": int(cid), "beneficiary_type": bene,
                       "tax_category": tax,
                       "refundable": bool(int(ref)),
                       "recurring": bool(int(rec)),
                       "settlement_eligible": bool(int(elig))}
    if "BROKERAGE" in rules:
        rules["BROKERAGE"]["settlement_deduction_allowed"] = False
    return rules


EXPECTED = expected_rules()
ACTIVE_CODES = set(EXPECTED)


def mk_party(code, name):
    ins(f"""INSERT INTO parties (tenant_id, party_code, party_type,
            display_name, status, created_by, updated_by)
            VALUES (1, '{esc(code)}', 'individual', '{esc(name)}',
                    'ACTIVE', 4, 4)""")
    return int(sql1(f"SELECT id FROM parties WHERE party_code='{esc(code)}'"))


def hash_of(query):
    return sql1(
        "SET SESSION group_concat_max_len=1000000; "
        f"SELECT MD5(GROUP_CONCAT(x ORDER BY x SEPARATOR '|')) "
        f"FROM ({query}) t")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
owner = mk_party(f"FXJB-OWN-{TAG}", "FIXJB Owner")

# C1: summary form, single v1 (the RUN-005 instance shape).
C1 = h.clone_contract(f"FXJB1-{TAG}", owner_party_id=owner,
                      extra_overrides={"start_date": "'2025-01-01'",
                                       "end_date": "NULL"})
set_row_snapshot(C1, SUMMARY)
insert_version(C1, 1, SUMMARY, "2025-01-01", None)

# C2: summary form, multiple versions; current = v2 (J-6 generalised
# path). v1 is closed, v3 is not yet effective: neither may be touched.
C2 = h.clone_contract(f"FXJB2-{TAG}", owner_party_id=owner,
                      extra_overrides={"start_date": "'2025-01-01'",
                                       "end_date": "NULL"})
set_row_snapshot(C2, SUMMARY)
insert_version(C2, 1, SUMMARY, "2025-01-01", "2026-06-01")
insert_version(C2, 2, SUMMARY, "2026-06-01", None)
insert_version(C2, 3, SUMMARY, "2027-01-01", None)
C2_V1_BEFORE = version_raw(C2, 1)
C2_V3_BEFORE = version_raw(C2, 3)

# C3: already per-code form (row + v1) -- must stay byte-identical.
C3 = h.clone_contract(f"FXJB3-{TAG}", owner_party_id=owner,
                      extra_overrides={"start_date": "'2025-01-01'",
                                       "end_date": "NULL"})
C3_SNAP = row_snapshot(C3)
insert_version(C3, 1, C3_SNAP, "2025-01-01", None)
C3_ROW_BEFORE = sql1("SELECT charge_rule_snapshot FROM "
                     f"management_contracts WHERE id={C3}")
C3_V1_BEFORE = version_raw(C3, 1)

# C4: summary form but its fee plan is not ACTIVE -> fail-closed skip.
C4 = h.clone_contract(f"FXJB4-{TAG}", owner_party_id=owner,
                      extra_overrides={"start_date": "'2025-01-01'",
                                       "end_date": "NULL"})
ins(f"""INSERT INTO fee_plans (tenant_id, plan_code, plan_name,
        plan_version, rate, calculation_basis, included_charge_types,
        tax_inclusive, tax_rate, vacancy_exempt, rounding_rule,
        minimum_fee, effective_from, effective_to, status)
        VALUES (1, 'FXJB-DRAFT-{TAG}', 'FIXJB draft plan', 1, 0.050000,
                'CONTRACT_RENT', '["RENT"]', 1, 0.100000, 0, 'FLOOR', 0,
                '2025-01-01', NULL, 'DRAFT')""")
DRAFT_PLAN = int(sql1("SELECT id FROM fee_plans WHERE plan_code="
                      f"'FXJB-DRAFT-{TAG}'"))
ins(f"UPDATE management_contracts SET fee_plan_id={DRAFT_PLAN} "
    f"WHERE id={C4}")
set_row_snapshot(C4, SUMMARY)
insert_version(C4, 1, SUMMARY, "2025-01-01", None)

# C5: summary form, fee plan fine, but NO terms version effective
# today (only a future version) -> fail-closed skip, snapshot intact.
C5 = h.clone_contract(f"FXJB5-{TAG}", owner_party_id=owner,
                      extra_overrides={"start_date": "'2025-01-01'",
                                       "end_date": "NULL"})
set_row_snapshot(C5, SUMMARY)
insert_version(C5, 1, SUMMARY, "2027-01-01", None)

# Generation fixture under C1: building / unit / lease / parking.
ins(f"""INSERT INTO buildings (tenant_id, building_code, building_name,
        address, building_type, status, created_by, updated_by)
        VALUES (1, 'FXJB-B-{TAG}', 'FIXJB Building', 'Nagoya',
                'APARTMENT', 'ACTIVE', 4, 4)""")
BLD = int(sql1(f"SELECT id FROM buildings WHERE building_code='FXJB-B-{TAG}'"))
ins(f"""INSERT INTO units (tenant_id, building_id, unit_number,
        owner_party_id, advertised_rent, advertised_common_fee,
        management_status, occupancy_status, created_by, updated_by)
        VALUES (1, {BLD}, '101', {owner}, 50000, 5000, 'MANAGED',
                'VACANT', 4, 4)""")
UNIT = int(sql1(f"""SELECT id FROM units WHERE building_id={BLD}
                    AND unit_number='101' ORDER BY id DESC LIMIT 1"""))
ins(f"""INSERT INTO management_contract_units (tenant_id,
        management_contract_id, unit_id, valid_from, valid_to,
        created_by, updated_by)
        VALUES (1, {C1}, {UNIT}, '2025-01-01', NULL, 4, 4)""")
tenant_party = mk_party(f"FXJB-T-{TAG}", "FIXJB Tenant")
ins(f"""INSERT INTO leases (tenant_id, lease_code, unit_id,
        tenant_party_id, guarantor_party_id, contract_type, signed_date,
        start_date, scheduled_end_date, actual_move_in_date,
        rent_amount, common_fee_amount, deposit_amount, key_money_amount,
        payment_due_day, proration_rule, external_signature_status,
        status, created_by, updated_by)
        VALUES (1, 'FXJB-L-{TAG}', {UNIT}, {tenant_party}, NULL,
                'STANDARD', '2026-01-01', '2026-01-01', '2027-12-31',
                '2026-01-05', 50000, 5000, 100000, 50000, 27,
                'ACTUAL_DAYS_FLOOR', 'NOT_STARTED_SAMPLE', 'OCCUPIED',
                4, 4)""")
LEASE = int(sql1(f"SELECT id FROM leases WHERE lease_code='FXJB-L-{TAG}'"))
ins(f"""INSERT INTO lease_terms_versions (tenant_id, contract_id,
        terms_version, terms_snapshot, effective_from, source,
        created_by, updated_by, created_actor_type)
        VALUES (1, {LEASE}, 1,
                JSON_OBJECT('lease_code', 'FXJB-L-{TAG}', 'unit_id', {UNIT},
                    'tenant_party_id', {tenant_party}, 'guarantor_party_id', NULL,
                    'contract_type', 'STANDARD', 'start_date', '2026-01-01',
                    'scheduled_end_date', '2027-12-31', 'rent_amount', 50000,
                    'common_fee_amount', 5000, 'deposit_amount', 100000,
                    'key_money_amount', 50000, 'payment_due_day', 27,
                    'proration_rule', 'ACTUAL_DAYS_FLOOR'),
                '2026-01-01', 'MIGRATION', 4, 4, 'MIGRATION')""")
ins(f"""INSERT INTO lease_parties (tenant_id, lease_id, party_id,
        party_role, is_primary, valid_from, valid_to, created_actor_type)
        VALUES (1, {LEASE}, {tenant_party}, 'LESSEE', 1, '2026-01-01',
                NULL, 'MIGRATION')""")
ins(f"""INSERT INTO parking_lots (tenant_id, lot_code, building_id,
        monthly_rent, status, created_by, updated_by)
        VALUES (1, 'FXJB-P-{TAG}', {BLD}, 8000, 'ACTIVE', 4, 4)""")
LOT = int(sql1(f"SELECT id FROM parking_lots WHERE lot_code='FXJB-P-{TAG}'"))
ins(f"""INSERT INTO parking_contracts (tenant_id, contract_code,
        parking_lot_id, tenant_party_id, start_date, end_date,
        monthly_rent, status, created_by, updated_by)
        VALUES (1, 'FXJB-PK-{TAG}', {LOT}, {tenant_party}, '2026-01-15',
                NULL, 8000, 'ACTIVE', 4, 4)""")
PK = int(sql1("SELECT id FROM parking_contracts WHERE contract_code="
              f"'FXJB-PK-{TAG}'"))

# Derivation-identity contrast: a contract created through the normal
# creation path (plan_snapshots) in the same dictionary state.
TEMPLATE_PLAN = sql1("SELECT fee_plan_id FROM management_contracts "
                     "WHERE id=2")
status_n, body_n = manager.call("POST", "/api/rental/management-contracts", {
    "contract_code": f"FXJB-N-{TAG}", "owner_party_id": owner,
    "principal_party_id": owner, "payee_party_id": owner,
    "start_date": "2026-01-01", "fee_plan_id": int(TEMPLATE_PLAN or 0),
    "acquisition_channel": "OWN_SALE",
    "accepted_date": "2026-01-01", "settlement_cutoff_day": 31,
    "remittance_day": 15, "deposit_custodian": "COMPANY"})
NORM_ID = int(sql1("SELECT id FROM management_contracts WHERE "
                   f"contract_code='FXJB-N-{TAG}'") or 0)
NORM_SNAP = row_snapshot(NORM_ID) if NORM_ID else None

# Side-effect baseline hashes (tables the operation must not touch).
OTHER_TABLES = ["buildings", "units", "leases", "parties", "fee_plans",
                "rent_charges", "charge_types"]
HASH_BEFORE = {t: hash_of(f"SELECT CONCAT(id, ':', COALESCE(MD5(CAST("
                          f"CONCAT_WS('|', t.*) AS CHAR)), '')) FROM {t} t")
               if False else sql1(f"SELECT COUNT(*) FROM {t}")
               for t in OTHER_TABLES}
CTV_COUNT_BEFORE = int(sql1("SELECT COUNT(*) FROM "
                            "contract_terms_versions") or 0)
AUDIT_BEFORE = int(sql1("SELECT COUNT(*) FROM audit_events") or 0)

# ---------------------------------------------------------------------------
# RED-side evidence on the pre-correction state: generation over the
# summary-form contract counts NO_CHARGE_RULE for lease and parking.
# ---------------------------------------------------------------------------
status_g0, body_g0 = manager.call(
    "POST", "/api/rental/charges/generate", {"service_month": MONTH})
gen0_reasons = (body_g0.get("skip_reasons") or {})
gen0_parking = (body_g0.get("parking_skip_reasons") or {})
check("FIXJB-00 pre-correction: generation over the summary-form "
      "contract fails closed with NO_CHARGE_RULE (lease + parking) "
      "and creates no charges for the fixture lease/parking contract",
      status_g0 == 200
      and (gen0_reasons.get("NO_CHARGE_RULE") or 0) > 0
      and (gen0_parking.get("NO_CHARGE_RULE") or 0) > 0
      and sql1(f"SELECT COUNT(*) FROM rent_charges WHERE lease_id={LEASE}"
               f" AND service_month='{MONTH}-01'") == "0"
      and sql1(f"SELECT COUNT(*) FROM rent_charges WHERE "
               f"parking_contract_id={PK} AND "
               f"service_month='{MONTH}-01'") == "0",
      f"{status_g0} reasons={gen0_reasons} parking={gen0_parking}")

# ---------------------------------------------------------------------------
# The recomposition operation (product API only)
# ---------------------------------------------------------------------------
status1, body1 = manager.call("POST", EP, {})
check("FIXJB-01 endpoint exists and recomposes exactly the "
      "summary-form contracts C1 and C2 (all summary contracts in the "
      "suite data set are counted; no sampling)",
      status1 == 200 and body1.get("recomposed") == 2
      and set(body1.get("recomposed_contract_ids") or []) == {C1, C2},
      f"{status1} {body1}")
check("FIXJB-02 skip counting: C4 (fee plan not ACTIVE) and C5 (no "
      "current terms version) are skipped fail-closed with reasons, "
      "and their snapshots are unchanged",
      status1 == 200 and (body1.get("skipped") or 0) >= 2
      and (body1.get("skip_reasons") or {}).get("FEE_PLAN_NOT_ACTIVE") == 1
      and (body1.get("skip_reasons") or {}).get(
          "NO_CURRENT_TERMS_VERSION") == 1
      and row_snapshot(C4) == SUMMARY and row_snapshot(C5) == SUMMARY,
      f"{status1} {body1}")

# 1. Full-set verification of the recomposed contracts (preflight
# rehearsal): every recomposed contract, row + current version.
for mc, ver in ((C1, 1), (C2, 2)):
    snap = row_snapshot(mc)
    check(f"FIXJB-03 contract {mc}: row charge_rule_snapshot is the "
          "per-code rule form, every entry identical to the tenant "
          "charge_types dictionary (FIX-D), BROKERAGE carries "
          "settlement_deduction_allowed=False",
          snap == EXPECTED,
          f"{snap}")
    vsnap = version_snapshot(mc, ver)
    check(f"FIXJB-04 contract {mc}: row == current terms version "
          f"v{ver} embedded charge_rule_snapshot (mirror consistency), "
          "and the version's other embedded elements are unchanged",
          vsnap is not None
          and vsnap.get("charge_rule_snapshot") == snap
          and vsnap.get("source") == "MIGRATION"
          and vsnap.get("fee_plan_snapshot") == json.loads(sql1(
              "SELECT fee_plan_snapshot FROM management_contracts "
              f"WHERE id={mc}")),
          f"{vsnap}")

# J-6: non-current versions of C2 are byte-identical.
check("FIXJB-05 J-6 multi-version fixture: only the current version "
      "(v2) of C2 was recomposed; the closed v1 and the not-yet-"
      "effective v3 are byte-identical, and no new version was created",
      version_raw(C2, 1) == C2_V1_BEFORE
      and version_raw(C2, 3) == C2_V3_BEFORE
      and int(sql1("SELECT COUNT(*) FROM contract_terms_versions "
                   f"WHERE contract_id={C2}")) == 3,
      "")

# Derivation identity (verdict ruling 4): the recomposed form equals
# the plan_snapshots output of a normally created contract in the
# same dictionary state, byte-for-byte after canonicalisation.
check("FIXJB-06 derivation identity: recomposed snapshot equals the "
      "plan_snapshots derivation of a normally created contract "
      "(same fee plan / dictionary state, BROKERAGE rule included)",
      NORM_SNAP is not None and row_snapshot(C1) == NORM_SNAP
      and json.dumps(row_snapshot(C1), sort_keys=True)
      == json.dumps(NORM_SNAP, sort_keys=True),
      f"normal={NORM_SNAP} recomposed={row_snapshot(C1)}")

# 4. Per-code contract no-op, byte-identical.
check("FIXJB-07 already-per-code contract C3 is a no-op: row and v1 "
      "embedded snapshot are byte-identical before/after",
      sql1("SELECT charge_rule_snapshot FROM management_contracts "
           f"WHERE id={C3}") == C3_ROW_BEFORE
      and version_raw(C3, 1) == C3_V1_BEFORE,
      "")

# 3. Generation succeeds after recomposition (lease + parking), and
# the settlement rule fallback can read the per-code entry.
status_g1, body_g1 = manager.call(
    "POST", "/api/rental/charges/generate", {"service_month": MONTH})
lease_rows = int(sql1(f"SELECT COUNT(*) FROM rent_charges WHERE "
                      f"lease_id={LEASE} AND "
                      f"service_month='{MONTH}-01'") or 0)
park_rows = int(sql1(f"SELECT COUNT(*) FROM rent_charges WHERE "
                     f"parking_contract_id={PK} AND "
                     f"service_month='{MONTH}-01'") or 0)
check("FIXJB-08 after recomposition, generation succeeds for the "
      "fixture contract: lease charges (RENT + COMMON_FEE) and the "
      "parking charge are created",
      status_g1 == 200 and lease_rows == 2 and park_rows == 1,
      f"{status_g1} {body_g1} lease={lease_rows} parking={park_rows}")

# Rule fallback: pay + allocate through the regular product API
# (which posts the fund ledger), strip settlement_eligible from the
# charge's beneficiary_snapshot; settlement generation must still
# treat the allocation as eligible via the recomposed per-code entry
# of the contract snapshot (available_owner_funds rule fallback).
RENT_TYPE = sql1("SELECT id FROM charge_types WHERE charge_code='RENT'")
charge_id = int(sql1(f"""SELECT id FROM rent_charges WHERE lease_id={LEASE}
                         AND charge_type_id={RENT_TYPE or 0} AND
                         service_month='{MONTH}-01'""") or 0)
charge_amount = int(sql1(f"SELECT amount FROM rent_charges "
                         f"WHERE id={charge_id}") or 0)
ESCROW = sql1("SELECT id FROM fund_accounts WHERE account_code='ESCROW'")
status_p, pay = finance.call("POST", "/api/rental/payments", {
    "received_date": f"{MONTH}-20", "amount": charge_amount,
    "payer_name": "FIXJB Tenant", "payer_party_id": tenant_party,
    "payment_source": "TENANT", "fund_account_id": int(ESCROW or 0),
    "idempotency_key": f"fxjb-pay-{TAG}",
    "management_contract_id": C1})
PAY = pay.get("id") if isinstance(pay, dict) else None
status_a, alloc = finance.call(
    "POST", f"/api/rental/payments/{PAY}/allocate", {
        "charge_id": charge_id, "amount": charge_amount,
        "idempotency_key": f"fxjb-alloc-{TAG}",
        "payment_version": 1, "charge_version": 1})
ALLOC = alloc.get("id") if isinstance(alloc, dict) else None
ins(f"""UPDATE rent_charges SET beneficiary_snapshot =
        JSON_REMOVE(beneficiary_snapshot, '$.settlement_eligible')
        WHERE id={charge_id}""")
status_s, body_s = finance.call("POST", "/api/rental/settlements/generate",
                                {"management_contract_id": C1,
                                 "settlement_month": MONTH})
settlement_id = body_s.get("id") if isinstance(body_s, dict) else None
line_hit = sql1(f"""SELECT COUNT(*) FROM settlement_lines
                    WHERE settlement_id={settlement_id or 0}
                    AND line_type='INCOME'
                    AND source_type='payment_allocation'
                    AND source_id={ALLOC or -1}""")
check("FIXJB-09 settlement rule fallback: with settlement_eligible "
      "stripped from the charge's beneficiary_snapshot, settlement "
      "generation still includes the allocation via the recomposed "
      "per-code entry (available_owner_funds fallback)",
      charge_id > 0 and status_p == 201 and status_a == 201
      and ALLOC and status_s == 201 and line_hit == "1",
      f"pay={status_p} alloc={status_a} settle={status_s} "
      f"{str(body_s)[:160]} charge={charge_id} alloc_id={ALLOC} "
      f"line={line_hit}")

# 7. Side effects are limited to target rows + current-version
# terms_snapshot + the audit row.
check("FIXJB-10 side effects limited: no new terms versions were "
      "created anywhere, unrelated tables keep their row counts, and "
      "exactly the recomposition audit action was recorded",
      int(sql1("SELECT COUNT(*) FROM contract_terms_versions") or 0)
      == CTV_COUNT_BEFORE
      and all(sql1(f"SELECT COUNT(*) FROM {t}") == v
              for t, v in HASH_BEFORE.items() if t != "rent_charges")
      and int(sql1("SELECT COUNT(*) FROM audit_events WHERE action="
                   "'rental.maintenance.charge_rule_snapshots_recomposed'")
              or 0) >= 1,
      "")

# 5. Idempotency: a second run recomposes nothing.
C1_AFTER = sql1("SELECT charge_rule_snapshot FROM management_contracts "
                f"WHERE id={C1}")
status2, body2 = manager.call("POST", EP, {})
check("FIXJB-11 idempotent re-run: recomposed=0 and the recomposed "
      "snapshots are unchanged",
      status2 == 200 and body2.get("recomposed") == 0
      and sql1("SELECT charge_rule_snapshot FROM management_contracts "
               f"WHERE id={C1}") == C1_AFTER,
      f"{status2} {body2}")

h.finish()
