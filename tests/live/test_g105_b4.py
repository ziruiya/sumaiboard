"""G1-05 B4 live suite: lease state-machine additions (PATCH-02-10),
billing boundary generator wiring (PATCH-02-04), usage damages
(PATCH-02-05), statutory renewal + fixed-term (spec 5.4 / 8.2,
PATCH-02-01), renewal fee charges (5.6), management handover
checklists (8.3), lease parties + responsibility snapshots (10,
PATCH-02-03), personal guarantee terms (10), guarantee contract
successors (11), guarantee fee facts + remittance (11, PATCH-03-06),
version hold / reopening (7.5, PATCH-02-07).

Snapshot discipline: unified snapshot structure, with
auto_link_evidence=False stated explicitly -- no evidence is ever
auto-linked by this suite.
"""
import json
import sys
import uuid
from datetime import date

sys.path.insert(0, ".")
import g104harness as h

G105 = "/api/rental/g105"
GC_SCOPE_SQL = "'{\"scope\":\"RENT\"}'"
AUTO_LINK_EVIDENCE = False

h.guard_environment()
manager = h.demo(2)
exec_c = h.guest()
hq, _hq_extra = h.ex02_client()

SEED_LEASE = int(h.sql(
    "SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_UNIT = int(h.sql(
    f"SELECT unit_id FROM leases WHERE id={SEED_LEASE}"))
SEED_CONTRACT = int(h.sql(
    "SELECT management_contract_id FROM management_contract_units "
    f"WHERE tenant_id=1 AND unit_id={SEED_UNIT} "
    "ORDER BY valid_from DESC LIMIT 1"))


def rk(tag):
    return f"B4-{tag}-{uuid.uuid4().hex[:10]}"


def fid_of(tag):
    return h.make_stored_file(tag)[0]


def new_lease(status="OCCUPIED", start="2026-11-01", sched_end=None,
              rent=85000, snapshot=None, version_window=None,
              contract_type=None):
    code = rk("lease")
    # leases are unique per unit: every cloned lease gets a cloned
    # unit, linked to the seed management contract.
    unit_number = rk("unit")
    new_unit = h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{unit_number}'",
    }, f"unit_number='{unit_number}'")
    h.sql(
        "INSERT INTO management_contract_units (tenant_id, "
        "management_contract_id, unit_id, valid_from, valid_to, "
        "created_by, updated_by) VALUES "
        f"(1, {SEED_CONTRACT}, {new_unit}, '2020-01-01', NULL, "
        "2, 2)")
    lid = h.clone_row("leases", SEED_LEASE, {
        "lease_code": f"'{code}'", "unit_id": str(new_unit),
        "application_id": "NULL",
        "status": f"'{status}'",
        "start_date": f"'{start}'",
        "scheduled_end_date": (f"'{sched_end}'" if sched_end
                               else "NULL"),
        "rent_amount": str(rent), "common_fee_amount": "0",
        "actual_move_out_date": "NULL",
        "actual_move_in_date": "NULL",
        **({"contract_type": f"'{contract_type}'"}
           if contract_type else {}),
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
    snap = snapshot or {"period_kind": "DEFINITE",
                        "rent_amount": rent, "common_fee_amount": 0,
                        "proration_rule": "ACTUAL_DAYS_FLOOR"}
    frm, to = version_window or (start, None)
    add_version(lid, frm, to, snap)
    return lid


def add_case(lease_id, scheduled=None, legal_end=None, status="OPEN",
             move_out=None):
    h.sql(
        "INSERT INTO termination_cases (tenant_id, case_id, "
        "subject_type, subject_id, contract_id, case_status, "
        "scheduled_end_date, legal_end_date, actual_move_out_date, "
        "created_by, updated_by, created_actor_type) VALUES "
        f"(1, 0, 'LEASE', {lease_id}, {SEED_CONTRACT}, '{status}', "
        f"{f"'{scheduled}'" if scheduled else 'NULL'}, "
        f"{f"'{legal_end}'" if legal_end else 'NULL'}, "
        f"{f"'{move_out}'" if move_out else 'NULL'}, 2, 2, 'USER')")
    row_id = int(h.sql(
        "SELECT id FROM termination_cases WHERE tenant_id=1 AND "
        f"subject_id={lease_id} ORDER BY id DESC LIMIT 1"))
    h.sql(f"UPDATE termination_cases SET case_id={row_id} "
          f"WHERE id={row_id}")
    if move_out:
        h.sql("UPDATE leases SET actual_move_out_date="
              f"'{move_out}' WHERE id={lease_id}")
    return row_id


def add_version(lease_id, frm, to, snapshot, vnum=1):
    tpl = h.sql(
        "SELECT id FROM lease_terms_versions WHERE tenant_id=1 "
        f"AND contract_id={SEED_LEASE} ORDER BY id LIMIT 1")
    snap = json.dumps(snapshot).replace("'", "\\'")
    vid = h.clone_row("lease_terms_versions", int(tpl), {
        "contract_id": str(lease_id), "terms_version": str(vnum),
        "terms_snapshot": f"'{snap}'", "effective_from": f"'{frm}'",
        "effective_to": (f"'{to}'" if to else "NULL"),
        "version_status": "'EFFECTIVE'", "source": "'INITIAL'",
        "source_amendment_id": "NULL", "supersedes_version_id": "NULL",
    }, f"contract_id={lease_id} AND terms_version={vnum}")
    return vid


def add_event(lease_id, kind, fact_date, payload=None):
    key = rk("ev")
    h.sql(
        "INSERT INTO lifecycle_events (tenant_id, subject_type, "
        "subject_id, event_kind, fact_date, fact_precision, source, "
        "source_ref, request_key, payload, root_event_id, "
        "confirmation_status, recorded_by, recorded_actor_type, "
        "created_by, updated_by, created_actor_type) VALUES (1, "
        f"'LEASE', {lease_id}, '{kind}', '{fact_date}', "
        f"'DATE', 'MANUAL', 'g105-b4:{key}', '{key}', "
        f"'{json.dumps(payload or {})}', 0, 'CONFIRMED', 2, 'USER', "
        "2, 2, 'USER')")
    eid = int(h.sql(
        "SELECT id FROM lifecycle_events WHERE tenant_id=1 AND "
        f"request_key='{key}'"))
    h.sql(f"UPDATE lifecycle_events SET root_event_id={eid} "
          f"WHERE id={eid}")
    return eid


def primary_party(lease_id):
    return int(h.sql(
        "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
        f"AND lease_id={lease_id} AND party_role='LESSEE' "
        "AND is_primary=1 LIMIT 1"))


def generate(client, frm, to):
    """The generator endpoint is per-month (service_month)."""
    status, body = None, None
    year, month = int(frm[:4]), int(frm[5:7])
    end = (int(to[:4]), int(to[5:7]))
    while (year, month) <= end:
        status, body = client.call(
            "POST", "/api/rental/charges/generate",
            {"service_month": f"{year:04d}-{month:02d}"})
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return status, body


def charges_of(lease_id, code=None):
    where = f"lease_id={lease_id}"
    if code:
        where += (f" AND charge_type_id=(SELECT id FROM charge_types "
                  f"WHERE tenant_id=1 AND charge_code='{code}')")
    out = h.sql(
        "SELECT id, service_month, service_from, service_to, amount, "
        "status, debtor_party_id, creditor_party_id, creditor_source, "
        "source_reference FROM rent_charges WHERE tenant_id=1 AND "
        f"{where} ORDER BY service_month, id")
    rows = []
    for line in out.split("\n"):
        if line.strip():
            rows.append(line.split("\t"))
    return rows


# ------------------------------------------------------------- schema
for table in ("personal_guarantee_terms", "guarantee_fee_facts",
              "guarantee_fee_remittance_obligations",
              "collection_detail"):
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    h.check(f"B4-SCHEMA table exists: {table}", n == "1", n)
versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
h.check("B4-SCHEMA migrations registry is {1..35}",
        versions == ",".join(str(i) for i in range(1, 36)), versions)
total_tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    # sc_m05_probe: scratch table of test_g104_schema on shared
    # regression stacks (excluded the same way as in the B1 suite).
    "AND TABLE_NAME<>'sc_m05_probe'")
h.check("B4-SCHEMA table count 259", total_tables == "259",
        total_tables)

# --------------------------------------- 1. state machine additions
draft = new_lease(status="DRAFT")
s, b = manager.call(
    "POST", f"{G105}/leases/{draft}/transitions/draft-cancel",
    {"reason": "申込み取消し"})
h.check("LC-10(b) DRAFT -> CANCELLED is allowed",
        s == 200 and b["status"] == "CANCELLED", f"{s} {b}")
occ = new_lease(status="OCCUPIED")
s, b = manager.call(
    "POST", f"{G105}/leases/{occ}/transitions/draft-cancel",
    {"reason": "誤操作"})
h.check("LC-10(b) OCCUPIED cannot use the draft-cancel edge",
        s == 409, f"{s} {b}")

tp = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
               sched_end="2027-03-31")
