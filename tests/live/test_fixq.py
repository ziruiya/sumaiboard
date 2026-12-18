"""FIX-Q live suite: F-X5-01 (WS-Q1, Gate 4 recipient eligibility
for dunning documents -- DUNNING_REMINDER / DUNNING_DEMAND addressed
to the debtor of the dunning case linked by business_root_key) and
Q-5 form (b) (WS-Q2 area 2: the same eligibility is enforced on the
g105 B6 issue path for dunning types only).

Contract: FIXQ-CONTRACT-20261219, verdict Q-1..Q-6 fixed forms:
  Q-2 (a) type-conditioned branch inside Gate 4, RECIPIENT_ROLE_MAP
          unchanged;
  Q-3 (a) debtor identified from business_root_key ("DUNNING:" +
          numeric case id, FIX-P hardened parse) ->
          dunning_cases.debtor_party_id;
  Q-4 (a) union set: map-derived roles (owner/principal) PLUS the
          case debtor;
  Q-5 (b) the same check is added to b6_issue_document for dunning
          types only; refusal form per filing P3-1 (controlled
          error consistent with Gate 4's fail_issue = 422).

The suite asserts the FIXED (contract) behaviour. Run against the
baseline 0a9f98b7 the issue-side checks FAIL (red proof):
  - WS-Q1 positive checks Q1-1 / Q1-2 (debtor-addressed dunning
    documents cannot pass Gate 4 on the baseline: RW3-M01 422);
  - Q-5 negative checks Q5-2 / Q5-3 / Q5-4 (the B6 issue path has
    no recipient-eligibility check on the baseline, so ineligible
    recipients issue successfully there).
The fail-closed control checks (suffix -C, and Q1-C1..Q1-C6) are
expected GREEN on the baseline as well: their role is regression
defence, proving the added eligibility stays closed to the case
debtor of the linked case only.

Fixture form mirrors the real E7-05 shape (instance 8/24 of
RUN-007): dunning documents are created through the g105 B6
entrance (POST /api/rental/g105/documents, business_root_key
"DUNNING:{case_id}:{seq}", management_contract_id set) and issued
through the g104 ISSUE entrance (POST /api/rental/g104/instances/
{id}/issue), whose Gate 4 is the sole blocking point.
"""
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

G104 = "/api/rental/g104"
G105 = "/api/rental/g105"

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


def rk(tag):
    return f"FIXQ-{tag}-{uuid.uuid4().hex[:10]}"


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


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


def make_b6_charge(lease_id, amount, due, debtor, creditor):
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


def extract(lease_id):
    status, body = manager.call("POST", f"{G105}/dunning/extract",
                                {"lease_id": lease_id})
    h.check(f"FIX premise: extraction runs for lease {lease_id}",
            status == 200, f"{status} {str(body)[:200]}")
    return body if isinstance(body, dict) else {}


def case_of(lease_id):
    status, body = manager.call("GET", f"{G105}/dunning-cases")
    for case in body if isinstance(body, list) else []:
        if case["lease_id"] == lease_id:
            return case
    return {"id": 0}


def b6_create(doc_type, root, recipient, contract=SEED_CONTRACT,
              lease_id=None):
    payload = {"document_type": doc_type, "business_root_key": root,
               "recipient_party_id": recipient}
    if contract is not None:
        payload["management_contract_id"] = contract
    if lease_id is not None:
        payload["lease_id"] = lease_id
    return manager.call("POST", f"{G105}/documents", payload)


def doc_status(doc_id):
    return h.sql(
        "SELECT status FROM document_instances "
        f"WHERE tenant_id=1 AND id={doc_id}")


def g104_issue(doc_id):
    return manager.call("POST", f"{G104}/instances/{doc_id}/issue", {})


