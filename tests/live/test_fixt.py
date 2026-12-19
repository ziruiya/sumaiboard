"""FIX-T live suite (F-RUN010-01): correction of the coverage
derivation of the opening-deposit maintenance placement endpoint
POST /api/rental/maintenance/place-opening-deposit (WS-T1).

Contract: FIXT-CONTRACT-20261219 (verdict PASS_WITH_FILING, fixed
forms T-1..T-5 = option A):
  T-1 form A -- the endpoint derives the coverage contract by the
      opening-path coverage rule (latest management_contract_units
      row wins), not by a period evaluation at the lease start date;
  T-2 verbatim copy of coverage_contract semantics: ORDER BY
      cu.valid_from DESC, cu.id DESC LIMIT 1, no date predicate,
      no status predicate;
  T-3 local helper in rental.py only; management_for_period,
      sync_expected_deposit and coverage_contract are unchanged;
  T-4 this suite is new; the FIXS suite is unchanged.

Modes (env FIXT_MODE):
  red   -- FIXT-R1..R2 on baseline 6884fcc6: with the RUN-010
           premise (a coverage row exists, but the contract start
           and the coverage valid_from are BOTH after the lease
           start date) the baseline endpoint skips the target as
           NO_COVERAGE_CONTRACT and writes nothing (the
           F-RUN010-01 reproduction), and deposit-settlement
           generation cannot start without a deposits row
           (the GA-09b blocking shape).
  green -- FIXT-G1..G8 on the candidate (default).

Premise form: seed-row clones plus inserted coverage rows only;
the RUN-010 premise is built by placing the contract start_date
and the coverage valid_from AFTER the lease start_date. No placed
row is DELETEd to manufacture a premise.
"""
import os
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

G105 = "/api/rental/g105"
EP = "/api/rental/maintenance/place-opening-deposit"
MODE = os.environ.get("FIXT_MODE", "green")

_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once

h.guard_environment()
manager = h.demo(2)
hq = h.demo(3)
guest_c = h.guest()
anon = h.Client()

SEED_LEASE = int(h.sql(
    "SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_UNIT = int(h.sql(
    f"SELECT unit_id FROM leases WHERE id={SEED_LEASE}"))
SEED_CONTRACT = int(h.sql(
    "SELECT management_contract_id FROM management_contract_units "
    f"WHERE tenant_id=1 AND unit_id={SEED_UNIT} "
    "ORDER BY valid_from DESC LIMIT 1"))

LEASE_START = "2025-04-01"
LATE_START = "2026-04-01"


def rk(tag):
    return f"FIXT-{tag}-{uuid.uuid4().hex[:10]}"


def fresh_unit():
    unit_number = rk("unit")
    return h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{unit_number}'",
    }, f"unit_number='{unit_number}'")


def late_contract():
    """A management contract cloned from the seed contract whose
    start_date is AFTER the lease start (RUN-010 pattern)."""
    return h.clone_contract(rk("mc"), SEED_CONTRACT,
                            extra_overrides={
                                "start_date": f"'{LATE_START}'",
                                "end_date": "'2027-03-31'",
                            })


def add_coverage(unit_id, contract_id, valid_from, valid_to=None):
    vt = f"'{valid_to}'" if valid_to else "NULL"
    h.sql(
        "INSERT INTO management_contract_units (tenant_id, "
        "management_contract_id, unit_id, valid_from, valid_to, "
        "created_by, updated_by) VALUES "
        f"(1, {contract_id}, {unit_id}, '{valid_from}', {vt}, 2, 2)")


def clone_lease(unit_id, deposit=80000):
    code = rk("lease")
    return h.clone_row("leases", SEED_LEASE, {
        "lease_code": f"'{code}'", "unit_id": str(unit_id),
        "application_id": "NULL", "status": "'OCCUPIED'",
        "start_date": f"'{LEASE_START}'",
        "scheduled_end_date": "NULL",
        "actual_move_out_date": "NULL", "actual_move_in_date": "NULL",
        "deposit_amount": str(deposit),
    }, f"lease_code='{code}'")


def run010_lease():
    """RUN-010 premise: coverage row exists, but contract start
    and coverage valid_from are both after the lease start."""
    unit_id = fresh_unit()
    contract_id = late_contract()
    add_coverage(unit_id, contract_id, LATE_START, "2027-03-31")
    lease_id = clone_lease(unit_id)
    return lease_id, unit_id, contract_id


def dep_count(lease_id=None):
    where = f" AND lease_id={lease_id}" if lease_id else ""
    return int(h.sql(
        "SELECT COUNT(*) FROM deposits WHERE tenant_id=1" + where))