add_case(tp, scheduled="2027-03-31")
tp_cancel = add_event(tp, "TERMINATION_CANCELLED", "2026-11-01")
s, b = manager.call(
    "POST", f"{G105}/leases/{tp}/transitions/restore-occupied",
    {"cancelled_event_id": tp_cancel})
h.check("LC-10(c) restore to OCCUPIED passes when all three "
        "revalidations hold", s == 200 and b["status"] == "OCCUPIED"
        and all(b["revalidation"].values()), f"{s} {b}")
n = h.sql(
    "SELECT COUNT(*) FROM audit_events WHERE "
    "action='g105.b4.lease.restore_occupied' AND object_id="
    f"{tp} AND result='SUCCEEDED'")
h.check("LC-10(c) the revalidation result is recorded", n == "1", n)

tp2 = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
                sched_end="2027-03-31")
add_case(tp2, scheduled="2027-03-31", legal_end="2027-02-15")
tp2_cancel = add_event(tp2, "TERMINATION_CANCELLED", "2026-11-01")
s, b = manager.call(
    "POST", f"{G105}/leases/{tp2}/transitions/restore-occupied",
    {"cancelled_event_id": tp2_cancel})
h.check("LC-10(c) restore is refused after the legal end is fixed",
        s == 409, f"{s} {b}")

tp3 = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
                sched_end="2027-03-31")
add_case(tp3, scheduled="2027-03-31")
manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "LEASE", "subject_id": tp3,
    "topic": "TERMINATION_EFFECT"})
tp3_cancel = add_event(tp3, "TERMINATION_CANCELLED", "2026-11-01")
s, b = manager.call(
    "POST", f"{G105}/leases/{tp3}/transitions/restore-occupied",
    {"cancelled_event_id": tp3_cancel})
h.check("LC-10(c) restore is refused while a termination "
        "determination is still PENDING (revalidation fails)",
        s == 409, f"{s} {b}")
n = h.sql(
    "SELECT COUNT(*) FROM audit_events WHERE "
    "action='g105.b4.lease.restore_occupied' AND object_id="
    f"{tp3} AND result='REJECTED'")
h.check("LC-10(c) a failed revalidation is still recorded",
        n == "1", n)

sg = new_lease(status="SIGNED", start="2027-04-01")
add_case(sg, legal_end="2027-02-15")
s, b = manager.call(
    "POST", f"{G105}/leases/{sg}/transitions/signed-to-ended", {})
h.check("LC-10(d) SIGNED -> ENDED requires no-possession evidence",
        s in (400, 409, 422), f"{s} {b}")
sg_fid = fid_of("b4-nopossession")
s, b = manager.call(
    "POST", f"{G105}/leases/{sg}/transitions/signed-to-ended",
    {"possession_state": "KEY_NEVER_DELIVERED",
     "possession_evidence_ref": f"stored_file:{sg_fid}"})
h.check("LC-10(d) SIGNED -> ENDED with legal end fixed + evidence; "
        "funds disposition stays on separate entrypoints",
        s == 200 and b["status"] == "ENDED"
        and b["fund_disposition"]["open_obligations_case_id"]
        is not None, f"{s} {b}")

old = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
                sched_end="2027-02-15")
add_case(old, scheduled="2027-02-15", legal_end="2027-02-15")
new = new_lease(status="SIGNED", start="2027-02-15")
ho_fid = fid_of("b4-handover")
s, b = manager.call(
    "POST", f"{G105}/leases/{old}/handover-arrangement",
    {"new_lease_id": new, "deposit_path": "RETURN",
     "evidence_ref": f"stored_file:{ho_fid}",
     "effective_date": "2027-02-15"})
h.check("LC-40 lease side: handover arrangement recorded; the "
        "refund obligation is not executable before handover",
        s == 201 and b["arrangement"]["refund_execution_eligible"]
        is False, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/leases/{old}/handover-arrangement",
    {"new_lease_id": new, "deposit_path": "CONVERSION",
     "evidence_ref": f"stored_file:{ho_fid}",
     "effective_date": "2027-02-15"})
h.check("LC-40 lease side: deposit paths (a)/(b) are exclusive "
        "while the refund obligation is unexecuted",
        s == 409, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/recontract-handover",
    {"old_lease_id": old, "new_lease_id": new,
     "effective_date": "2027-02-15"})
h.check("LC-40 lease side: handover completes old ENDED + new "
        "OCCUPIED in one transaction",
        s == 200 and b["old_lease_status"] == "ENDED"
        and b["new_lease_status"] == "OCCUPIED", f"{s} {b}")
n = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE tenant_id=1 AND "
    f"subject_id={old} AND event_kind='RECONTRACT_HANDOVER'")
h.check("LC-40 lease side: RECONTRACT_HANDOVER fact recorded",
        n == "1", n)

old2 = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
                 sched_end="2027-02-15")
add_case(old2, scheduled="2027-02-15", legal_end="2027-02-15")
new2 = new_lease(status="SIGNED", start="2027-03-01")
manager.call(
    "POST", f"{G105}/leases/{old2}/handover-arrangement",
    {"new_lease_id": new2, "deposit_path": "RETURN",
     "evidence_ref": f"stored_file:{ho_fid}",
     "effective_date": "2027-02-15"})