# --------------------------------------- template fixture (premise)
# B6-created documents carry the template version that
# b6_provision_template resolves from document_types.
# default_template_id. A version provisioned by B6 itself has no
# actual_from and a B6-side content hash, so Gate 1 (DC-14/DC-15)
# would block before Gate 4 -- whereas in the RUN-007 stack the
# dunning template version in use was a g104-managed ACTIVE version
# and issuance reached Gate 4 alone (X5 verdict). Fixture: create
# and activate a g104 template version for each dunning type (no
# baseline binding, so Gate 2 stays item-free for OPERATIONAL) and
# bind it as the document type's default template. Isolated stack
# only; recorded here as fixture construction.
def provision_g104_template(doc_type):
    h.LEGAL_CLASS_BY_DOC_TYPE[doc_type] = "OPERATIONAL"
    h.ensure_doc_type(manager, doc_type)
    s, tmpl = manager.call("POST", f"{G104}/templates", {
        "document_type": doc_type,
        "template_name": f"FIXQ-TPL-{doc_type}",
        "description": "FIX-Q suite fixture template"})
    assert s == 201, (s, tmpl)
    s, ver = manager.call(
        "POST", f"{G104}/templates/{tmpl['id']}/versions", {
            "body_definition": {"title": doc_type, "items": []},
            "legal_source_refs": [],
            "planned_from": "2026-01-01"})
    assert s == 201, (s, ver)
    s, _b = exec_c.call(
        "POST", f"{G104}/template-versions/{ver['id']}/approve", {})
    assert s == 200, (s, _b)
    s, _b = manager.call(
        "POST", f"{G104}/template-versions/{ver['id']}/activate",
        {"activation_date": "2026-01-01"})
    assert s == 200, (s, _b)
    h.sql("UPDATE document_types SET default_template_id="
          f"{tmpl['id']} WHERE tenant_id=1 "
          f"AND document_type='{doc_type}'")
    return ver["id"]


for _dt in ("DUNNING_REMINDER", "DUNNING_DEMAND"):
    provision_g104_template(_dt)
_bound = _int(h.sql(
    "SELECT COUNT(*) FROM document_types dt "
    "JOIN document_templates t ON t.id=dt.default_template_id "
    "JOIN document_template_versions v "
    "ON v.id=t.default_version_id "
    "WHERE dt.tenant_id=1 AND dt.document_type IN "
    "('DUNNING_REMINDER','DUNNING_DEMAND') "
    "AND v.status='ACTIVE' AND v.actual_from IS NOT NULL"))
h.check("Q0-5 fixture: both dunning types are bound to a "
        "g104-managed ACTIVE template version with an actual "
        "period (Gate 1 passes; Gate 4 is the sole blocking "
        "point, as in RUN-007)", _bound == 2, f"bound={_bound}")

# ------------------------------------------------------------ premises
roles = h.sql(
    "SELECT CONCAT(owner_party_id, ',', principal_party_id, ',', "
    f"IFNULL(payee_party_id, -1)) FROM management_contracts "
    f"WHERE tenant_id=1 AND id={SEED_CONTRACT}")
ROLE_SET = {_int(x) for x in roles.split(",") if _int(x) > 0}

lease1 = new_lease()
debtor1 = primary_party(lease1)
creditor1 = other_party(debtor1)
make_b6_charge(lease1, 85000, "2026-10-31", debtor1, creditor1)
extract(lease1)
case1 = case_of(lease1)
case1_id = _int(case1.get("id"))
case1_debtor_sql = _int(h.sql(
    "SELECT debtor_party_id FROM dunning_cases "
    f"WHERE tenant_id=1 AND id={case1_id}")) if case1_id > 0 else -1
h.check("Q0-1 premise: case1 exists and its recorded debtor "
        "(dunning_cases.debtor_party_id) is the lease primary lessee",
        case1_id > 0 and case1_debtor_sql == debtor1,
        f"case={case1_id} sql_debtor={case1_debtor_sql} "
        f"lessee={debtor1}")
