"""G1-07 FIX-I WS1 live suite: lease-terms v1 establishment path (F-R5-01).

Contract: sumaiboard-g107-fixi-contract-20261217.md section 1 / 3.1.
Red form (baseline ed40708): POST /api/rental/maintenance/
establish-lease-terms-v1 does not exist (404).

The suite builds migrated-style leases directly in SQL fixture form
(status set without the sign/move-in transitions, so NO lease terms v1
exists for them -- exactly the RUN-005 instance shape), plus one lease
with a pre-existing v1, then drives the establishment ONLY through the
product API and verifies:
- all four eligible statuses (SIGNED / OCCUPIED / TERMINATION_PENDING /
  ENDED) receive a v1; DRAFT / CANCELLED never do (M-19);
- the pre-existing v1 is byte-identical afterwards (already_present);
- FULL verification of every established v1 (source / effective_from /
  snapshot mirror fields, all rows counted, no sampling) -- the rehearsal
  of the RUN-005 restart preflight full check;
- zero side effects outside lease_terms_versions (+ audit): system
  configs (share_settlement_enabled / cutover:* included), branches,
  lease_parties, contract_terms_versions and deposits are hash-identical;
- idempotent re-run (established=0, row count unchanged);
- charges/generate recovers for the established leases (no 422).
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

TAG = uuid.uuid4().hex[:8]
EP = "/api/rental/maintenance/establish-lease-terms-v1"
MONTH = "2026-11"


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


def mk_party(code, name):
    ins(f"""INSERT INTO parties (tenant_id, party_code, party_type,
            display_name, status, created_by, updated_by)
            VALUES (1, '{esc(code)}', 'individual', '{esc(name)}',
                    'ACTIVE', 4, 4)""")
    return int(sql1(f"SELECT id FROM parties WHERE party_code='{esc(code)}'"))


def hash_of(query):
    return sql1(
        "SET SESSION group_concat_max_len=1000000; "
        f"SELECT MD5(GROUP_CONCAT(x ORDER BY x SEPARATOR '|')) FROM ({query}) t")


# ---------------------------------------------------------------------------
# Fixture: one building, seven units, one management contract covering all
# units, seven leases in the migrated shape (no v1 except the pre-existing
# one inserted in the primitive's own snapshot shape).
# ---------------------------------------------------------------------------
owner = mk_party(f"FXI-OWN-{TAG}", "FIXI Owner")
ins(f"""INSERT INTO buildings (tenant_id, building_code, building_name,
        address, building_type, status, created_by, updated_by)
        VALUES (1, 'FXI-B-{TAG}', 'FIXI Building', 'Nagoya', 'APARTMENT',
                'ACTIVE', 4, 4)""")
BLD = int(sql1(f"SELECT id FROM buildings WHERE building_code='FXI-B-{TAG}'"))
MC = h.clone_contract(f"FXI-{TAG}", owner_party_id=owner,
                      extra_overrides={"start_date": "'2025-01-01'",
                                       "end_date": "NULL"})

UNITS = []
for i in range(1, 8):
    ins(f"""INSERT INTO units (tenant_id, building_id, unit_number,
            owner_party_id, advertised_rent, advertised_common_fee,
            management_status, occupancy_status, created_by, updated_by)
            VALUES (1, {BLD}, '10{i}', {owner}, 50000, 5000,
                    'MANAGED', 'VACANT', 4, 4)""")
    uid = int(sql1(f"""SELECT id FROM units WHERE building_id={BLD}
                       AND unit_number='10{i}' ORDER BY id DESC LIMIT 1"""))
    UNITS.append(uid)
    ins(f"""INSERT INTO management_contract_units
            (tenant_id, management_contract_id, unit_id, valid_from, valid_to,
             created_by, updated_by)
            VALUES (1, {MC}, {uid}, '2025-01-01', NULL, 4, 4)""")


def mk_lease(idx, unit, status, signed="2026-01-01", move_in=None,
             sched_out=None, actual_out=None):
    tenant = mk_party(f"FXI-T{idx}-{TAG}", f"FIXI Tenant {idx}")
    code = f"FXI-L{idx}-{TAG}"
    ins(f"""INSERT INTO leases (tenant_id, lease_code, unit_id,
            tenant_party_id, guarantor_party_id, contract_type, signed_date,
            start_date, scheduled_end_date, actual_move_in_date,
            scheduled_move_out_date, actual_move_out_date,
            termination_notice_date, rent_amount, common_fee_amount,
            deposit_amount, key_money_amount, payment_due_day,
            proration_rule, external_signature_status, status,
            created_by, updated_by)
            VALUES (1, '{code}', {unit}, {tenant}, NULL, 'STANDARD',
                    {f"'{signed}'" if signed else "NULL"}, '2026-01-01',
                    '2027-12-31',
                    {f"'{move_in}'" if move_in else "NULL"},
                    {f"'{sched_out}'" if sched_out else "NULL"},
                    {f"'{actual_out}'" if actual_out else "NULL"},
                    {"'2026-10-01'" if status == 'TERMINATION_PENDING' else 'NULL'},
                    50000, 5000, 100000, 50000, 27, 'ACTUAL_DAYS_FLOOR',
                    'NOT_STARTED_SAMPLE', '{status}', 4, 4)""")
    return int(sql1(f"SELECT id FROM leases WHERE lease_code='{code}'"))


L_SIGNED = mk_lease(1, UNITS[0], "SIGNED")
L_OCCUPIED = mk_lease(2, UNITS[1], "OCCUPIED", move_in="2026-01-05")
L_TERM = mk_lease(3, UNITS[2], "TERMINATION_PENDING", move_in="2026-01-05",
                  sched_out="2026-12-31")
L_ENDED = mk_lease(4, UNITS[3], "ENDED", move_in="2026-01-05",
                   sched_out="2026-10-31", actual_out="2026-10-31")
L_DRAFT = mk_lease(5, UNITS[4], "DRAFT", signed=None)
L_CANCELLED = mk_lease(6, UNITS[5], "CANCELLED")
L_PREEXIST = mk_lease(7, UNITS[6], "OCCUPIED", move_in="2026-01-05")

LEASE_SNAP = """JSON_OBJECT('lease_code', lease_code, 'unit_id', unit_id,
    'tenant_party_id', tenant_party_id, 'guarantor_party_id', guarantor_party_id,
    'contract_type', contract_type,
    'start_date', DATE_FORMAT(start_date, '%Y-%m-%d'),
    'scheduled_end_date', DATE_FORMAT(scheduled_end_date, '%Y-%m-%d'),
    'rent_amount', rent_amount, 'common_fee_amount', common_fee_amount,
    'deposit_amount', deposit_amount, 'key_money_amount', key_money_amount,
    'payment_due_day', payment_due_day, 'proration_rule', proration_rule)"""
ins(f"""INSERT INTO lease_terms_versions (tenant_id, contract_id,
        terms_version, terms_snapshot, effective_from, source,
        created_by, updated_by, created_actor_type)
        SELECT 1, id, 1, {LEASE_SNAP}, start_date, 'MIGRATION', 4, 4,
               'MIGRATION' FROM leases WHERE id={L_PREEXIST}""")
PRE_SNAP = sql1(f"""SELECT terms_snapshot FROM lease_terms_versions
                    WHERE contract_id={L_PREEXIST} AND terms_version=1""")

ELIGIBLE = [L_SIGNED, L_OCCUPIED, L_TERM, L_ENDED]
INELIGIBLE = [L_DRAFT, L_CANCELLED]

# Side-effect baselines (content hashes + counts), taken before the call.
HASH_QUERIES = {
    "system_configs": "SELECT CONCAT(config_key, '=', CAST(value_json AS CHAR)) x FROM system_configs",
    "branches": "SELECT CONCAT(id, '=', branch_code, '=', status) x FROM branches",
    "lease_parties": "SELECT CONCAT(id, '=', lease_id, '=', party_id, '=', party_role, '=', valid_from, '=', COALESCE(valid_to, '')) x FROM lease_parties",
    "contract_terms_versions": "SELECT CONCAT(id, '=', contract_id, '=', terms_version, '=', effective_from, '=', source, '=', MD5(CAST(terms_snapshot AS CHAR))) x FROM contract_terms_versions",
    "deposits": "SELECT CONCAT(id, '=', lease_id, '=', management_contract_id, '=', agreed_amount, '=', received_amount, '=', refunded_amount, '=', status) x FROM deposits",
}
BEFORE_HASH = {name: hash_of(q) for name, q in HASH_QUERIES.items()}
BEFORE_COUNT = {name: sql1(f"SELECT COUNT(*) FROM {name}")
                for name in HASH_QUERIES}
TOTAL_LEASES = int(sql1("SELECT COUNT(*) FROM leases WHERE tenant_id=1") or 0)
LTV_BEFORE = int(sql1("SELECT COUNT(*) FROM lease_terms_versions") or 0)

# ---------------------------------------------------------------------------
# The establishment call (product API only).
# ---------------------------------------------------------------------------
status, body = manager.call("POST", EP, {})
check("FIXI-01 establishment endpoint exists and returns the breakdown "
      "{examined, established, already_present, ineligible, "
      "established_lease_ids}",
      status == 200 and isinstance(body, dict)
      and all(k in body for k in ("examined", "established",
                                  "already_present", "ineligible",
                                  "established_lease_ids")),
      f"{status} {body}")
established_ids = [int(x) for x in (body.get("established_lease_ids") or [])]

check("FIXI-02 all four eligible statuses (SIGNED/OCCUPIED/"
      "TERMINATION_PENDING/ENDED) with a missing v1 are established",
      all(x in established_ids for x in ELIGIBLE)
      and all(sql1(f"""SELECT COUNT(*) FROM lease_terms_versions
                       WHERE contract_id={x} AND terms_version=1""") == "1"
              for x in ELIGIBLE),
      f"established={established_ids} eligible={ELIGIBLE}")
check("FIXI-03 ineligible leases (DRAFT/CANCELLED) receive no v1 (M-19) "
      "and are not reported as established",
      all(x not in established_ids for x in INELIGIBLE)
      and all(sql1(f"""SELECT COUNT(*) FROM lease_terms_versions
                       WHERE contract_id={x}""") == "0" for x in INELIGIBLE),
      f"established={established_ids}")
check("FIXI-04 the pre-existing v1 is untouched (already_present): its "
      "snapshot is byte-identical and its lease is not re-established",
      L_PREEXIST not in established_ids
      and sql1(f"""SELECT terms_snapshot FROM lease_terms_versions
                   WHERE contract_id={L_PREEXIST} AND terms_version=1""")
      == PRE_SNAP and PRE_SNAP != "",
      "snapshot drift or re-establishment")

# Full verification over EVERY established v1 (restart-preflight rehearsal).
verified = 0
mismatches = []
for lease_id in established_ids:
    snap_raw = sql1(f"""SELECT terms_snapshot FROM lease_terms_versions
                        WHERE contract_id={lease_id} AND terms_version=1""")
    mirror_raw = sql1(f"SELECT {LEASE_SNAP} FROM leases WHERE id={lease_id}")
    src = sql1(f"""SELECT source FROM lease_terms_versions
                   WHERE contract_id={lease_id} AND terms_version=1""")
    eff = sql1(f"""SELECT effective_from FROM lease_terms_versions
                   WHERE contract_id={lease_id} AND terms_version=1""")
    start = sql1(f"SELECT start_date FROM leases WHERE id={lease_id}")
    try:
        snap = json.loads(snap_raw)
        mirror = json.loads(mirror_raw)
    except Exception:  # noqa: BLE001
        snap, mirror = None, None
    if src == "MIGRATION" and eff == start and snap is not None \
            and snap == mirror:
        verified += 1
    else:
        mismatches.append((lease_id, src, eff, start))
check("FIXI-05 FULL verification of every established v1: source="
      "MIGRATION, effective_from=lease.start_date and the snapshot equals "
      "the lease mirror on every field (all rows counted, no sampling)",
      verified == len(established_ids) and len(established_ids) >= 4,
      f"verified={verified}/{len(established_ids)} mismatches={mismatches}")
check("FIXI-06 classification is exhaustive: examined equals the tenant "
      "lease count and established+already_present+ineligible=examined",
      body.get("examined") == TOTAL_LEASES
      and (body.get("established") or 0) + (body.get("already_present") or 0)
      + (body.get("ineligible") or 0) == (body.get("examined") or -1),
      f"{body} total_leases={TOTAL_LEASES}")
check("FIXI-07 an audit row records the establishment under action "
      "rental.maintenance.lease_terms_v1_established",
      (sql1("""SELECT COUNT(*) FROM audit_logs WHERE
               action='rental.maintenance.lease_terms_v1_established'""")
       or "0") != "0",
      "no audit row")

AFTER_HASH = {name: hash_of(q) for name, q in HASH_QUERIES.items()}
AFTER_COUNT = {name: sql1(f"SELECT COUNT(*) FROM {name}")
               for name in HASH_QUERIES}
check("FIXI-08 zero side effects: system_configs (incl. "
      "share_settlement_enabled / cutover:*), branches, lease_parties, "
      "contract_terms_versions and deposits are count- and content-"
      "identical before/after (no backfill_g102 re-run)",
      AFTER_HASH == BEFORE_HASH and AFTER_COUNT == BEFORE_COUNT,
      f"hash_eq={AFTER_HASH == BEFORE_HASH} count_eq={AFTER_COUNT == BEFORE_COUNT}")

# Idempotent re-run.
status2, body2 = manager.call("POST", EP, {})
check("FIXI-09 re-run is idempotent: established=0 and the "
      "lease_terms_versions row count is unchanged",
      status2 == 200 and body2.get("established") == 0
      and int(sql1("SELECT COUNT(*) FROM lease_terms_versions") or 0)
      == LTV_BEFORE + len(established_ids),
      f"{status2} {body2}")

# Generation recovery for the established leases.
status3, body3 = manager.call("POST", "/api/rental/charges/generate",
                              {"service_month": MONTH})
check("FIXI-10 after establishment, charges/generate no longer fails "
      "with 422 for the established leases and bills the OCCUPIED lease",
      status3 == 200 and (body3.get("generated_count") or 0) > 0
      and (sql1(f"""SELECT COUNT(*) FROM rent_charges WHERE
                     lease_id={L_OCCUPIED} AND
                     service_month='{MONTH}-01'""") or "0") != "0",
      f"{status3} {body3}")

h.finish()