s, b = manager.call(
    "POST", f"{G105}/recontract-handover",
    {"old_lease_id": old2, "new_lease_id": new2,
     "effective_date": "2027-02-15"})
st_old = h.sql(f"SELECT status FROM leases WHERE id={old2}")
st_new = h.sql(f"SELECT status FROM leases WHERE id={new2}")
h.check("LC-40 lease side: coverage mismatch rolls the whole "
        "handover back", s == 409 and st_old == "TERMINATION_PENDING"
        and st_new == "SIGNED", f"{s} {st_old} {st_new}")

# --------------------------------- 2. billing boundary (PATCH-02-04)
bl = new_lease(status="OCCUPIED", start="2026-11-01")
add_case(bl, scheduled="2027-02-15")
s, b = generate(manager, "2026-11", "2027-03")
rows = charges_of(bl, "RENT")
months = sorted({r[1][:7] for r in rows})
h.check("LC-42 gen: months fully before the candidate date are "
        "generated", months == ["2026-11", "2026-12", "2027-01"],
        f"{s} {months}")
h.sql("UPDATE termination_cases SET legal_end_date='2027-02-15' "
      f"WHERE subject_type='LEASE' AND subject_id={bl}")
s, b = generate(manager, "2026-11", "2027-03")
rows = charges_of(bl, "RENT")
feb = [r for r in rows if r[1][:7] == "2027-02"]
mar = [r for r in rows if r[1][:7] == "2027-03"]
expected_feb = 85000 * 15 // 28
h.check("LC-42 gen: after determination the boundary month is "
        "generated up to legal_end_date only",
        len(feb) == 1 and feb[0][3] == "2027-02-15"
        and int(feb[0][4]) == expected_feb and not mar,
        f"{feb} {mar} expected {expected_feb}")
h.check("LC-42 gen: generated charges carry the responsibility "
        "snapshot (PATCH-02-03)",
        feb and feb[0][6] == str(primary_party(bl))
        and feb[0][8] == "ORIGINAL_LANDLORD", f"{feb}")

rj = new_lease(status="OCCUPIED", start="2026-11-01",
               sched_end="2027-03-31")
s, rj_det = manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "LEASE", "subject_id": rj,
    "topic": "TERMINATION_EFFECT",
    "effective_date": "2027-02-15"})
det_id = rj_det["determination_id"]
s, b = generate(manager, "2026-11", "2027-03")
months = sorted({r[1][:7] for r in charges_of(rj, "RENT")})
h.check("LC-42 gen: a PENDING termination-effect determination "
        "holds generation past the candidate date",
        months == ["2026-11", "2026-12", "2027-01"], f"{months}")
h.sql("UPDATE legal_determinations SET determination_status="
      f"'REJECTED' WHERE determination_id={det_id}")
s, b = generate(manager, "2026-11", "2027-03")
months = sorted({r[1][:7] for r in charges_of(rj, "RENT")})
h.check("LC-42 gen: rejection restores the full generation range",
        months == ["2026-11", "2026-12", "2027-01", "2027-02",
                   "2027-03"], f"{months}")

# --------------------------------- 3. usage damages (PATCH-02-05)
dm = new_lease(status="OCCUPIED", start="2025-04-01")
add_case(dm, legal_end="2027-02-15", move_out="2027-02-28")
s, b = manager.call("POST", f"{G105}/leases/{dm}/usage-damages",
                    {"move_out_date": "2027-02-28"})
h.check("LC-42 damages: a basis is mandatory", s == 422, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/leases/{dm}/usage-damages",
                    {"move_out_date": "2027-02-28",
                     "basis_kind": "CLAUSE",
                     "basis_ref": "clause:12-3",
                     "monthly_amount": 85000,
                     "proration_basis": "ACTUAL_DAYS",
                     "due_date": "2027-03-25"})
rows = charges_of(dm, "USAGE_DAMAGES")
expected_dmg = 85000 * 13 // 28
h.check("LC-42 damages: (2027-02-15, 2027-02-28] at the basis "
        "monthly rent, separate USAGE_DAMAGES item",
        s == 201 and len(rows) == 1 and rows[0][2] == "2027-02-16"
        and rows[0][3] == "2027-02-28"
        and int(rows[0][4]) == expected_dmg,
        f"{s} {rows} expected {expected_dmg}")
s, b = generate(manager, "2027-02", "2027-02")
rows = charges_of(dm, "USAGE_DAMAGES")
h.check("LC-42 damages: the generator never creates USAGE_DAMAGES",
        len(rows) == 1, f"{rows}")

dm2 = new_lease(status="OCCUPIED", start="2025-04-01")
add_case(dm2, legal_end="2027-02-15", move_out="2027-02-28")
h.sql(
    "INSERT INTO rent_charges (tenant_id, lease_id, charge_type_id, "
    "charge_code, management_contract_id, amount, service_month, "
    "service_from, service_to, due_date, tax_category, tax_amount, "
    "beneficiary_snapshot, source_type, source_reference, "
    "status, created_by, updated_by) VALUES "
    "(1, " + str(dm2) + ", (SELECT id FROM charge_types WHERE "
    "tenant_id=1 AND charge_code='RENT'), 'RENT', """
    f"{SEED_CONTRACT}, 85000, '2027-02-01', """
    "'2027-02-01', '2027-02-28', '2027-01-25', 'EXEMPT', 0, "
    "'{\"beneficiary_type\":\"OWNER\"}', "
    "'MANUAL_FIXTURE', 'fixture:dm2-rent', "
    "'UNPAID', 2, 2)")
s, b = manager.call("POST", f"{G105}/leases/{dm2}/usage-damages",
                    {"move_out_date": "2027-02-28",
                     "basis_kind": "CLAUSE",
                     "basis_ref": "clause:12-3",
                     "monthly_amount": 85000,
                     "proration_basis": "ACTUAL_DAYS",
                     "due_date": "2027-03-25"})
h.check("LC-42 damages: overlap with an uncorrected RENT period "
        "past legal_end is refused (generator-level mutual exclusion)",
        s == 409, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/leases/{dm2}/usage-damages",
                    {"move_out_date": "2027-02-28",
                     "basis_kind": "CLAUSE",
                     "basis_ref": "clause:12-3",
                     "due_date": "2027-03-25"})
h.check("LC-42 damages: no daily basis and no manual amount is a "
        "manual-decision case, not an automatic amount",
        s == 422, f"{s} {b}")

# --------------------------- 4. statutory renewal (PATCH-02-01)
sr = new_lease(status="OCCUPIED", start="2025-04-01",
               sched_end="2027-03-31",
               version_window=("2025-04-01", None))
s, det = manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "LEASE", "subject_id": sr,
    "topic": "STATUTORY_RENEWAL"})
det_row = det["id"]
sr_fid = fid_of("b4-sr-notice")
s, b = manager.call(
    "POST", f"{G105}/legal-determinations/{det_row}/notices",
    {"party_side": "TENANT", "notice_kind": "CONTINUED_USE",
     "arrival_date": "2026-05-01", "basis_kind": "ARTICLE26",
     "arrival_evidence_ref": f"stored_file:{sr_fid}"})