h.check("Q0-2 premise: case1 debtor holds NO role on the target "
        "contract (the F-X5-01 shape: Gate 4's map-derived set "
        "cannot contain the debtor)",
        debtor1 not in ROLE_SET, f"debtor={debtor1} roles={ROLE_SET}")

lease2 = new_lease()
debtor2 = h.clone_party("fixq-other-debtor")
creditor2 = other_party(debtor2)
make_b6_charge(lease2, 40000, "2026-10-30", debtor2, creditor2)
extract(lease2)
case2 = case_of(lease2)
case2_id = _int(case2.get("id"))
case2_debtor_sql = _int(h.sql(
    "SELECT debtor_party_id FROM dunning_cases "
    f"WHERE tenant_id=1 AND id={case2_id}")) if case2_id > 0 else -1
h.check("Q0-3 premise: case2 exists with a DIFFERENT recorded "
        "debtor, also role-less on the target contract",
        case2_id > 0 and case2_debtor_sql == debtor2
        and debtor2 != debtor1 and debtor2 not in ROLE_SET,
        f"case={case2_id} sql_debtor={case2_debtor_sql} "
        f"debtor2={debtor2} roles={ROLE_SET}")

third = h.clone_party("fixq-third")
h.check("Q0-4 premise: third party is neither a case debtor nor a "
        "contract role holder",
        third not in ROLE_SET and third not in (debtor1, debtor2),
        f"third={third} roles={ROLE_SET}")

# ------------------------------------------------- WS-Q1 positive (RED)
s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:1", debtor1)
doc_q1_rem = b.get("id", 0) if isinstance(b, dict) else 0
h.check("Q1-0a DUNNING_REMINDER draft created via B6 entrance "
        "(contract-linked, debtor recipient)", s == 201,
        f"{s} {str(b)[:200]}")

s, b = g104_issue(doc_q1_rem)
h.check("Q1-1 WS-Q1: contract-linked DUNNING_REMINDER addressed "
        "to its case debtor ISSUES via the g104 ISSUE entrance "
        "(Gate 4 passes on debtor eligibility)",
        s == 200 and doc_status(doc_q1_rem) == "ISSUED",
        f"{s} {str(b)[:240]} status={doc_status(doc_q1_rem)}")

s, b = b6_create("DUNNING_DEMAND", f"DUNNING:{case1_id}:2", debtor1)
doc_q1_dem = b.get("id", 0) if isinstance(b, dict) else 0
h.check("Q1-0b DUNNING_DEMAND draft created via B6 entrance",
        s == 201, f"{s} {str(b)[:200]}")
s, b = g104_issue(doc_q1_dem)
h.check("Q1-2 WS-Q1: contract-linked DUNNING_DEMAND addressed "
        "to its case debtor ISSUES via the g104 ISSUE entrance",
        s == 200 and doc_status(doc_q1_dem) == "ISSUED",
        f"{s} {str(b)[:240]} status={doc_status(doc_q1_dem)}")

# --------------------------------------- WS-Q1 fail-closed controls (i)-(vi)
# (i) recipient is neither the case debtor nor a contract role.
s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:3", third)
doc_c1 = b.get("id", 0) if isinstance(b, dict) else 0
s, b = g104_issue(doc_c1)
h.check("Q1-C1 (i) third-party recipient stays fail-closed (422, "
        "DRAFT)", s == 422 and doc_status(doc_c1) == "DRAFT",
        f"{s} {str(b)[:200]} status={doc_status(doc_c1)}")

# (ii) recipient is the debtor of ANOTHER case (debtor status alone
# is not eligibility; only THIS document's case debtor qualifies).
s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:4", debtor2)
doc_c2 = b.get("id", 0) if isinstance(b, dict) else 0
s, b = g104_issue(doc_c2)
h.check("Q1-C2 (ii) another case's debtor stays fail-closed "
        "(422, DRAFT)", s == 422 and doc_status(doc_c2) == "DRAFT",
        f"{s} {str(b)[:200]} status={doc_status(doc_c2)}")

