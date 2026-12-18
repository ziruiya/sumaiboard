"""FIX-O live suite (F-R5-12): g105 B6 issuance package binding
(WS-O1), legacy ISSUED/package-NULL binding maintenance endpoint
(WS-O2), and g105 provide fallback removal (WS-O3).

Modes (env FIXO_MODE):
  red   -- FIXO-R1..R3: defect reproduction on baseline fa4b14a.
  green -- FIXO-G1..G7: fixed behaviour on the candidate.
Default is green. Runs on the main (g104) stack via g104harness,
like test_g105_b6.py.
"""
import hashlib
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

G105 = "/api/rental/g105"
G104 = "/api/rental/g104"
MODE = os.environ.get("FIXO_MODE", "green")
WS_O2 = "/api/rental/g105/maintenance/bind-issued-package"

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
    return f"FIXO-{tag}-{uuid.uuid4().hex[:10]}"


def new_lease(status="OCCUPIED", start="2026-11-01", sched_end=None,
              rent=85000, managed=True):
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
        f"'g105-b6:{key}', '{key}', "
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


def ended_lease(legal_end="2026-11-30", managed=True):
    lid = new_lease(status="ENDED", managed=managed)
    add_case(lid, legal_end=legal_end)
    add_event(lid, "MOVE_OUT_COMPLETED", legal_end)
    add_event(lid, "TERMINATION_EFFECTIVE", legal_end)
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


def make_b6_charge(lease_id, amount, due, debtor, creditor,
                   source="ORIGINAL_LANDLORD"):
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
        "creditor_source": f"'{source}'",
        "cancellation_reason": "NULL",
    }, f"charge_code='{ref}'")


def extract(lease_id):
    status, body = manager.call("POST", f"{G105}/dunning/extract",
                                {"lease_id": lease_id})
    h.require("dunning extraction runs", status == 200,
              f"{status} {body}")
    return body if isinstance(body, dict) else {}


def case_of(lease_id):
    status, body = manager.call("GET", f"{G105}/dunning-cases")
    for case in body if isinstance(body, list) else []:
        if case["lease_id"] == lease_id:
            return case
    raise AssertionError(f"no dunning case for lease {lease_id}")


def make_deposit(lease_id, custodian="MANAGER", agreed=160000,
                 mc=SEED_CONTRACT):
    mc_sql = str(mc) if mc is not None else "NULL"
    h.sql(
        "INSERT INTO deposits (tenant_id, lease_id, "
        "management_contract_id, custodian_type, agreed_amount, "
        "received_amount, refunded_amount, transferred_amount, "
        "status, created_by, updated_by) VALUES (1, "
        f"{lease_id}, {mc_sql}, '{custodian}', {agreed}, "
        f"{agreed}, 0, 0, 'HELD', 2, 2)")
    return int(h.sql(
        "SELECT id FROM deposits WHERE tenant_id=1 AND "
        f"lease_id={lease_id} ORDER BY id DESC LIMIT 1"))


def create_settlement(deposit_id):
    status, body = hq.call("POST", f"{G105}/deposit-settlements", {
        "deposit_id": deposit_id, "idempotency_key": rk("settle")})
    h.require("settlement created", status == 201, f"{status} {body}")
    return body["id"]


def draft_part(settlement_id):
    status, body = hq.call(
        "POST", f"{G105}/deposit-settlements/{settlement_id}/parts", {
            "part_kind": "STANDARD", "premise_kind": "MOVE_OUT",
            "idempotency_key": rk("part")})
    h.require("part drafted", status == 201, f"{status} {body}")
    return body["id"]


def confirm_part(part_id):
    status, body = exec_c.call(
        "POST", f"{G105}/deposit-settlement-parts/{part_id}/confirm", {
            "lines": [], "authorized_amount": 160000,
            "final_meter_status": "NOT_APPLICABLE"})
    h.require("part confirmed", status == 200, f"{status} {body}")


# ------------------------------------------------------------ doc flows
PROVIDE_ACTOR = {
    "RENEWAL_NOTICE": manager, "RENEWAL_NOTICE_LEASE": manager,
    "DUNNING_REMINDER": manager, "DUNNING_DEMAND": exec_c,
    "DEPOSIT_SETTLEMENT": hq,
}