h.check("LC-34: tenant-side notice recorded separately",
        s == 201 and b["notice"]["statutory_window"]["within"]
        is True, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/legal-determinations/{det_row}/notices",
    {"party_side": "LANDLORD", "notice_kind": "REFUSAL",
     "arrival_date": "2026-06-01", "basis_kind": "ARTICLE26",
     "arrival_evidence_ref": f"stored_file:{sr_fid}"})
h.check("LC-34: landlord-side notice recorded separately; the "
        "Art.26 window is evaluated for both sides",
        s == 201 and len(b["notices"]) == 2
        and b["notice"]["statutory_window"]["within"] is True,
        f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/legal-determinations/{det_row}"
    "/confirm-statutory-renewal", {"effective_date": "2027-04-01"})
h.check("LC-35: confirmation is refused before all branches "
        "(i)-(vi) are confirmed", s == 409, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/legal-determinations/{det_row}/branch-checks",
    {"branch_checks": {k: {"confirmed": True}
                       for k in ("i", "ii", "iii", "iv", "v", "vi")}})
h.check("LC-35: branch checks (i)-(vi) recorded",
        s == 200 and b["all_confirmed"] is True, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/legal-determinations/{det_row}"
    "/confirm-statutory-renewal", {"effective_date": "2027-04-01"})
h.check("LC-35: with all branches confirmed the determination is "
        "confirmed", s == 200
        and b["status"] == "CONFIRMED_EFFECTIVE", f"{s} {b}")
n = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE tenant_id=1 AND "
    f"subject_id={sr} AND "
    "event_kind='STATUTORY_RENEWAL_DETERMINED'")
h.check("LC-35: STATUTORY_RENEWAL_DETERMINED fires only at "
        "confirmation", n == "1", n)
s, ver = manager.call(
    "POST", f"{G105}/leases/{sr}/statutory-renewal-version",
    {"determination_id": det_row})
h.check("LC-36: statutory renewal version via the dedicated entry "
        "(source STATUTORY_RENEWAL, INDEFINITE, no amendment)",
        s == 201 and ver["source_kind"] == "STATUTORY_RENEWAL"
        and ver["source_amendment_id"] is None
        and json.loads(ver["terms_snapshot"])["period_kind"]
        == "INDEFINITE"
        and ver["effective_from"] == "2027-04-01", f"{s} {ver}")
prev_to = h.sql(
    "SELECT effective_to FROM lease_terms_versions WHERE "
    f"contract_id={sr} AND terms_version=1")
h.check("LC-36: predecessor interval is atomically truncated at "
        "the renewal start", prev_to == "2027-04-01", prev_to)
s, ver2 = manager.call(
    "POST", f"{G105}/leases/{sr}/statutory-renewal-version",
    {"determination_id": det_row})
h.check("LC-36: the dedicated entry is idempotent on the "
        "determination row id",
        ver2["id"] == ver["id"]
        and ver2.get("idempotent_replay") is True, f"{s} {ver2}")
n = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE tenant_id=1 AND "
    f"subject_id={sr} AND event_kind='CONCLUSION_RENEWAL'")
fee_n = h.sql(
    "SELECT COUNT(*) FROM rent_charges WHERE tenant_id=1 AND "
    f"lease_id={sr} AND source_type='RENEWAL_FEE'")
h.check("LC-36: statutory renewal creates no CONCLUSION_RENEWAL "
        "and no renewal fee", n == "0" and fee_n == "0",
        f"{n} {fee_n}")

sr2 = new_lease(status="OCCUPIED", start="2025-04-01",
                sched_end="2027-03-31")
s, det2 = manager.call("POST", f"{G105}/legal-determinations", {
    "subject_type": "LEASE", "subject_id": sr2,
    "topic": "STATUTORY_RENEWAL"})
manager.call(
    "POST", f"{G105}/legal-determinations/{det2['id']}/branch-checks",
    {"branch_checks": {"i": {"confirmed": True},
                       "ii": {"confirmed": True},
                       "iii": {"confirmed": False},
                       "iv": {"confirmed": True},
                       "v": {"confirmed": True},
                       "vi": {"confirmed": True}}})
s, b = manager.call(
    "POST", f"{G105}/legal-determinations/{det2['id']}"
    "/confirm-statutory-renewal", {"effective_date": "2027-04-01"})
h.check("LC-35: one unconfirmed branch blocks the determination",
        s == 409, f"{s} {b}")

# --------------------------- 5. renewal agreement + fee (spec 5.6)
ra = new_lease(status="OCCUPIED", start="2025-04-01",
               sched_end="2027-03-31",
               snapshot={"period_kind": "DEFINITE",
                         "rent_amount": 85000, "common_fee_amount": 0,
                         "proration_rule": "ACTUAL_DAYS_FLOOR",
                         "renewal_fee": {"basis": "ONE_MONTH_RENT"}})
ra_fid = fid_of("b4-renewal-agreement")
s, b = manager.call("POST", f"{G105}/leases/{ra}/renewal-agreement",
                    {"agreement_evidence_ref":
                     f"stored_file:{ra_fid}",
                     "agreement_date": "2027-02-01",
                     "new_term_start": "2027-04-01",
                     "new_terms_snapshot": {
                         "period_kind": "DEFINITE",
                         "rent_amount": 85000, "common_fee_amount": 0,
                         "proration_rule": "ACTUAL_DAYS_FLOOR",
                         "renewal_fee": {"basis": "ONE_MONTH_RENT"}},
                     "renewal_fee": {"amount": 85000,
                                     "due_date": "2027-03-25"}})
h.check("LC-38: renewal agreement registers the amendment, the "
        "new version and the asynchronous fee task",
        s == 201 and b["renewal_fee_task"] is not None
        and b["renewal_fee_task"]["status"] == "PENDING",
        f"{s} {b}")
task_id = b["renewal_fee_task"]["id"]
n = h.sql(
    "SELECT COUNT(*) FROM lease_amendments WHERE tenant_id=1 AND "
    f"contract_id={ra} AND approval_status='CONFIRMED'")
h.check("LC-38: lease_amendments row written (spec 4 pattern)",
        n == "1", n)
s, b = manager.call(
    "POST", f"{G105}/renewal-fee-tasks/{task_id}/run", {})
fee_rows = h.sql(
    "SELECT amount, source_reference FROM rent_charges WHERE "
    "tenant_id=1 AND "
    f"lease_id={ra} AND source_type='RENEWAL_FEE'")
h.check("LC-38: renewal fee charge 85000 generated with the "
        "idempotency key renewal-fee:{lease}:{new_term_start}",
        s == 200 and fee_rows == f"85000\trenewal-fee:{ra}:2027-04-01",
        f"{s} {fee_rows}")
s, b = manager.call(
    "POST", f"{G105}/renewal-fee-tasks/{task_id}/run", {})
fee_n = h.sql(
    "SELECT COUNT(*) FROM rent_charges WHERE tenant_id=1 AND "
    f"lease_id={ra} AND source_type='RENEWAL_FEE'")
