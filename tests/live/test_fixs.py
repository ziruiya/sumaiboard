"""FIX-S live suite (F-X4-02): opening-deposit maintenance placement
endpoint POST /api/rental/maintenance/place-opening-deposit
(WS-S1) and its fail-closed / idempotency / neutrality behaviour.

Contract: FIXS-CONTRACT-20261219 (verdict PASS_WITH_FILING, fixed
forms S-1..S-4 = option A):
  S-1 endpoint in rental.py, audit action
      rental.maintenance.opening_deposit_placed, placement_path
      "FIX-S maintenance placement";
  S-2 custodian scope OWNER / OTHER only, COMPANY is skipped as
      COMPANY_CUSTODY_OUT_OF_SCOPE;
  S-3 payload names lease_id + custodian_type + agreed_amount +
      received_amount only; management_contract_id and
      custodian_party_id are derived from product facts;
  S-4 migration_batch_id is NULL.
No coverage-contract deposit_custodian consistency check is applied
(the predicate that excluded the row at opening must not re-block
its complement).

Modes (env FIXS_MODE):
  red   -- FIXS-R1..R2 on baseline a4006d6c: the endpoint does not
           exist (404) and, with no deposits row for the target
           lease, deposit-settlement generation cannot start
           (the GA-09b blocking shape).
  green -- FIXS-G1..G7 on the candidate (default).

Premise form: the target lease is created WITHOUT a deposits row
(the row is never inserted for it -- the isolated-stack analogue of
the opening import excluding the row; no placed row is DELETEd to
manufacture the premise).
"""
import os
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

G105 = "/api/rental/g105"
EP = "/api/rental/maintenance/place-opening-deposit"
MODE = os.environ.get("FIXS_MODE", "green")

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


def rk(tag):
    return f"FIXS-{tag}-{uuid.uuid4().hex[:10]}"


def new_lease(managed=True, deposit=80000):
    """Clone the seed lease onto a fresh unit; optionally assign the
    unit to the seed management contract (coverage). The clone has
    NO deposits row (premise form, see module docstring)."""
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
        "application_id": "NULL", "status": "'OCCUPIED'",
        "start_date": "'2026-11-01'",
        "scheduled_end_date": "NULL",
        "actual_move_out_date": "NULL", "actual_move_in_date": "NULL",
        "deposit_amount": str(deposit),
    }, f"lease_code='{code}'")
    return lid, new_unit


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
        "SELECT GROUP_CONCAT(reason SEPARATOR '\n') FROM audit_events "
        "WHERE action='rental.maintenance.opening_deposit_placed'")


def nonstaff_client():
    """A logged-in actor whose role (owner) is outside the staff
    set, built with the harness ex02_client session pattern."""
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
    token = "fixs-nonstaff-" + uuid.uuid4().hex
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
    lease_id, _unit = new_lease()
    s, b = place(manager, [target(lease_id)])
    # Contract section 7 red (i) names 404; the baseline actually
    # answers 405 (the SPA fallback route matches the path shape
    # with GET only). The substance -- the endpoint does not exist
    # and nothing is placed -- is asserted here; the 404-vs-405
    # literal discrepancy is raised as a ruling item in the
    # construction report, not silently rewritten.
    h.check("FIXS-R1 endpoint does not exist on baseline "
            "(404 expected; 405 via SPA fallback accepted as "
            "non-existence proof, ruling item raised)",
            s in (404, 405) and dep_count(lease_id) == 0,
            f"{s} {b}")
    n = dep_count(lease_id)
    h.check("FIXS-R2 premise: target lease has no deposits row",
            n == 0, f"count={n}")
    s, b = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": 99999999, "idempotency_key": rk("settle")})
    h.check("FIXS-R2 settlement generation cannot start without "
            "a deposits row (GA-09b blocking shape)",
            s != 201, f"{s} {b}")