def make_doc(doc_type):
    """Create a B6 document of the given type in DRAFT; returns
    (doc_id, recipient_party_id). Does not confirm or issue."""
    if doc_type in ("RENEWAL_NOTICE", "RENEWAL_NOTICE_LEASE"):
        if doc_type == "RENEWAL_NOTICE":
            recipient = primary_party(SEED_LEASE)
            payload = {
                "document_type": doc_type,
                "business_root_key": f"RENEWAL:{SEED_CONTRACT}:"
                                     f"{uuid.uuid4().hex[:8]}",
                "management_contract_id": SEED_CONTRACT,
                "recipient_party_id": recipient}
        else:
            lease_id = new_lease()
            recipient = primary_party(lease_id)
            payload = {
                "document_type": doc_type,
                "business_root_key": f"RENEWAL:{lease_id}:"
                                     f"{uuid.uuid4().hex[:8]}",
                "lease_id": lease_id,
                "recipient_party_id": recipient}
        status, body = manager.call("POST", f"{G105}/documents", payload)
        h.require(f"{doc_type} draft", status == 201,
                  f"{status} {body}")
        return body["id"], recipient
    if doc_type in ("DUNNING_REMINDER", "DUNNING_DEMAND"):
        lease_id = new_lease()
        debtor = primary_party(lease_id)
        due = ("2026-10-31" if doc_type == "DUNNING_REMINDER"
               else "2026-10-30")
        make_b6_charge(lease_id, 40000, due, debtor,
                       other_party(debtor))
        extract(lease_id)
        case = case_of(lease_id)
        status, body = manager.call("POST", f"{G105}/documents", {
            "document_type": doc_type,
            "business_root_key": f"DUNNING:{case['id']}:1",
            "management_contract_id": SEED_CONTRACT,
            "recipient_party_id": debtor})
        h.require(f"{doc_type} draft", status == 201,
                  f"{status} {body}")
        return body["id"], debtor
    if doc_type == "DEPOSIT_SETTLEMENT":
        lease_id = ended_lease()
        dep = make_deposit(lease_id)
        settle = create_settlement(dep)
        part = draft_part(settle)
        confirm_part(part)
        recipient = primary_party(lease_id)
        status, body = hq.call("POST", f"{G105}/documents", {
            "document_type": doc_type,
            "business_root_key": f"DEPOSIT-SETTLE:{settle}:{part}",
            "lease_id": lease_id,
            "recipient_party_id": recipient})
        h.require(f"{doc_type} draft", status == 201,
                  f"{status} {body}")
        return body["id"], recipient
    raise AssertionError(doc_type)


def confirm_doc(doc_type, doc_id):
    if doc_type in ("RENEWAL_NOTICE", "RENEWAL_NOTICE_LEASE",
                    "DEPOSIT_SETTLEMENT"):
        status, body = exec_c.call(
            "POST", f"{G105}/documents/{doc_id}/confirm", {})
        h.require(f"{doc_type} confirm", status == 200,
                  f"{status} {body}")


def issue_doc(doc_type, doc_id):
    actor = exec_c if doc_type in ("DUNNING_DEMAND",
                                   "DEPOSIT_SETTLEMENT") else manager
    return actor.call("POST", f"{G105}/documents/{doc_id}/issue", {})


def issue_full(doc_type):
    doc_id, recipient = make_doc(doc_type)
    confirm_doc(doc_type, doc_id)
    status, body = issue_doc(doc_type, doc_id)
    h.require(f"{doc_type} issue", status == 200, f"{status} {body}")
    return doc_id, recipient


def doc_row(doc_id):
    raw = h.sql(
        "SELECT CONCAT_WS('|', status, IFNULL(doc_number,'~'), "
        "IFNULL(file_id,'~'), IFNULL(package_hash,'~'), "
        "content_hash, IFNULL(approval_hash,'~'), "
        "IFNULL(second_confirmer_id,'~')) FROM document_instances "
        f"WHERE tenant_id=1 AND id={doc_id}")
    parts = raw.split("|")
    return {"status": parts[0], "doc_number": parts[1],
            "file_id": parts[2], "package_hash": parts[3],
            "content_hash": parts[4], "approval_hash": parts[5],
            "second_confirmer_id": parts[6]}


def doc_manifest(doc_id):
    raw = h.sql(
        "SELECT package_manifest FROM document_instances "
        f"WHERE tenant_id=1 AND id={doc_id}")
    return json.loads(raw) if raw and raw != "NULL" else None


def canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def canon_hash(obj):
    return hashlib.sha256(canon(obj).encode("utf-8")).hexdigest()