h.check("LC-38: fee generation is idempotent", fee_n == "1", fee_n)
s, b = manager.call("POST", f"{G105}/leases/{ra}/renewal-agreement",
                    {"agreement_evidence_ref": "receipt:not-a-file",
                     "agreement_date": "2027-02-01",
                     "new_term_start": "2027-04-01",
                     "new_terms_snapshot": {"period_kind": "DEFINITE"},
                     "renewal_fee": {"amount": 85000,
                                     "due_date": "2027-03-25"}})
h.check("LC-38: the agreement path requires FILE_ID agreement "
        "evidence (agreement fact first)", s == 422, f"{s} {b}")

# --------------------------- 6. fixed-term leases (spec 8.2)
ft = new_lease(status="OCCUPIED", start="2025-04-01",
               sched_end="2027-03-31", contract_type="FIXED_TERM")
s, b = manager.call("GET", f"{G105}/leases/{ft}")
h.check("LC-37: without establishment evidence the lease view "
        "shows unconfirmed", s == 200
        and b["fixed_term_establishment_unconfirmed"] is True
        and "未確認" in b["fixed_term_display"], f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/leases/{ft}/fixed-term-validity",
    {"confirmed": False})
h.check("LC-37: an unconfirmed recording keeps the display "
        "unconfirmed", s == 201
        and b["establishment_confirmed"] is False
        and "未確認" in b["display"], f"{s} {b}")
ft_fid = fid_of("b4-fixed-term")
s, b = manager.call(
    "POST", f"{G105}/leases/{ft}/fixed-term-validity",
    {"written_contract_evidence_ref": f"stored_file:{ft_fid}",
     "prior_explanation_evidence_ref": f"stored_file:{ft_fid}",
     "confirmed": True})
h.check("LC-37: with both evidences and confirmation the "
        "establishment is confirmed",
        s == 201 and b["establishment_confirmed"] is True,
        f"{s} {b}")
s, b = manager.call("POST", f"{G105}/leases/{ft}/landlord-notices",
                    {"notice_kind": "NON_RENEWAL",
                     "arrival_date": "2026-05-01",
                     "basis_kind": "ARTICLE26"})
h.check("LC-37: a landlord notice only creates a PENDING "
        "determination through the hard gate (no direct effect)",
        s == 201
        and b["evaluation"]["termination_effective_created"] is False
        and b["determination_status"] == "PENDING"
        and b["evaluation"]["notice_obligation"] is True
        and b["evaluation"]["late_notice"] is False, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/leases/{ft}/landlord-notices",
                    {"notice_kind": "NON_RENEWAL",
                     "arrival_date": "2026-12-01",
                     "basis_kind": "ARTICLE26"})
h.check("LC-37: a late notice is kept separately (late flag + "
        "separate confirmation), never silently effective",
        s == 201 and b["evaluation"]["late_notice"] is True
        and b["evaluation"]["legal_effect"].startswith(
            "SEPARATE_CONFIRMATION_REQUIRED"), f"{s} {b}")
short = new_lease(status="OCCUPIED", start="2026-04-01",
                  sched_end="2026-12-31", contract_type="FIXED_TERM")
s, b = manager.call(
    "POST", f"{G105}/leases/{short}/landlord-notices",
    {"notice_kind": "NON_RENEWAL", "arrival_date": "2026-06-01",
     "basis_kind": "ARTICLE26"})
h.check("LC-37: under one year there is no notice obligation",
        s == 201 and b["evaluation"]["notice_obligation"] is False,
        f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/leases/{ft}/statutory-mid-term-termination",
    {"reason_category": "STATUTORY", "floor_area_sqm": 80,
     "use": "RESIDENTIAL", "notice_date": "2027-01-10"})
h.check("LC-37: statutory mid-term termination is recorded "
        "(eligible under 200 sqm residential)",
        s == 201 and b["statutory_route_eligible"] is True
        and b["recorded"] is True, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/leases/{ft}/statutory-mid-term-termination",
    {"reason_category": "STATUTORY", "floor_area_sqm": 250,
     "use": "RESIDENTIAL", "notice_date": "2027-01-10"})
h.check("LC-37: an ineligible mid-term notice is still recorded, "
        "not refused", s == 201
        and b["statutory_route_eligible"] is False
        and b["recorded"] is True, f"{s} {b}")

# --------------------------- 7. management handover checklist (8.3)
s, b = manager.call(
    "POST", f"{G105}/management-contracts/{SEED_CONTRACT}"
    "/handover-checklists",
    {"responsibility_cutoff_at": "2027-03-31T00:00:00",
     "evidence_locations": ["鍵1", "メーター電気 12345"]})
h.check("LC-54: handover checklist v1 recorded; obligations do not "
        "transfer automatically",
        s == 201 and b["checklist"]["version"] == 1
        and b["checklist"]["obligations_auto_transferred"] is False,
        f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/management-contracts/{SEED_CONTRACT}"
    "/handover-checklists",
    {"responsibility_cutoff_at": "2027-03-31T00:00:00",
     "evidence_locations": ["鍵1", "鍵2"]})
h.check("LC-54: the checklist is versioned", s == 201
        and b["checklist"]["version"] == 2, f"{s} {b}")
s, b = manager.call(
    "GET", f"{G105}/management-contracts/{SEED_CONTRACT}"
    "/handover-checklists")
h.check("LC-54: checklist history is readable",
        s == 200 and len(b["checklists"]) >= 2, f"{s} {b}")

# --------------------------- 8. parties + snapshots (spec 10)
pt = new_lease(status="OCCUPIED", start="2025-04-01")
g1 = h.clone_party("b4g1")
g2 = h.clone_party("b4g2")
s, b = manager.call("POST", f"{G105}/leases/{pt}/parties",
                    {"party_id": g1, "party_role": "GUARANTOR",
                     "valid_from": "2025-06-01"})
h.check("LC-21: a guarantor party row is registered",
        s == 201, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/leases/{pt}/parties",
                    {"party_id": g2, "party_role": "GUARANTOR",
                     "valid_from": "2025-04-01"})
h.check("LC-21: a second guarantor party row is registered",
        s == 201, f"{s} {b}")
s, b = manager.call("GET",
                    f"{G105}/leases/{pt}/parties/first-guarantor")
h.check("LC-21: the first guarantor is the earliest valid_from "
        "row", s == 200 and b["first_guarantor"]["party_id"] == g2,
        f"{s} {b}")
new_primary = h.clone_party("b4np")
s, b = manager.call("POST", f"{G105}/leases/{pt}/parties",
                    {"party_id": new_primary, "party_role": "LESSEE",
                     "is_primary": True, "valid_from": "2025-04-01"})
h.check("LC-21: a second primary lessee without closing the "
        "previous one is refused (parent-row lock + in-transaction "
        "check)", s == 409, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/leases/{pt}/parties",
                    {"party_id": new_primary, "party_role": "LESSEE",
                     "is_primary": True, "valid_from": "2026-01-01",
                     "close_previous_primary": True})
primaries = h.sql(
    "SELECT COUNT(*) FROM lease_parties WHERE tenant_id=1 AND "
    f"lease_id={pt} AND party_role='LESSEE' AND is_primary=1 "
    "AND valid_to IS NULL")