def deposits_snapshot(exclude_lease=None):
    where = (f" AND lease_id<>{exclude_lease}"
             if exclude_lease else "")
    return h.sql(
        "SELECT GROUP_CONCAT(CONCAT_WS('|', id, lease_id, "
        "management_contract_id, custodian_type, agreed_amount, "
        "received_amount, refunded_amount, transferred_amount, "
        "status, IFNULL(custodian_party_id,'~'), "
        "IFNULL(applied_amount,'~'), "
        "IFNULL(migration_batch_id,'~'), created_by, updated_by, "
        "version) ORDER BY id SEPARATOR ';') FROM deposits "
        "WHERE tenant_id=1" + where)


def fund_state():
    fle = int(h.sql(
        "SELECT COUNT(*) FROM fund_ledger_entries WHERE tenant_id=1"))
    ofs = int(h.sql(
        "SELECT COUNT(*) FROM opening_fund_segments WHERE tenant_id=1"))
    comp = h.sql(
        "SELECT CONCAT(COUNT(*), ':', IFNULL(SUM(agreed_amount),0)) "
        "FROM deposits WHERE tenant_id=1 AND custodian_type='COMPANY'")
    total = h.sql(
        "SELECT CONCAT(COUNT(*), ':', IFNULL(SUM(agreed_amount),0)) "
        "FROM deposits WHERE tenant_id=1")
    return fle, ofs, comp, total


def place(client, targets):
    return client.call("POST", EP, {"targets": targets})


def audit_reasons():
    return h.sql(
        "SET SESSION group_concat_max_len=100000; "
        "SELECT GROUP_CONCAT(reason SEPARATOR '\\n') FROM audit_events "
        "WHERE action='rental.maintenance.opening_deposit_placed'")


def nonstaff_client():
    import hashlib
    import http.cookiejar
    existing = h.sql(
        "SELECT id FROM users WHERE employee_code='EX-99' LIMIT 1")
    if not existing:
        h.sql(
            "INSERT INTO users (name, role, store_id, employee_code, "
            "display_name, password_hash, account_status, "
            "must_change_password) SELECT name, 'owner', store_id, "
            "'EX-99', display_name, password_hash, 'ACTIVE', 0 "
            "FROM users WHERE id=2")
    user_id = int(h.sql(
        "SELECT id FROM users WHERE employee_code='EX-99' LIMIT 1"))
    client = h.Client()
    token = "fixt-nonstaff-" + uuid.uuid4().hex
    digest = hashlib.sha256(token.encode()).hexdigest()
    h.sql(
        "INSERT INTO auth_sessions (id, user_id, token_hash, "
        "created_at, last_seen_at, expires_at, auth_stage, "
        "auth_epoch, policy_epoch) VALUES (UUID(), "
        f"{user_id}, '{digest}', "
        "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR), "
        "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR), "
        "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 21 HOUR), 'FULL', 1, 2)")
    client.jar.set_cookie(http.cookiejar.Cookie(
        version=0, name="mallboard_session", value=token, port=None,
        port_specified=False, domain="127.0.0.1",
        domain_specified=False, domain_initial_dot=False, path="/",
        path_specified=True, secure=False, expires=None, discard=True,
        comment=None, comment_url=None, rest={}))
    return client


def target(lease_id, custodian="OWNER", agreed=80000, received=80000):
    return {"lease_id": lease_id, "custodian_type": custodian,
            "agreed_amount": agreed, "received_amount": received}


if MODE == "red":
    lease_id, _unit, _contract = run010_lease()
    before = dep_count()
    s, b = place(manager, [target(lease_id)])
    h.check("FIXT-R1 RUN-010 shape: baseline endpoint skips as "
            "NO_COVERAGE_CONTRACT (F-RUN010-01 reproduction)",
            s == 200 and b.get("placed") == 0
            and b.get("skip_reasons", {}).get(
                "NO_COVERAGE_CONTRACT") == 1
            and lease_id in (b.get("skipped_targets", {})
                             .get("NO_COVERAGE_CONTRACT") or []),
            f"{s} {b}")
    h.check("FIXT-R1 baseline writes nothing for the skipped target",
            dep_count(lease_id) == 0 and dep_count() == before,
            f"lease_rows={dep_count(lease_id)} total={dep_count()}")
    s, b = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": 99999999, "idempotency_key": rk("settle")})
    h.check("FIXT-R2 settlement generation cannot start without "
            "a deposits row (GA-09b blocking shape)",
            s != 201, f"{s} {b}")