# (iii) debtor cannot be identified: nonexistent case id in the
# root key, and a malformed (non-numeric) case id. Refusal at
# creation is also fail-closed; otherwise ISSUE must refuse.
s, b = b6_create("DUNNING_REMINDER", "DUNNING:999999:1", debtor1)
if s == 201:
    doc_c3 = b.get("id", 0)
    s3, b3 = g104_issue(doc_c3)
    ok3 = s3 == 422 and doc_status(doc_c3) == "DRAFT"
    det3 = f"issue={s3} {str(b3)[:200]}"
else:
    ok3, det3 = True, f"create refused {s} {str(b)[:200]}"
h.check("Q1-C3a (iii) nonexistent case in root key stays "
        "fail-closed", ok3, det3)
s, b = b6_create("DUNNING_REMINDER", "DUNNING:ABC:1", debtor1)
if s == 201:
    doc_c3b = b.get("id", 0)
    s3, b3 = g104_issue(doc_c3b)
    ok3b = s3 == 422 and doc_status(doc_c3b) == "DRAFT"
    det3b = f"issue={s3} {str(b3)[:200]}"
else:
    ok3b, det3b = True, f"create refused {s} {str(b)[:200]}"
h.check("Q1-C3b (iii) malformed (non-numeric) case id in root key "
        "stays fail-closed", ok3b, det3b)

# (iv) NULL management contract: lease-subject-only dunning
# document. Gate 4's contract-existence step refuses it before any
# debtor eligibility can apply (NULL path is NOT reopened).
s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:5",
                 debtor1, contract=None, lease_id=lease1)
doc_c4 = b.get("id", 0) if isinstance(b, dict) else 0
if s == 201 and doc_c4 > 0:
    s4, b4 = g104_issue(doc_c4)
    ok4 = s4 == 422 and doc_status(doc_c4) == "DRAFT"
    det4 = f"issue={s4} {str(b4)[:200]} status={doc_status(doc_c4)}"
else:
    ok4, det4 = True, f"create refused {s} {str(b)[:200]}"
h.check("Q1-C4 (iv) NULL-contract dunning document stays "
        "fail-closed", ok4, det4)

# (v) non-dunning OPERATIONAL type (RENEWAL_NOTICE) addressed to a
# lease tenant: debtor eligibility must NOT leak into OPERATIONAL
# as a whole (Q-2/Q-4 fixed forms keep the type condition).
h.LEGAL_CLASS_BY_DOC_TYPE["RENEWAL_NOTICE"] = "OPERATIONAL"
ren_ver = h.ensure_active_template(
    manager, exec_c, "RENEWAL_NOTICE")[2]
s, inst = manager.call("POST", f"{G104}/instances", {
    "document_type": "RENEWAL_NOTICE",
    "template_version_id": ren_ver,
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor1,
    "business_root_key": f"FIXQ-RENEWAL-{uuid.uuid4().hex[:10]}",
    "applicability_mode": "FULL",
    "content_snapshot": h.build_snapshot_for_baseline(
        manager, "OPERATIONAL")})
if s == 201:
    exec_c.call("POST",
                f"{G104}/instances/{inst['id']}/second-confirm", {})
    s5, b5 = g104_issue(inst["id"])
    ok5 = s5 == 422 and doc_status(inst["id"]) == "DRAFT"
    det5 = f"issue={s5} {str(b5)[:200]}"
else:
    ok5, det5 = False, f"create={s} {str(inst)[:200]}"
h.check("Q1-C5 (v) RENEWAL_NOTICE (non-dunning OPERATIONAL) to a "
        "lease tenant stays fail-closed (422, DRAFT)", ok5, det5)