h.check("LC-21: primary succession in one transaction leaves "
        "exactly one current primary",
        s == 201 and primaries == "1", f"{s} {primaries}")
s, b = manager.call(
    "POST", f"{G105}/leases/{pt}/parties/primary-contact",
    {"party_id": g1, "effective_date": "2026-01-01"})
h.check("LC-21: a non-member cannot become the primary contact "
        "(no subject change without a legal fact)",
        s == 409, f"{s} {b}")
np2 = h.clone_party("b4np2")
s, b = manager.call(
    "POST", f"{G105}/leases/{pt}/parties/subject-change",
    {"new_party_id": np2, "effective_date": "2026-06-01"})
h.check("LC-21: subject change without a confirmed legal fact is "
        "refused", s == 409, f"{s} {b}")
succ = add_event(pt, "SUCCESSION", "2026-01-01")
s, b = manager.call(
    "POST", f"{G105}/leases/{pt}/parties/subject-change",
    {"new_party_id": np2, "effective_date": "2026-06-01",
     "basis_event_id": succ})
h.check("LC-21: subject change proceeds through the legal fact",
        s == 200, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/leases/{pt}/parties/reconcile-mirrors",
    {"on_date": "2026-06-01"})
h.check("LC-21: party mirrors reconcile with the party rows",
        s == 200 and b["changed"] is False, f"{s} {b}")

snap_lease = bl  # carries generated charges with snapshots
charge_rows = charges_of(snap_lease, "RENT")
target = [r for r in charge_rows if r[1][:7] == "2027-02"][0]
charge_id = int(target[0])
orig_debtor = target[6]
orig_creditor = target[7]
mgmt_party = h.clone_party("b4mgmt")
s, b = manager.call(
    "POST", f"{G105}/charges/{charge_id}/snapshot-corrections",
    {"basis_fact_ref": "receipt:b4-correction",
     "effective_date": "2027-03-01",
     "new_creditor_party_id": mgmt_party,
     "new_creditor_source": "MANAGEMENT_COMPANY",
     "amount_portion": 30000})
h.check("LC-39: a snapshot correction reference row is appended",
        s == 201 and b["snapshot_unchanged"] is True, f"{s} {b}")
s, b = manager.call(
    "GET", f"{G105}/charges/{charge_id}/responsibility")
h.check("LC-39: the frozen snapshot itself is never rewritten; "
        "corrections accumulate alongside",
        s == 200 and b["snapshot"]["debtor_party_id"]
        == int(orig_debtor)
        and b["snapshot"]["creditor_party_id"] == int(orig_creditor)
        and len(b["corrections"]) == 1
        and b["corrections"][0]["amount_portion"] == 30000,
        f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/charges/{charge_id}/snapshot-corrections",
    {"basis_fact_ref": "receipt:b4-correction2",
     "effective_date": "2027-03-01",
     "new_creditor_party_id": mgmt_party,
     "new_creditor_source": "MANAGEMENT_COMPANY",
     "amount_portion": 999999})
h.check("LC-39: cumulative portions cannot exceed the charge "
        "amount", s == 409, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/charges/{charge_id}/snapshot-corrections",
    {"basis_fact_ref": "receipt:b4-correction3",
     "effective_date": "2027-03-01",
     "new_creditor_party_id": mgmt_party,
     "new_creditor_source": "OWNER_PARTY",
     "amount_portion": 1000})
h.check("LC-39: creditor_source outside the four-value domain is "
        "refused (OWNER_PARTY does not exist)",
        s in (400, 422), f"{s} {b}")

# --------------------------- 9. personal guarantee terms (spec 10)
gt = new_lease(status="OCCUPIED", start="2025-04-01")
gp = h.clone_party("b4gt")
manager.call("POST", f"{G105}/leases/{gt}/parties",
             {"party_id": gp, "party_role": "GUARANTOR",
              "valid_from": "2025-04-01"})
s, b = manager.call("GET",
                    f"{G105}/leases/{gt}/guarantor-effects")
gp_before = [g for g in b["guarantors"] if g["party_id"] == gp][0]
h.check("LC-11: contact registration alone creates no guarantee "
        "effect and no subrogation eligibility",
        s == 200 and gp_before["guarantee_effect"] is False
        and gp_before["subrogation_claim_eligible"] is False,
        f"{s} {b}")
gt_fid = fid_of("b4-pgt")
s, b = manager.call(
    "POST", f"{G105}/personal-guarantee-terms",
    {"lease_id": gt, "guarantor_party_id": gp,
     "limit_amount": 1700000, "valid_from": "2025-04-01",
     "evidence_ref": f"stored_file:{gt_fid}",
     "scope": "賃料・原状回復費用"})
h.check("LC-11: personal guarantee terms registered with a FILE_ID "
        "evidence reference", s == 201
        and b["limit_amount"] == 1700000, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/personal-guarantee-terms",
    {"lease_id": gt, "guarantor_party_id": gp,
     "limit_amount": 1700000, "valid_from": "2026-04-01",
     "evidence_ref": "receipt:not-a-file"})
h.check("LC-11: a non-FILE_ID evidence reference is refused",
        s == 422, f"{s} {b}")
s, b = manager.call("GET",
                    f"{G105}/leases/{gt}/guarantor-effects")
gp_after = [g for g in b["guarantors"] if g["party_id"] == gp][0]
h.check("LC-11: with terms registered the guarantee effect is "
        "visible; subrogation stays a separate legal fact",
        s == 200 and gp_after["guarantee_effect"] is True
        and gp_after["subrogation_claim_eligible"] is False,
        f"{s} {b}")

# --------------------------- 10. guarantee contracts (spec 11)
gl = new_lease(status="OCCUPIED", start="2025-04-01")
guarantor = h.clone_party("b4gc")
h.sql(
    "INSERT INTO guarantee_contracts (tenant_id, lease_id, "
    "guarantor_party_id, coverage_scope, status, start_date, "
    "end_date, created_by, updated_by, created_actor_type) VALUES "
    f"(1, {gl}, {guarantor}, {GC_SCOPE_SQL}, 'ACTIVE', '2026-04-01', "
    "'2027-03-31', 2, 2, 'USER')")
gc_id = int(h.sql(
    "SELECT id FROM guarantee_contracts WHERE tenant_id=1 AND "
    f"lease_id={gl} ORDER BY id LIMIT 1"))
s, b = manager.call("GET",
                    f"{G105}/guarantee-contracts/state?lease_id={gl}")
h.check("LC-E10: guarantee display state ACTIVE while in term",
        s == 200 and b["display_state"] == "ACTIVE", f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/guarantee-contracts/{gc_id}/successor",
    {"start_date": "2027-04-01", "old_end_date": "2027-03-31"})
old_end = h.sql(
    f"SELECT end_date FROM guarantee_contracts WHERE id={gc_id}")
h.check("LC-E10: the successor is a new row; the old row keeps "
        "its true period (never rewritten into the new period)",
        s == 201 and old_end == "2027-03-31"
        and b["successor"]["successor_of_id"] == gc_id
        and b["successor"]["start_date"] == "2027-04-01",
        f"{s} {old_end}")