else:
    # ---- G6/G4 baselines (before any placement) -------------------
    fle0, ofs0, comp0, total0 = fund_state()
    total0_n, total0_sum = (int(x) for x in total0.split(":"))

    lease_id, unit_id = new_lease()
    owner_party = int(h.sql(
        f"SELECT owner_party_id FROM units WHERE tenant_id=1 "
        f"AND id={unit_id}"))
    others_before = deposits_snapshot(exclude_lease=lease_id)

    # ---- G1 positive placement + row form -------------------------
    s, b = place(manager, [target(lease_id)])
    placed = b.get("placed_deposits") or []
    h.check("FIXS-G1 placement succeeds with breakdown response",
            s == 200 and b.get("examined") == 1
            and b.get("placed") == 1 and b.get("skipped") == 0
            and b.get("placement_path") == "FIX-S maintenance placement"
            and len(placed) == 1
            and placed[0].get("lease_id") == lease_id
            and placed[0].get("management_contract_id") == SEED_CONTRACT,
            f"{s} {b}")
    dep_id = placed[0]["deposit_id"] if placed else -1
    row = h.sql(
        "SELECT CONCAT_WS('|', lease_id, management_contract_id, "
        "custodian_type, agreed_amount, received_amount, "
        "refunded_amount, transferred_amount, status, "
        "IFNULL(custodian_party_id,'~'), applied_amount, "
        "IFNULL(migration_batch_id,'~')) FROM deposits "
        f"WHERE tenant_id=1 AND id={dep_id}")
    expect = (f"{lease_id}|{SEED_CONTRACT}|OWNER|80000|80000|0|0|"
              f"HELD|{owner_party}|0|~")
    h.check("FIXS-G1 placed row matches the opening form in every "
            "field (S-3 derivation, S-4 NULL batch)",
            row == expect, f"row={row} expect={expect}")
    reasons = audit_reasons()
    h.check("FIXS-G1 audit records placed id, path and actor "
            "(string assert on the audit note)",
            "FIX-S maintenance placement" in reasons
            and f"'deposit_id': {dep_id}" in reasons
            and "placed=1" in reasons,
            f"audit={reasons[:300]}")

    # ---- G2 idempotency -------------------------------------------
    s, b = place(manager, [target(lease_id)])
    h.check("FIXS-G2 re-run is an ALREADY_PLACED no-op",
            s == 200 and b.get("placed") == 0
            and b.get("skipped") == 1
            and b.get("skip_reasons", {}).get("ALREADY_PLACED") == 1
            and lease_id in (b.get("skipped_targets", {})
                             .get("ALREADY_PLACED") or [])
            and dep_count(lease_id) == 1,
            f"{s} {b}")

    # ---- G3 fail-closed forms (write-zero each) -------------------
    lease2, _u2 = new_lease()
    lease3, _u3 = new_lease(managed=False)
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

    expect_skip("FIXS-G3 TARGET_NOT_FOUND skips with zero writes",
                target(ghost), "TARGET_NOT_FOUND")
    expect_skip("FIXS-G3 AMOUNT_MISMATCH (agreed != lease amount)",
                target(lease2, agreed=70000, received=70000),
                "AMOUNT_MISMATCH")
    expect_skip("FIXS-G3 AMOUNT_MISMATCH (received > agreed)",
                target(lease2, agreed=80000, received=90000),
                "AMOUNT_MISMATCH")
    expect_skip("FIXS-G3 CUSTODIAN_OUT_OF_DOMAIN skips",
                target(lease2, custodian="BOGUS"),
                "CUSTODIAN_OUT_OF_DOMAIN")
    expect_skip("FIXS-G3 NO_COVERAGE_CONTRACT skips",
                target(lease3), "NO_COVERAGE_CONTRACT")
    expect_skip("FIXS-G3 COMPANY_CUSTODY_OUT_OF_SCOPE skips (S-2)",
                target(lease2, custodian="COMPANY"),
                "COMPANY_CUSTODY_OUT_OF_SCOPE")
    reasons = audit_reasons()
    h.check("FIXS-G3 audit records every skip reason and target id",
            all(r in reasons for r in (
                "TARGET_NOT_FOUND", "AMOUNT_MISMATCH",
                "CUSTODIAN_OUT_OF_DOMAIN", "NO_COVERAGE_CONTRACT",
                "COMPANY_CUSTODY_OUT_OF_SCOPE"))
            and str(ghost) in reasons and str(lease3) in reasons,
            f"audit={reasons[:400]}")

    # ---- G4 existing rows untouched --------------------------------
    others_after = deposits_snapshot(exclude_lease=lease_id)
    h.check("FIXS-G4 all pre-existing deposits rows byte-identical",
            others_before == others_after,
            "snapshot mismatch")
    h.check("FIXS-G4 exactly one row was added overall",
            dep_count() == int(h.sql(
                "SELECT COUNT(*) FROM deposits WHERE tenant_id=1 "
                f"AND lease_id<>{lease_id}")) + 1,
            "")

    # ---- G5 settlement generation becomes possible -----------------
    s, b = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": dep_id, "idempotency_key": rk("settle")})
    settle_custodian = ""
    if s == 201:
        settle_custodian = h.sql(
            "SELECT custodian_type FROM deposit_settlements "
            f"WHERE tenant_id=1 AND id={b.get('id')}")
    h.check("FIXS-G5 deposit settlement generates on the placed "
            "row and carries custodian_type=OWNER",
            s == 201 and settle_custodian == "OWNER", f"{s} {b}")

    # ---- G6 fund neutrality ----------------------------------------
    fle1, ofs1, comp1, total1 = fund_state()
    total1_n, total1_sum = (int(x) for x in total1.split(":"))
    h.check("FIXS-G6 fund ledger / opening segments untouched and "
            "company-held deposit set unchanged",
            (fle1, ofs1, comp1) == (fle0, ofs0, comp0),
            f"before={(fle0, ofs0, comp0)} after={(fle1, ofs1, comp1)}")
    h.check("FIXS-G6 total deposit change is exactly the placed "
            "OWNER row (+1 / +80000)",
            total1_n - total0_n == 1
            and total1_sum - total0_sum == 80000,
            f"before={total0} after={total1}")

    # ---- G7 authorization -------------------------------------------
    s1, _b1 = place(anon, [target(lease2)])
    s2, _b2 = place(nonstaff_client(), [target(lease2)])
    h.check("FIXS-G7 unauthenticated and non-staff calls rejected",
            s1 in (401, 403) and s2 == 403, f"anon={s1} guest={s2}")

print(f"SUMMARY mode={MODE} PASS={h.PASS_COUNT} FAIL={len(h.FAILURES)}")
if h.FAILURES:
    print("FAILURES:", h.FAILURES)
    sys.exit(1)