# (vi) statutory / financial classes unchanged: the contract's own
# role holders still issue; the case debtor does not gain any
# statutory/financial eligibility.
party_a, contract_a = None, None
try:
    party_a = h.clone_party("fixq-vi")
    contract_a = h.clone_contract(
        "fixq-vi", owner_party_id=party_a)
except Exception as exc:  # noqa: BLE001
    h.check("Q1-C6 fixture: cloned party/contract for (vi)", False,
            repr(exc))
if party_a:
    expl_ver = h.ensure_active_template(
        manager, exec_c, "EXPLANATION_INITIAL")[2]
    fin_ver = h.ensure_active_template(
        manager, exec_c, "SETTLEMENT_STATEMENT")[2]
    try:
        iss = h.create_and_issue_doc(
            manager, exec_c, "EXPLANATION_INITIAL", expl_ver,
            contract_a, party_a)
        ok_a, det_a = iss.get("status") == "ISSUED", str(iss)[:200]
    except Exception as exc:  # noqa: BLE001 - record, never abort
        ok_a, det_a = False, repr(exc)
    h.check("Q1-C6a (vi) STATUTORY_EXPLANATION to the contract "
            "owner still issues (unchanged)", ok_a, det_a)
    try:
        iss = h.create_and_issue_doc(
            manager, exec_c, "SETTLEMENT_STATEMENT", fin_ver,
            contract_a, party_a)
        ok_b, det_b = iss.get("status") == "ISSUED", str(iss)[:200]
    except Exception as exc:  # noqa: BLE001
        ok_b, det_b = False, repr(exc)
    h.check("Q1-C6b (vi) FINANCIAL_STATEMENT to the contract "
            "payee still issues (unchanged)", ok_b, det_b)
    for name, dtype, ver in (
            ("Q1-C6c (vi) STATUTORY_EXPLANATION to the case debtor "
             "stays fail-closed (422, DRAFT)",
             "EXPLANATION_INITIAL", expl_ver),
            ("Q1-C6d (vi) FINANCIAL_STATEMENT to the case debtor "
             "stays fail-closed (422, DRAFT)",
             "SETTLEMENT_STATEMENT", fin_ver)):
        s, inst = manager.call("POST", f"{G104}/instances", {
            "document_type": dtype, "template_version_id": ver,
            "management_contract_id": contract_a,
            "recipient_party_id": debtor1,
            "business_root_key": f"FIXQ-VI-{uuid.uuid4().hex[:10]}",
            "applicability_mode": "FULL",
            "content_snapshot": h.build_snapshot_for_baseline(
                manager, h.LEGAL_CLASS_BY_DOC_TYPE[dtype])})
        if s == 201:
            exec_c.call(
                "POST", f"{G104}/instances/{inst['id']}/second-confirm",
                {})
            s6, b6 = g104_issue(inst["id"])
            ok6 = s6 == 422 and doc_status(inst["id"]) == "DRAFT"
            det6 = f"issue={s6} {str(b6)[:200]}"
        else:
            ok6, det6 = False, f"create={s} {str(inst)[:200]}"
        h.check(name, ok6, det6)

# ------------------------------------------------------------ Q-5 form (b)
# B6 issue path, dunning types only: the same eligibility must be
# enforced. Positive controls are green on baseline and candidate;
# the negative checks are RED on the baseline (no eligibility check
# exists on the B6 path there, so ineligible recipients issue).
s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:11",
                 debtor1)
doc_q5_rem = b.get("id", 0) if isinstance(b, dict) else 0
s, b = manager.call("POST", f"{G105}/documents/{doc_q5_rem}/issue",
                    {})
h.check("Q5-C1 control: B6 issue of a debtor-addressed "
        "DUNNING_REMINDER succeeds (both baseline and candidate)",
        s == 200 and doc_status(doc_q5_rem) == "ISSUED",
        f"{s} {str(b)[:200]} status={doc_status(doc_q5_rem)}")