h.sql(f"UPDATE leases SET status='ENDED' WHERE id={gl}")
st = h.sql(
    f"SELECT status FROM guarantee_contracts WHERE id={gc_id}")
h.check("LC-E10: lease end does not auto-end the guarantee "
        "contract", st == "ACTIVE", st)
# H-1 (G1-07 hygiene batch, T-8/F-HEAD-2): the reminder fixture is
# anchored to the app's FAKETIME business date (2026-11-30, the stack
# compose pin), NOT to the host clock or the MySQL server clock. The
# product window (domain_g105.b4_guarantee_expiring) compares
# end_date against the app-side date.today() under FAKETIME; the old
# fixture mixed host-local date.today() (test host, JST) with MySQL
# CURDATE() (UTC), so across JST/UTC day boundaries the inserted
# end_date drifted out of the app's window and this check failed
# although the product was correct (the LC-E10 three-clock flake).
# Fixed anchor: start 2026-11-10, end 2026-11-30 (= anchor date,
# 20 days after start), inside the <=31-day window on the anchor
# date under every host/MySQL timezone combination.
h.sql(
    "INSERT INTO guarantee_contracts (tenant_id, lease_id, "
    "guarantor_party_id, coverage_scope, status, start_date, "
    "end_date, created_by, updated_by, created_actor_type) VALUES "
    f"(1, {gl}, {guarantor}, {GC_SCOPE_SQL}, 'ACTIVE', '2026-11-10', "
    "'2026-11-30', 2, 2, 'USER')")
s, b = manager.call("GET", f"{G105}/guarantee-contracts/expiring")
h.check("LC-E10: contracts expiring within one month surface as "
        "reminders", s == 200
        and len(b["expiring_within_one_month"]) >= 1, f"{s} {b}")

# --------------------------- 11. guarantee fees + remittance
fl = new_lease(status="OCCUPIED", start="2026-04-01")
lessee_party = primary_party(fl)
h.sql(
    "INSERT INTO guarantee_contracts (tenant_id, lease_id, "
    "guarantor_party_id, coverage_scope, status, start_date, "
    "end_date, created_by, updated_by, created_actor_type) VALUES "
    f"(1, {fl}, {guarantor}, {GC_SCOPE_SQL}, 'ACTIVE', '2026-04-01', "
    "'2027-03-31', 2, 2, 'USER')")
fcontract = int(h.sql(
    "SELECT id FROM guarantee_contracts WHERE tenant_id=1 AND "
    f"lease_id={fl} ORDER BY id DESC LIMIT 1"))
fid = fid_of("b4-fee-evidence")
s, fact = manager.call("POST", f"{G105}/guarantee-fee-facts", {
    "guarantee_contract_id": fcontract, "fee_kind": "INITIAL",
    "amount": 22000, "basis_evidence_ref": f"stored_file:{fid}",
    "fee_notice_ref": "gf-notice-001 ", "period_ref": "2026-04",
    "obligor_party_id": lessee_party})
h.check("LC-E14: fee fact registered; creditor is the guarantee "
        "company, collector is separate; normalized idempotency key",
        s == 201
        and fact["idempotency_key"]
        == "guarantee-fee:GF-NOTICE-001:INITIAL:2026-04"
        and fact["creditor_party_id"] == guarantor, f"{s} {fact}")
fact_id = fact["id"]
s, replay = manager.call("POST", f"{G105}/guarantee-fee-facts", {
    "guarantee_contract_id": fcontract, "fee_kind": "INITIAL",
    "amount": 22000, "basis_evidence_ref": f"stored_file:{fid}",
    "fee_notice_ref": "GF-NOTICE-001", "period_ref": "2026-04",
    "obligor_party_id": lessee_party})
h.check("LC-E14: the same normalized key replays idempotently",
        s == 201 and replay["id"] == fact_id
        and replay["idempotent_replay"] is True, f"{s} {replay}")
s, b = manager.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact_id}/confirm", {})
h.check("LC-E14: fee confirmation is hq-only",
        s == 403, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact_id}/confirm", {})
fee_charge = h.sql(
    "SELECT amount, creditor_source, creditor_party_id FROM "
    "rent_charges WHERE tenant_id=1 AND "
    f"lease_id={fl} AND source_type='GUARANTEE_FEE'")
h.check("LC-E14: on evidence confirmation a GUARANTEE_FEE charge "
        "of 22000 is generated with creditor GUARANTEE_FEE_ORIGINAL",
        s == 200 and fee_charge
        == f"22000\tGUARANTEE_FEE_ORIGINAL\t{guarantor}",
        f"{s} {fee_charge}")
s, b = manager.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact_id}/collections",
    {"amount": 22000, "evidence_ref": f"stored_file:{fid}"})
ob_id = b["obligation_id"]
h.check("LC-E14: collection receipt appends the detail and L "
        "conserves by both methods",
        s == 201 and b["balance"]["L"] == 22000
        and b["balance"]["conservation_agrees"] is True, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/fee-conversion", {"fee_amount": 2000})
h.check("LC-E14: handling-fee conversion reduces L once",
        s == 200 and b["balance"]["L"] == 20000, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/fee-conversion", {"fee_amount": 1000})
h.check("LC-E14: a second conversion for the same fee fact is "
        "refused", s == 409, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions", {"amount": 25000})
h.check("LC-E14: an instruction above the executable balance "
        "max(0, L-H) is refused", s == 409, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions", {"amount": 12000})
h.check("LC-E14: instruction issued within the executable balance",
        s == 201 and b["instruction_status"] == "INSTRUCTED",
        f"{s} {b}")
s, b = exec_c.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/approve", {})
h.check("LC-E14: approval by a different executive", s == 200,
        f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/record-result",
    {"outcome": "OUT_CONFIRMED",
     "bank_evidence_ref": f"stored_file:{fid}"})
h.check("LC-E14: OUT confirmation, detail append and liability "
        "decrease land in one transaction (partial remittance)",
        s == 200 and b["remitted_amount"] == 12000
        and b["balance"]["L"] == 8000, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions", {"amount": 8000})
exec_c.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/approve", {})
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/record-result", {"outcome": "UNKNOWN"})
h.check("LC-E14: UNKNOWN outcome is recorded without resending",
        s == 200 and b["outcome"] == "UNKNOWN", f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions", {"amount": 8000})
h.check("LC-E14: resend is forbidden while UNKNOWN",
        s == 409, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/resolve-unknown",
    {"outcome": "NOT_SENT", "bank_evidence_ref":
     f"stored_file:{fid}"})
h.check("LC-E14: UNKNOWN resolves only on bank evidence",
        s == 200 and b["outcome"] == "NOT_SENT", f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions", {"amount": 8000})
exec_c.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/approve", {})
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/instructions/record-result",
    {"outcome": "OUT_CONFIRMED",
     "bank_evidence_ref": f"stored_file:{fid}"})
s2, bal = manager.call(
    "GET", f"{G105}/guarantee-fee-remittance-obligations/{ob_id}"
    "/balance")
h.check("LC-E14: full remittance drains L to zero, status REMITTED",
        s == 200 and bal["balance"]["L"] == 0
        and bal["obligation"]["status"] == "REMITTED",
        f"{s} {bal}")

# refund path on a second fact
s, fact2 = manager.call("POST", f"{G105}/guarantee-fee-facts", {
    "guarantee_contract_id": fcontract, "fee_kind": "RENEWAL",
    "amount": 5000, "basis_evidence_ref": f"stored_file:{fid}",
    "fee_notice_ref": "GF-NOTICE-002", "period_ref": "2027-04",
    "obligor_party_id": lessee_party})
hq.call("POST",
        f"{G105}/guarantee-fee-facts/{fact2['id']}/confirm", {})
s, b = manager.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact2['id']}/collections",
    {"amount": 5000, "evidence_ref": f"stored_file:{fid}"})
ob2 = b["obligation_id"]
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob2}"
    "/refunds", {"amount": 5000, "basis_ref": "receipt:b4-refund"})
h.check("LC-E14: un-remitted collections return to the obligor "
        "via a RECORD_REF-based reverse entry",
        s == 201 and b["balance"]["L"] == 0, f"{s} {b}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob2}"
    "/refunds", {"amount": 100})
h.check("LC-E14: a refund without a RECORD_REF basis is refused",
        s == 422, f"{s} {b}")

# cancel linkage: fact -> charge correction
s, fact3 = manager.call("POST", f"{G105}/guarantee-fee-facts", {
    "guarantee_contract_id": fcontract, "fee_kind": "RENEWAL",
    "amount": 7000, "basis_evidence_ref": f"stored_file:{fid}",
    "fee_notice_ref": "GF-NOTICE-003", "period_ref": "2027-05",
    "obligor_party_id": lessee_party})
hq.call("POST",
        f"{G105}/guarantee-fee-facts/{fact3['id']}/confirm", {})
charge3 = h.sql(
    "SELECT id FROM rent_charges WHERE tenant_id=1 AND "
    f"lease_id={fl} AND source_reference="
    "'guarantee-fee:GF-NOTICE-003:RENEWAL:2027-05'")
s, b = exec_c.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact3['id']}/cancel",
    {"reason": "通知の取消し"})