def stored_file_row(file_id):
    raw = h.sql(
        "SELECT CONCAT_WS('|', storage_key, sha256) FROM stored_files "
        f"WHERE tenant_id=1 AND id={file_id}")
    key, sha = raw.split("|")
    return key, sha


def physical_sha(storage_key):
    out = subprocess.run(
        ["docker", "exec", h.APP_CONTAINER, "sha256sum",
         f"/app/attachments/{storage_key}"],
        capture_output=True, text=True)
    if out.returncode != 0:
        return ""
    return out.stdout.split()[0]


def package_predicates(doc_id):
    """Verification-side predicates of contract 3.1 for one doc."""
    row = doc_row(doc_id)
    manifest = doc_manifest(doc_id)
    if manifest is None or row["package_hash"] == "~":
        return False, "no package"
    if canon_hash(manifest) != row["package_hash"]:
        return False, "canonical_sha256(manifest) != package_hash"
    if manifest["content_hash"] != row["content_hash"]:
        return False, "manifest content_hash mismatch"
    key, sha = stored_file_row(int(row["file_id"]))
    if sha != manifest["file_sha256"]:
        return False, "stored_files sha != manifest file_sha256"
    if physical_sha(key) != manifest["file_sha256"]:
        return False, "physical file sha != manifest file_sha256"
    return True, ""


def execute_hand(doc_id, recipient):
    return manager.call("POST", f"{G104}/deliveries/execute", {
        "instance_id": doc_id, "method": "HAND",
        "destination_snapshot": {"party_id": recipient,
                                 "address": "FIXO hand delivery"},
        "execution_idempotency_key": f"fixo-{uuid.uuid4().hex[:12]}"})


def register_manual(doc_id, recipient):
    return manager.call("POST", f"{G104}/deliveries/register-manual", {
        "instance_id": doc_id, "method": "HAND",
        "destination_snapshot": {"party_id": recipient},
        "occurred_at": "2026-11-29T10:00:00Z",
        "events": [{"event_type": "DELIVERED_BASIS",
                    "occurred_at": "2026-11-29T10:00:00Z"}]})


def delivery_status(doc_id):
    status, body = manager.call(
        "GET", f"{G104}/instances/{doc_id}/delivery-status")
    h.require("delivery-status readable", status == 200,
              f"{status} {body}")
    return body


def provide(doc_type, doc_id):
    return PROVIDE_ACTOR[doc_type].call(
        "POST", f"{G105}/documents/{doc_id}/provide",
        {"method": "PAPER"})


TYPES = ("RENEWAL_NOTICE", "RENEWAL_NOTICE_LEASE", "DUNNING_REMINDER",
         "DUNNING_DEMAND", "DEPOSIT_SETTLEMENT")

# ============================================================== RED
if MODE == "red":
    # R1: B6 issuance leaves package_hash NULL; completion blocked.
    doc_id, recipient = issue_full("DUNNING_REMINDER")
    row = doc_row(doc_id)
    h.check("FIXO-R1a B6-issued document keeps package_hash NULL "
            "(F-R5-12 reproduction)",
            row["status"] == "ISSUED" and row["package_hash"] == "~",
            f"{row}")
    s, b = execute_hand(doc_id, recipient)
    h.check("FIXO-R1b delivery execution is refused for the "
            "package-less issued document", s != 201, f"{s} {b}")
    s, b = register_manual(doc_id, recipient)
    h.check("FIXO-R1c manual registration is refused for the "
            "package-less issued document", s != 201, f"{s} {b}")
    s, b = provide("DUNNING_REMINDER", doc_id)
    h.check("FIXO-R1d baseline provide still creates a delivery row "
            "(fallback path)", s == 200, f"{s} {b}")
    st = delivery_status(doc_id)
    h.check("FIXO-R1e delivery_completed stays False for the "
            "provided package-less document",
            st["delivered"] is False
            and all(a["completed"] is False for a in st["attempts"]),
            f"{st}")
    # R2: provide fallback books content_hash into the delivery row.
    raw = h.sql(
        "SELECT package_hash FROM document_deliveries "
        f"WHERE tenant_id=1 AND instance_id={doc_id} "
        "ORDER BY id DESC LIMIT 1")
    h.check("FIXO-R2 provide fallback books content_hash as the "
            "delivery package_hash",
            raw == row["content_hash"], f"delivery={raw} row={row}")
    # R3: no binding maintenance endpoint on baseline.
    s, b = exec_c.call("POST", WS_O2, {})
    h.check("FIXO-R3 binding maintenance endpoint does not exist "
            "on baseline (404/405)", s in (404, 405), f"{s} {b}")