else:
    fle0, ofs0, comp0, total0 = fund_state()
    total0_n, total0_sum = (int(x) for x in total0.split(":"))

    base_max_id = int(h.sql(
        "SELECT IFNULL(MAX(id),0) FROM deposits WHERE tenant_id=1"))
    base_snap = h.sql(
        "SELECT GROUP_CONCAT(CONCAT_WS('|', id, lease_id, "
        "management_contract_id, custodian_type, agreed_amount, "
        "received_amount, refunded_amount, transferred_amount, "
        "status, IFNULL(custodian_party_id,'~'), "
        "IFNULL(applied_amount,'~'), "
        "IFNULL(migration_batch_id,'~'), created_by, updated_by, "
        "version) ORDER BY id SEPARATOR ';') FROM deposits "
        f"WHERE tenant_id=1 AND id<={base_max_id}")

    lease_id, unit_id, contract_id = run010_lease()
    owner_party = int(h.sql(
        f"SELECT owner_party_id FROM units WHERE tenant_id=1 "
        f"AND id={unit_id}"))
    others_before = deposits_snapshot(exclude_lease=lease_id)

    # ---- G1 RUN-010 shape placement + row form --------------------
    s, b = place(manager, [target(lease_id)])
    placed = b.get("placed_deposits") or []
    h.check("FIXT-G1 RUN-010 shape placement succeeds with "
            "breakdown response",
            s == 200 and b.get("examined") == 1
            and b.get("placed") == 1 and b.get("skipped") == 0
            and b.get("placement_path") == "FIX-S maintenance placement"
            and len(placed) == 1
            and placed[0].get("lease_id") == lease_id
            and placed[0].get("management_contract_id") == contract_id,
            f"{s} {b}")
    dep_id = placed[0]["deposit_id"] if placed else -1
    row = h.sql(
        "SELECT CONCAT_WS('|', lease_id, management_contract_id, "
        "custodian_type, agreed_amount, received_amount, "
        "refunded_amount, transferred_amount, status, "
        "IFNULL(custodian_party_id,'~'), applied_amount, "
        "IFNULL(migration_batch_id,'~')) FROM deposits "
        f"WHERE tenant_id=1 AND id={dep_id}")
    expect = (f"{lease_id}|{contract_id}|OWNER|80000|80000|0|0|"
              f"HELD|{owner_party}|0|~")
    h.check("FIXT-G1 placed row matches the opening form in every "
            "field (latest coverage row binds, S-4 NULL batch)",
            row == expect, f"row={row} expect={expect}")
    reasons = audit_reasons()
    h.check("FIXT-G1 audit records placed id, path and actor "
            "(string assert on the audit note)",
            "FIX-S maintenance placement" in reasons
            and f"'deposit_id': {dep_id}" in reasons
            and "placed=1" in reasons,
            f"audit={reasons[:300]}")

    # ---- G2 latest coverage row wins ------------------------------
    u2 = fresh_unit()
    old_c = late_contract()
    new_c = late_contract()
    add_coverage(u2, old_c, "2026-04-01", "2027-03-31")
    add_coverage(u2, new_c, "2026-05-01", "2027-03-31")
    lease2 = clone_lease(u2)
    s, b = place(manager, [target(lease2)])
    placed2 = b.get("placed_deposits") or []
    h.check("FIXT-G2 latest valid_from coverage row wins",
            s == 200 and len(placed2) == 1
            and placed2[0].get("management_contract_id") == new_c,
            f"{s} {b}")
    u3 = fresh_unit()
    first_c = late_contract()
    second_c = late_contract()
    add_coverage(u3, first_c, "2026-04-01", "2027-03-31")
    add_coverage(u3, second_c, "2026-04-01", "2027-03-31")
    lease3 = clone_lease(u3)
    s, b = place(manager, [target(lease3)])
    placed3 = b.get("placed_deposits") or []
    h.check("FIXT-G2 tie on valid_from: larger coverage row id wins",
            s == 200 and len(placed3) == 1
            and placed3[0].get("management_contract_id") == second_c,
            f"{s} {b}")

    # ---- G3 idempotency -------------------------------------------
    s, b = place(manager, [target(lease_id)])
    h.check("FIXT-G3 re-run is an ALREADY_PLACED no-op",
            s == 200 and b.get("placed") == 0
            and b.get("skipped") == 1
            and b.get("skip_reasons", {}).get("ALREADY_PLACED") == 1
            and lease_id in (b.get("skipped_targets", {})
                             .get("ALREADY_PLACED") or [])
            and dep_count(lease_id) == 1,
            f"{s} {b}")

    # ---- G4 fail-closed forms (write-zero each) -------------------
    lease_mm, _um, _cm = run010_lease()
    u_nc = fresh_unit()
    lease_nc = clone_lease(u_nc)
    ghost = 99999999

    def expect_skip(name, tgt, reason):
        before = dep_count()
        s, b = place(manager, [tgt])
        ok = (s == 200 and b.get("placed") == 0
              and b.get("skip_reasons", {}).get(reason) == 1
              and tgt["lease_id"] in (b.get("skipped_targets", {})
                                      .get(reason) or [])
              and dep_count() == before)
        h.check(name, ok, f"{s} {b}")

    expect_skip("FIXT-G4 TARGET_NOT_FOUND skips with zero writes",
                target(ghost), "TARGET_NOT_FOUND")
    expect_skip("FIXT-G4 NO_COVERAGE_CONTRACT (no coverage row) "
                "skips with zero writes",
                target(lease_nc), "NO_COVERAGE_CONTRACT")
    expect_skip("FIXT-G4 AMOUNT_MISMATCH on RUN-010 premise "
                "(closed-set order preserved after derivation)",
                target(lease_mm, agreed=70000, received=70000),
                "AMOUNT_MISMATCH")
    expect_skip("FIXT-G4 CUSTODIAN_OUT_OF_DOMAIN skips",
                target(lease_mm, custodian="BOGUS"),
                "CUSTODIAN_OUT_OF_DOMAIN")
    expect_skip("FIXT-G4 COMPANY_CUSTODY_OUT_OF_SCOPE skips (S-2)",
                target(lease_mm, custodian="COMPANY"),
                "COMPANY_CUSTODY_OUT_OF_SCOPE")
    reasons = audit_reasons()
    h.check("FIXT-G4 audit records every skip reason and target id",
            all(r in reasons for r in (
                "TARGET_NOT_FOUND", "AMOUNT_MISMATCH",
                "CUSTODIAN_OUT_OF_DOMAIN", "NO_COVERAGE_CONTRACT",
                "COMPANY_CUSTODY_OUT_OF_SCOPE"))
            and str(ghost) in reasons and str(lease_nc) in reasons,
            f"audit={reasons[:400]}")

    # ---- G5 settlement generation becomes possible -----------------
    s, b = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": dep_id, "idempotency_key": rk("settle")})
    settle_custodian = ""
    if s == 201:
        settle_custodian = h.sql(
            "SELECT custodian_type FROM deposit_settlements "
            f"WHERE tenant_id=1 AND id={b.get('id')}")
    h.check("FIXT-G5 deposit settlement generates on the placed "
            "row and carries custodian_type=OWNER",
            s == 201 and settle_custodian == "OWNER", f"{s} {b}")

    # ---- G6 fund neutrality ----------------------------------------
    fle1, ofs1, comp1, total1 = fund_state()
    total1_n, total1_sum = (int(x) for x in total1.split(":"))
    h.check("FIXT-G6 fund ledger / opening segments untouched and "
            "company-held deposit set unchanged",
            (fle1, ofs1, comp1) == (fle0, ofs0, comp0),
            f"before={(fle0, ofs0, comp0)} after={(fle1, ofs1, comp1)}")
    h.check("FIXT-G6 total deposit change is exactly the placed "
            "OWNER rows (+3 / +240000)",
            total1_n - total0_n == 3
            and total1_sum - total0_sum == 240000,
            f"before={total0} after={total1}")

    # ---- G7 existing rows untouched --------------------------------
    now_snap = h.sql(
        "SELECT GROUP_CONCAT(CONCAT_WS('|', id, lease_id, "
        "management_contract_id, custodian_type, agreed_amount, "
        "received_amount, refunded_amount, transferred_amount, "
        "status, IFNULL(custodian_party_id,'~'), "
        "IFNULL(applied_amount,'~'), "
        "IFNULL(migration_batch_id,'~'), created_by, updated_by, "
        "version) ORDER BY id SEPARATOR ';') FROM deposits "
        f"WHERE tenant_id=1 AND id<={base_max_id}")
    h.check("FIXT-G7 all pre-existing deposits rows byte-identical",
            base_snap == now_snap, "snapshot mismatch")
    h.check("FIXT-G7 exactly three rows were added overall",
            dep_count() == total0_n + 3, f"total={dep_count()}")

    # ---- G8 authorization -------------------------------------------
    s1, _b1 = place(anon, [target(lease_mm)])
    s2, _b2 = place(nonstaff_client(), [target(lease_mm)])
    h.check("FIXT-G8 unauthenticated and non-staff calls rejected",
            s1 in (401, 403) and s2 == 403, f"anon={s1} guest={s2}")

print(f"SUMMARY mode={MODE} PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")
if h.FAILURES:
    print("FAILURES:", h.FAILURES)
    sys.exit(1)