st3 = h.sql(f"SELECT status FROM rent_charges WHERE id={charge3}")
h.check("LC-E14: cancelling a fee fact corrects its charge in "
        "lockstep", s == 200 and b["charge_corrected"] is True
        and st3 == "CANCELLED", f"{s} {st3}")

# PATCH-03-08 gate at the remittance entry: block the lease contract
h.sql(
    "INSERT INTO block_registry (tenant_id, block_id, target_type, "
    "target_id, block_reason, is_blocked, set_by, set_at, "
    "created_by, updated_by, created_actor_type) VALUES "
    f"(1, 940001, 'CONTRACT', {SEED_CONTRACT}, 'CORRECTION_PENDING', "
    "1, 2, NOW(6), 2, 2, 'USER') ON DUPLICATE KEY UPDATE "
    "is_blocked=1, block_reason='CORRECTION_PENDING'")
s, fact4 = manager.call("POST", f"{G105}/guarantee-fee-facts", {
    "guarantee_contract_id": fcontract, "fee_kind": "INITIAL",
    "amount": 3000, "basis_evidence_ref": f"stored_file:{fid}",
    "fee_notice_ref": "GF-NOTICE-004", "period_ref": "2027-06",
    "obligor_party_id": lessee_party})
hq.call("POST",
        f"{G105}/guarantee-fee-facts/{fact4['id']}/confirm", {})
s, b = manager.call(
    "POST", f"{G105}/guarantee-fee-facts/{fact4['id']}/collections",
    {"amount": 3000, "evidence_ref": f"stored_file:{fid}"})
ob4 = b["obligation_id"]
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob4}"
    "/instructions", {"amount": 3000})
h.check("LC-E14: PATCH-03-08 -- an active CONTRACT block refuses "
        "the remittance instruction at the real entry point",
        s == 409, f"{s} {b}")
h.sql("UPDATE block_registry SET is_blocked=0 WHERE "
      f"target_type='CONTRACT' AND target_id={SEED_CONTRACT}")
s, b = hq.call(
    "POST", f"{G105}/guarantee-fee-remittance-obligations/{ob4}"
    "/instructions", {"amount": 3000})
h.check("LC-E14: PATCH-03-08 -- once released the instruction "
        "proceeds (gate is a hold, not a ban)",
        s == 201, f"{s} {b}")

# --------------------------- 12. version hold (PATCH-02-07)
vh = new_lease(status="OCCUPIED", start="2025-04-01")
ev = add_event(vh, "CONCLUSION_CHANGE", "2026-06-01")
s, b = manager.call("POST", f"{G105}/leases/{vh}/version-hold",
                    {"agreement_event_id": ev})
h.check("LC-E14 hold: during version hold the legal duty is "
        "tracked immediately with terms_version_id NULL (UNMATCHED)",
        s == 201 and b["link_status"] == "UNMATCHED"
        and b["terms_version_id"] is None
        and b["legal_duties_tracked_immediately"] is True
        and len(b["blocked_items"]) >= 1, f"{s} {b}")
link = h.sql(
    "SELECT link_status FROM conclusion_links "
    "WHERE tenant_id=1 AND lifecycle_event_id="
    f"{ev} ORDER BY link_seq DESC LIMIT 1")
h.check("LC-E14 hold: the UNMATCHED link row is materialised",
        link.startswith("UNMATCHED"), link)
s, b = manager.call(
    "POST", f"{G105}/version-hold/{ev}/reopen-generate",
    {"terms_snapshot": {"period_kind": "DEFINITE",
                        "rent_amount": 85000},
     "effective_date": "2026-06-01"})
h.check("LC-E14 hold: retroactive generation without a reopening "
        "authorization is refused", s == 422, f"{s} {b}")
s, b = manager.call(
    "POST", f"{G105}/version-hold/{ev}/reopen-generate",
    {"reopening_authorization": {
        "target_period": "2026-06", "basis": "合意書の確定",
        "approver_id": 4},
     "terms_snapshot": {"period_kind": "DEFINITE",
                        "rent_amount": 85000},
     "effective_date": "2026-06-01"})
h.check("LC-E14 hold: with authorization the version is generated "
        "retroactively at the true effective date",
        s == 201 and b["generation_path"] == "RETROACTIVE"
        and b["effective_from"] == "2026-06-01", f"{s} {b}")
link2 = h.sql(
    "SELECT link_status FROM conclusion_links WHERE tenant_id=1 "
    f"AND lifecycle_event_id={ev} ORDER BY link_seq DESC LIMIT 1")
unmatched_n = h.sql(
    "SELECT COUNT(*) FROM conclusion_links WHERE tenant_id=1 AND "
    f"lifecycle_event_id={ev} AND link_status='UNMATCHED'")
h.check("LC-E14 hold: a LINKED completion row is appended; the "
        "UNMATCHED row and the source snapshot are never rewritten",
        link2 == "LINKED" and unmatched_n == "1",
        f"{link2} {unmatched_n}")

h.finish()