# ============================================================== GREEN
if MODE == "green":
    issued = {}
    # G1: issuance binding for all five types + P3-1 forms.
    for doc_type in TYPES:
        doc_id, recipient = issue_full(doc_type)
        issued[doc_type] = (doc_id, recipient)
        row = doc_row(doc_id)
        ok, why = package_predicates(doc_id)
        h.check(f"FIXO-G1 {doc_type}: issuance binds doc_number / "
                "file_id / manifest / package_hash and the "
                "verification predicates hold",
                row["status"] == "ISSUED"
                and row["doc_number"].startswith("DOC-")
                and row["file_id"] != "~" and ok, f"{row} {why}")
        manifest = doc_manifest(doc_id)
        h.check(f"FIXO-G1 {doc_type}: b5 canon/hash equals the g104 "
                "canonical form for the manifest",
                canon_hash(manifest) == row["package_hash"],
                f"{row}")
    # approval/content invariance + P3-1 self-confirm derivation.
    for doc_type in TYPES:
        doc_id, _r = issued[doc_type]
        row = doc_row(doc_id)
        manifest = doc_manifest(doc_id)
        h.check(f"FIXO-G1 {doc_type}: manifest approval_hash equals "
                "the instance approval_hash (binding never rewrites "
                "it)", manifest["approval_hash"] == (
                    None if row["approval_hash"] == "~"
                    else row["approval_hash"]), f"{row} {manifest}")
    dem_id, _ = issued["DUNNING_DEMAND"]
    dem = doc_row(dem_id)
    expected_self = canon_hash({
        "document_id": dem_id, "content_hash": dem["content_hash"],
        "confirmer_id": int(dem["second_confirmer_id"])})
    h.check("FIXO-G1 DUNNING_DEMAND self-confirm form: approval_hash "
            "equals the in-operation canonical derivation (P3-1)",
            dem["approval_hash"] == expected_self,
            f"{dem} expected={expected_self}")
    rem_id, _ = issued["DUNNING_REMINDER"]
    rem = doc_row(rem_id)
    h.check("FIXO-G1 DUNNING_REMINDER confirm=NONE: approval_hash "
            "carried as NULL, no invented value",
            rem["approval_hash"] == "~", f"{rem}")

    # G2: completion chain for all five types.
    for doc_type in TYPES:
        doc_id, recipient = issued[doc_type]
        s, b = provide(doc_type, doc_id)
        h.check(f"FIXO-G2 {doc_type}: provide creates a delivery "
                "with the instance package_hash",
                s == 200 and b.get("provision_started") is True,
                f"{s} {b}")
        raw = h.sql(
            "SELECT package_hash FROM document_deliveries "
            f"WHERE tenant_id=1 AND instance_id={doc_id} "
            "ORDER BY id DESC LIMIT 1")
        h.check(f"FIXO-G2 {doc_type}: delivery row package_hash "
                "equals instance package_hash",
                raw == doc_row(doc_id)["package_hash"], f"{raw}")
        s, b = execute_hand(doc_id, recipient)
        h.check(f"FIXO-G2 {doc_type}: HAND delivery execution "
                "completes (delivery_completed True)",
                s == 201 and b.get("completed") is True, f"{s} {b}")
        st = delivery_status(doc_id)
        h.check(f"FIXO-G2 {doc_type}: delivery-status delivered=True",
                st["delivered"] is True, f"{st}")

    # G3: issuance atomicity + stage gates unchanged.
    doc_id, recipient = make_doc("RENEWAL_NOTICE")
    confirm_doc("RENEWAL_NOTICE", doc_id)
    before = doc_row(doc_id)
    h.sql(
        "UPDATE document_instances SET content_snapshot="
        "'{\\\"document_type\\\": \\\"RENEWAL_NOTICE\\\", "
        "\\\"tampered\\\": true}' "
        f"WHERE tenant_id=1 AND id={doc_id}")
    s, b = issue_doc("RENEWAL_NOTICE", doc_id)
    after = doc_row(doc_id)
    h.check("FIXO-G3 tampered snapshot: issuance fails closed and "
            "the document stays DRAFT with no package",
            s != 200 and after["status"] == "DRAFT"
            and after["package_hash"] == "~",
            f"{s} {b} before={before} after={after}")
    doc2, _r2 = make_doc("RENEWAL_NOTICE")
    s, b = issue_doc("RENEWAL_NOTICE", doc2)
    h.check("FIXO-G3 stage gate unchanged: issuance without second "
            "confirmation is refused", s != 200, f"{s} {b}")
    doc3, _r3 = make_doc("RENEWAL_NOTICE")
    confirm_doc("RENEWAL_NOTICE", doc3)
    s, b = hq.call("POST", f"{G105}/documents/{doc3}/issue", {})
    h.check("FIXO-G3 stage gate unchanged: wrong-role issuance is "
            "refused (403)", s == 403, f"{s} {b}")

    # G4 + G5 + G6: legacy fixture (baseline-form issuance by SQL
    # fixture construction in the isolated stack only).
    legacy_id, legacy_recipient = make_doc("DUNNING_REMINDER")
    h.sql(
        "UPDATE document_instances SET status='ISSUED', issued_by=2, "
        "issued_at='2026-11-29 10:00:00' "
        f"WHERE tenant_id=1 AND id={legacy_id}")
    lrow = doc_row(legacy_id)
    h.check("FIXO-G4 legacy fixture: ISSUED with package_hash NULL",
            lrow["status"] == "ISSUED" and lrow["package_hash"] == "~",
            f"{lrow}")
    s, b = execute_hand(legacy_id, legacy_recipient)
    h.check("FIXO-G4 pre-binding: delivery execution refused",
            s != 201, f"{s} {b}")
    s, b = register_manual(legacy_id, legacy_recipient)
    h.check("FIXO-G4 pre-binding: manual registration refused",
            s != 201, f"{s} {b}")
    st = delivery_status(legacy_id)
    h.check("FIXO-G4 pre-binding: delivery_completed False",
            st["delivered"] is False, f"{st}")
    # Fallback-booked delivery row fixture (baseline provide form):
    # cloned from a real provide row, with package_hash re-booked to
    # the instance content_hash exactly as the baseline fallback did.
    src_doc_id, _src_recipient = issued["DUNNING_REMINDER"]
    src_delivery = int(h.sql(
        "SELECT id FROM document_deliveries WHERE tenant_id=1 AND "
        f"instance_id={src_doc_id} ORDER BY id LIMIT 1"))
    fb_key = f"fixo-fallback-{uuid.uuid4().hex[:12]}"
    fb_dest = canon({"recipient_party_id": legacy_recipient})
    fb_id = h.clone_row("document_deliveries", src_delivery, {
        "instance_id": str(legacy_id),
        "attempt_no": "1",
        "destination_snapshot": f"'{h.sql_escape(fb_dest)}'",
        "package_hash": f"'{lrow['content_hash']}'",
        "execution_idempotency_key": f"'{fb_key}'",
        "status": "'INITIATED'",
    }, f"execution_idempotency_key='{fb_key}'")
    protected_before = h.sql(
        "SELECT CONCAT_WS('|', status, issued_by, issued_at, "
        "content_snapshot, content_hash, IFNULL(approval_hash,'~'), "
        "IFNULL(second_confirmer_id,'~'), "
        "IFNULL(second_confirmed_at,'~'), revision_no) FROM "
        f"document_instances WHERE tenant_id=1 AND id={legacy_id}")
    # G6 (pre-binding legacy): provide is fail-closed now.
    s, b = provide("DUNNING_REMINDER", legacy_id)
    n_deliv = int(h.sql(
        "SELECT COUNT(*) FROM document_deliveries WHERE tenant_id=1 "
        f"AND instance_id={legacy_id}"))
    h.check("FIXO-G6 provide on a package-less ISSUED document is "
            "refused and creates no delivery row",
            s != 200 and n_deliv == 1, f"{s} {b} rows={n_deliv}")
    # WS-O2 binding.
    s, b = exec_c.call("POST", WS_O2, {})
    h.check("FIXO-G4 WS-O2 binds the legacy document",
            s == 200 and b.get("bound", 0) >= 1
            and legacy_id in b.get("bound_document_ids", []),
            f"{s} {b}")
    ok, why = package_predicates(legacy_id)
    h.check("FIXO-G4 post-binding verification predicates hold",
            ok, f"{why}")
    protected_after = h.sql(
        "SELECT CONCAT_WS('|', status, issued_by, issued_at, "
        "content_snapshot, content_hash, IFNULL(approval_hash,'~'), "
        "IFNULL(second_confirmer_id,'~'), "
        "IFNULL(second_confirmed_at,'~'), revision_no) FROM "
        f"document_instances WHERE tenant_id=1 AND id={legacy_id}")
    h.check("FIXO-G4 protected fields are byte-identical after "
            "binding", protected_before == protected_after,
            f"before={protected_before} after={protected_after}")
    audit_n = int(h.sql(
        "SELECT COUNT(*) FROM audit_events WHERE "
        "action='rental.maintenance.issued_package_bound'"))
    h.check("FIXO-G4 WS-O2 audit row records the backfill path",
            audit_n >= 1, f"audit rows={audit_n}")
    fb_after = h.sql(
        "SELECT package_hash FROM document_deliveries "
        f"WHERE tenant_id=1 AND id={fb_id}")
    st = delivery_status(legacy_id)
    fb_attempt_view = [a for a in st["attempts"]
                       if a["id"] == fb_id]
    h.check("FIXO-G4 fallback-booked delivery row is unchanged and "
            "still not completed",
            fb_after == lrow["content_hash"]
            and fb_attempt_view
            and fb_attempt_view[0]["completed"] is False,
            f"fb={fb_after} view={fb_attempt_view}")
    s, b = provide("DUNNING_REMINDER", legacy_id)
    h.check("FIXO-G4 post-binding provide succeeds",
            s == 200 and b.get("provision_started") is True,
            f"{s} {b}")
    s, b = execute_hand(legacy_id, legacy_recipient)
    h.check("FIXO-G4 post-binding HAND execution completes",
            s == 201 and b.get("completed") is True, f"{s} {b}")

    # G5: predicate / idempotency / fail-closed skips.
    s, b = exec_c.call("POST", WS_O2, {})
    h.check("FIXO-G5 re-run is a 0-target no-op (idempotent)",
            s == 200 and b.get("bound") == 0
            and b.get("examined") == 0, f"{s} {b}")
    draft_id, _rd = make_doc("DUNNING_REMINDER")
    tamper_id, _rt = make_doc("DUNNING_REMINDER")
    h.sql(
        "UPDATE document_instances SET status='ISSUED', issued_by=2, "
        "issued_at='2026-11-29 10:00:00', content_snapshot="
        "'{\\\"tampered\\\": 1}' "
        f"WHERE tenant_id=1 AND id={tamper_id}")
    partial_id, _rp = make_doc("DUNNING_REMINDER")
    h.sql(
        "UPDATE document_instances SET status='ISSUED', issued_by=2, "
        "issued_at='2026-11-29 10:00:00', "
        "package_manifest='{\\\"doc_number\\\": \\\"DOC-X\\\"}' "
        f"WHERE tenant_id=1 AND id={partial_id}")
    s, b = exec_c.call("POST", WS_O2, {})
    reasons = b.get("skip_reasons", {}) if isinstance(b, dict) else {}
    h.check("FIXO-G5 DRAFT document is out of the target predicate",
            s == 200 and draft_id not in b.get("bound_document_ids", [])
            and doc_row(draft_id)["status"] == "DRAFT", f"{s} {b}")
    h.check("FIXO-G5 tampered-snapshot document is skipped with a "
            "counted reason and stays unbound",
            reasons.get("CONTENT_HASH_MISMATCH", 0) >= 1
            and doc_row(tamper_id)["package_hash"] == "~",
            f"{s} {b}")
    h.check("FIXO-G5 partially-bound document is skipped, not "
            "overwritten",
            reasons.get("PARTIALLY_BOUND", 0) >= 1
            and doc_row(partial_id)["package_hash"] == "~"
            and doc_manifest(partial_id) == {"doc_number": "DOC-X"},
            f"{s} {b}")

    # G6 (positive): provide on a properly issued document.
    ok_id, _ro = issued["RENEWAL_NOTICE"]
    raw = h.sql(
        "SELECT package_hash FROM document_deliveries "
        f"WHERE tenant_id=1 AND instance_id={ok_id} "
        "ORDER BY id DESC LIMIT 1")
    h.check("FIXO-G6 provide on a bound document books the instance "
            "package_hash (no fallback)",
            raw == doc_row(ok_id)["package_hash"], f"{raw}")

    # G7: g104 paths unchanged (spot check).
    g7_id, g7_recipient = issued["RENEWAL_NOTICE"]
    st = delivery_status(g7_id)
    h.check("FIXO-G7 g104 delivery-status chain intact for a B6 "
            "document", st["delivered"] is True, f"{st}")

print(f"SUMMARY FIXO[{MODE}] failures={len(h.FAILURES)}")
if h.FAILURES:
    sys.exit(1)