s, b = b6_create("DUNNING_DEMAND", f"DUNNING:{case1_id}:15",
                 debtor1)
doc_q5_dem_ok = b.get("id", 0) if isinstance(b, dict) else 0
s, b = exec_c.call("POST", f"{G105}/documents/{doc_q5_dem_ok}/issue",
                   {})
h.check("Q5-C2 control: B6 issue of a debtor-addressed "
        "DUNNING_DEMAND by the executive succeeds (both)",
        s == 200 and doc_status(doc_q5_dem_ok) == "ISSUED",
        f"{s} {str(b)[:200]} status={doc_status(doc_q5_dem_ok)}")

s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:12", third)
doc_q5_third = b.get("id", 0) if isinstance(b, dict) else 0
s, b = manager.call("POST",
                    f"{G105}/documents/{doc_q5_third}/issue", {})
h.check("Q5-2 Q-5(b): B6 issue of a dunning document to a third "
        "party is refused with the controlled error (P3-1 form: "
        "422, consistent with Gate 4 fail_issue) and stays DRAFT",
        s == 422 and doc_status(doc_q5_third) == "DRAFT",
        f"{s} {str(b)[:240]} status={doc_status(doc_q5_third)}")

s, b = b6_create("DUNNING_REMINDER", f"DUNNING:{case1_id}:13",
                 debtor2)
doc_q5_other = b.get("id", 0) if isinstance(b, dict) else 0
s, b = manager.call("POST",
                    f"{G105}/documents/{doc_q5_other}/issue", {})
h.check("Q5-3 Q-5(b): B6 issue of a dunning document to ANOTHER "
        "case's debtor is refused (422) and stays DRAFT",
        s == 422 and doc_status(doc_q5_other) == "DRAFT",
        f"{s} {str(b)[:240]} status={doc_status(doc_q5_other)}")

s, b = b6_create("DUNNING_DEMAND", f"DUNNING:{case1_id}:14", third)
doc_q5_dem_ng = b.get("id", 0) if isinstance(b, dict) else 0
s, b = exec_c.call("POST",
                   f"{G105}/documents/{doc_q5_dem_ng}/issue", {})
h.check("Q5-4 Q-5(b): B6 issue of a DUNNING_DEMAND to a third "
        "party is refused (422) and stays DRAFT",
        s == 422 and doc_status(doc_q5_dem_ng) == "DRAFT",
        f"{s} {str(b)[:240]} status={doc_status(doc_q5_dem_ng)}")

# Non-dunning B6 type is untouched by the added check: the FIX-P
# control form (RENEWAL_NOTICE draft -> executive confirm ->
# manager issue) still succeeds.
s, b = manager.call("POST", f"{G105}/documents", {
    "document_type": "RENEWAL_NOTICE",
    "business_root_key": f"RENEWAL:{SEED_CONTRACT}:"
                         f"{uuid.uuid4().hex[:8]}",
    "management_contract_id": SEED_CONTRACT,
    "recipient_party_id": debtor1})
doc_q5_ren = b.get("id", 0) if isinstance(b, dict) else 0
h.check("Q5-C3 control: B6 RENEWAL_NOTICE draft created", s == 201,
        f"{s} {str(b)[:200]}")
exec_c.call("POST", f"{G105}/documents/{doc_q5_ren}/confirm", {})
s, b = manager.call("POST", f"{G105}/documents/{doc_q5_ren}/issue",
                    {})
h.check("Q5-C4 control: non-dunning B6 issue (RENEWAL_NOTICE) "
        "is unchanged by the Q-5 check (succeeds as on baseline)",
        s == 200 and doc_status(doc_q5_ren) == "ISSUED",
        f"{s} {str(b)[:200]} status={doc_status(doc_q5_ren)}")

print(f"SUMMARY FIXQ-PART main PASS={h.PASS_COUNT} "
      f"FAIL={len(h.FAILURES)}")
h.finish()
