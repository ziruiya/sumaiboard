"""G1-05 B2 management-contract lifecycle live suite.

Covers acceptance 9.5-1: LC-01/02/03 (controlled intake split)/04/05/
06/07/08/25/26 (incl. counter-example A)/27 (atomicity split)/31
(sub-scenarios)/32/33 (amendment sub-scenarios)/LC-E01/E03/E05/E11,
the section 5.7 worked example reproduced numerically, PATCH-03-02
execution blocks + successor obligations, PATCH-03-04 settlement
application, layer-1 VERSION_UNDER_REVIEW consumption blocks, T-3
agreement CHECK evidence, and the v21 schema gate (type / nullability
/ UNIQUE level -- the B1 verify blind spot is not repeated).

Snapshot discipline: the unified snapshot structure of the B1 suite is
kept, and every issued fixture document passes
auto_link_evidence=False explicitly.
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

G105 = "/api/rental/g105"
G103 = "/api/rental/g103"
exec1 = h.guest()            # user 4, executive
exec2, _ = h.ex02_client()   # second executive
manager = h.demo(2)          # user 2, manager

CONTRACT_ID = 2              # seeded ACTIVE management contract
PARTY_ID = 2                 # seeded owner party
HASH_A = "a" * 64
HASH_B = "b" * 64


def service_client():
    client = h.Client()
    client.extra_headers = {
        "X-G105-Service-Token": os.environ.get(
            "G105_SERVICE_TOKEN", "g105-service-token-for-tests")}
    return client


svc = service_client()


def rk(tag):
    return f"B2-{tag}-{uuid.uuid4().hex[:10]}"


def draft_contract(tag):
    return h.clone_contract(tag, extra_overrides={"status": "'DRAFT'"})


def issue_explanation(contract_id, root_key, doc_type="EXPLANATION_INITIAL"):
    _, _, ver_id = h.ensure_active_template(manager, exec1, doc_type)
    return h.create_and_issue_doc(
        manager, exec1, doc_type, ver_id, contract_id, PARTY_ID,
        business_root_key=root_key, auto_link_evidence=False)


def commit_body(**overrides):
    body = {
        "agreement_at": "2026-11-30T13:00:00",
        "agreeing_parties": ["OWNER", "MANAGER"],
        "agreement_evidence_ref": "receipt:b2-conclusion",
        "final_content_hash": HASH_A,
        "terms_snapshot": {"start_date": "2026-12-01",
                           "end_date": "2027-11-30"},
    }
    body.update(overrides)
    return body


# ------------------------------------------------------------------ schema
for table in ("succession_mappings", "amendment_proposals", "renewal_cases",
              "notice_generations", "owner_nonperiodic_receivables",
              "execution_blocks", "reversal_records"):
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        f"WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    h.check(f"B2-SCHEMA table exists: {table}", exists == "1", exists)
versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) FROM rental_schema_migrations")
h.check("B2-SCHEMA migrations include 32 (21 B2 + 22 G1-05 B3 + 23 G1-05 B4 + 24 G1-05 B5 + 25 G1-05 B6 + 26 G1-05 FINAL + 27 G1-06 B1 + 28 G1-06 B2 + 29 G1-06 B3 + 30 G1-06 B4 + 31 G1-06 B5 + 32 G1-06 B6)", versions.endswith(",32"), versions)
n_tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
    "TABLE_SCHEMA=DATABASE() AND TABLE_NAME NOT IN "
    "('r3b_fi_flags', 'sc_m05_probe')")
h.check("B2-SCHEMA total tables == 259 (+7 G1-05 B3 v22 +4 B4 v23 +12 B5 v24 +11 B6 v25 +10 G1-06 B1 v27 tables)", n_tables == "259", n_tables)


def colspec(table, column):
    return h.sql(
        "SELECT CONCAT(COLUMN_TYPE, '/', IS_NULLABLE) FROM "
        "information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND COLUMN_NAME='{column}'")


h.check("B2-SCHEMA succession_mappings.basis_ref is FILE ref varchar(191) "
        "nullable (18.4 direct-reference table)",
        colspec("succession_mappings", "basis_ref") == "varchar(191)/YES",
        colspec("succession_mappings", "basis_ref"))
h.check("B2-SCHEMA receivables.idempotency_key varchar(120) NOT NULL",
        colspec("owner_nonperiodic_receivables", "idempotency_key")
        == "varchar(120)/NO",
        colspec("owner_nonperiodic_receivables", "idempotency_key"))
h.check("B2-SCHEMA reversal_records.bank_evidence_ref varchar(191) nullable "
        "(FILE_ID per 18.4)",
        colspec("reversal_records", "bank_evidence_ref") == "varchar(191)/YES",
        colspec("reversal_records", "bank_evidence_ref"))
h.check("B2-SCHEMA receivables.basis_ref varchar(191) nullable (RECORD_REF)",
        colspec("owner_nonperiodic_receivables", "basis_ref")
        == "varchar(191)/YES",
        colspec("owner_nonperiodic_receivables", "basis_ref"))


def unique_cols(table):
    return h.sql(
        "SELECT GROUP_CONCAT(cols ORDER BY cols) FROM ("
        "SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS cols "
        "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME) t")


h.check("B2-SCHEMA succession UNIQUE (tenant, contract, predecessor, "
        "effective_from) present",
        "tenant_id,contract_id,predecessor_party_id,effective_from"
        in unique_cols("succession_mappings"),
        unique_cols("succession_mappings"))
h.check("B2-SCHEMA successor predecessor UNIQUE (tenant, predecessor) "
        "present (PATCH-03-02 one successor only)",
        "tenant_id,predecessor_obligation_id"
        in unique_cols("remittance_obligations"),
        unique_cols("remittance_obligations"))
h.check("B2-SCHEMA notice_generations UNIQUE (tenant, case, generation_seq)",
        "tenant_id,case_id,generation_seq" in unique_cols("notice_generations"),
        unique_cols("notice_generations"))

# T-3 evidence: named CHECK exists, pre-existing violations are zero,
# and the CHECK actually rejects a bad agreement triple at the DB layer.
ck = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS WHERE "
    "CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME='lifecycle_events' AND "
    "CONSTRAINT_NAME='ck_lifecycle_events_agreement_precision'")
h.check("T-3 named agreement CHECK exists on lifecycle_events",
        ck == "1", ck)
viol = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE NOT ("
    "(agreement_precision IS NULL AND agreement_at IS NULL AND "
    "agreement_date IS NULL) OR (agreement_precision='DATETIME' AND "
    "agreement_at IS NOT NULL AND agreement_date IS NULL) OR "
    "(agreement_precision='DATE' AND agreement_date IS NOT NULL AND "
    "agreement_at IS NULL) OR (agreement_precision='UNKNOWN' AND "
    "agreement_at IS NULL AND agreement_date IS NULL))")
h.check("T-3 pre-existing agreement-triple violations == 0 (evidence)",
        viol == "0", viol)
try:
    h.sql(
        "INSERT INTO lifecycle_events (tenant_id, subject_type, subject_id, "
        "event_kind, fact_precision, source, agreement_precision, "
        "agreement_at, agreement_date, recorded_actor_type) VALUES "
        "(1, 'MANAGEMENT_CONTRACT', 2, 'OTHER', 'UNKNOWN', 'MANUAL', "
        "'DATETIME', NULL, '2027-01-01', 'USER')")
    bad_insert = "inserted"
except RuntimeError:
    bad_insert = "rejected"
h.check("T-3 DB CHECK rejects a contradictory agreement triple",
        bad_insert == "rejected", bad_insert)
ro_clause = h.sql(
    "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS WHERE "
    "CONSTRAINT_SCHEMA=DATABASE() AND "
    "CONSTRAINT_NAME='ck_g102_ro_status'")
h.check("PATCH-03-02 obligation status domain includes SUCCESSION_REPLACED",
        "SUCCESSION_REPLACED" in ro_clause, ro_clause)

# ------------------------------------------------------------------- phase
s, ph = exec1.call("GET", f"{G105}/contracts/{CONTRACT_ID}/phase")
h.check("LC-E01 derived phase returns main phase + independent tags",
        s == 200 and ph["phase"] in ("IN_TERM", "READY", "POST_TERM")
        and isinstance(ph["tags"], list), f"{s} {ph}")
draft1 = draft_contract("phase")
s, ph = exec1.call("GET", f"{G105}/contracts/{draft1}/phase")
h.check("LC-E01 DRAFT contract phase is PREPARATION",
        s == 200 and ph["phase"] == "PREPARATION", f"{s} {ph}")
issue_explanation(draft1, f"CONCL:{draft1}")
s, ph = exec1.call("GET", f"{G105}/contracts/{draft1}/phase")
h.check("LC-E01 DRAFT + issued explanation phase is READY",
        s == 200 and ph["phase"] == "READY", f"{s} {ph}")

# ------------------------------------------------------- conclusion commit
# LC-25: no explanation instance -> READY never established.
draft_noexpl = draft_contract("noexpl")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_noexpl}/conclusion/commit",
                  commit_body())
h.check("LC-25 commit without explanation instance refused (READY not "
        "established)", s == 422, f"{s} {b}")
row = h.sql(f"SELECT status FROM management_contracts WHERE id={draft_noexpl}")
h.check("LC-25 contract stays DRAFT after refused commit", row == "DRAFT", row)

# LC-03 split / R2-03: agreement BEFORE the explanation completion is
# routed to the controlled historical intake; nothing is generated.
draft_hist = draft_contract("hist")
issue_explanation(draft_hist, f"CONCL:{draft_hist}")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_hist}/conclusion/commit",
                  commit_body(agreement_at="2026-11-30T11:00:00"))
h.check("LC-03/R2-03 early agreement routed to PENDING_CONFIRMATION intake",
        s == 200 and b["routed"] == "PENDING_CONFIRMATION",
        f"{s} {b}")
hist_event = b["event_id"] if s == 200 else -1
row = h.sql(f"SELECT status FROM management_contracts WHERE id={draft_hist}")
nv = h.sql("SELECT COUNT(*) FROM contract_terms_versions "
           f"WHERE contract_id={draft_hist}")
h.check("LC-03 before intake confirmation: contract DRAFT and no V1",
        row == "DRAFT" and nv == "0", f"{row}/{nv}")
s, b = exec2.call(
    "POST", f"{G105}/lifecycle-events/{hist_event}/controlled-intake/confirm",
    {"reason": "紙の合意書で実合意を確認"})
h.check("LC-03 controlled intake confirm activates contract + generates V1",
        s == 200 and b["contract_status"] == "ACTIVE"
        and b["terms_version_id"], f"{s} {b}")
nv = h.sql("SELECT COUNT(*) FROM contract_terms_versions "
           f"WHERE contract_id={draft_hist} AND terms_version=1")
h.check("LC-03 V1 exists after intake confirmation", nv == "1", nv)

# LC-01: normal atomic commit (agreement after explanation completion).
draft_ok = draft_contract("ok")
issue_explanation(draft_ok, f"CONCL:{draft_ok}")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_ok}/conclusion/commit",
                  commit_body())
h.check("LC-01 atomic conclusion commit succeeds",
        s == 200 and b["routed"] == "COMMITTED", f"{s} {b}")
ok_event = b["event_id"] if s == 200 else -1
row = h.sql(f"SELECT status FROM management_contracts WHERE id={draft_ok}")
h.check("LC-01 contract ACTIVE after commit", row == "ACTIVE", row)
mapped = h.sql(
    "SELECT COUNT(*) FROM conclusion_current_mappings "
    f"WHERE lifecycle_root_id={ok_event}")
h.check("LC-01 conclusion event materialised in the same transaction",
        mapped == "1", mapped)
recon = h.sql(
    "SELECT status FROM reconciliation_records WHERE "
    f"recon_key='conclusion:{ok_event}:immediate'")
h.check("LC-01 immediate post-commit reconciliation recorded (spec 14)",
        recon == "OPEN", recon)
s, b = exec1.call("GET",
                  f"{G105}/conclusion-events/{ok_event}/document-obligation")
h.check("PATCH-04-05 merged document obligation root is CONCL:<event_id>",
        s == 200 and b["root"] == f"CONCL:{ok_event}", f"{s} {b}")

# LC-27 atomicity split: a failing commit leaves no trace.
before = h.sql("SELECT COUNT(*) FROM lifecycle_events WHERE "
               f"subject_id={draft_ok} AND event_kind='CONCLUSION_INITIAL'")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_ok}/conclusion/commit",
                  commit_body())
after = h.sql("SELECT COUNT(*) FROM lifecycle_events WHERE "
              f"subject_id={draft_ok} AND event_kind='CONCLUSION_INITIAL'")
h.check("LC-27 re-commit on ACTIVE contract refused atomically (no new "
        "event)", s == 409 and before == after == "1", f"{s} {before}->{after}")

# LC-02 / LC-26: proposed-hash change after READY voids the commit;
# LC-26 counter-example A: a dependency change after READY is caught by
# the in-lock re-read of the dependency set.
draft_hash = draft_contract("hash")
inst = issue_explanation(draft_hash, f"CONCL:{draft_hash}")
h.sql("UPDATE document_instances SET content_snapshot=JSON_SET("
      "content_snapshot, '$.proposed_terms_hash', '" + HASH_B + "') "
      f"WHERE id={inst['id']}")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_hash}/conclusion/commit",
                  commit_body(final_content_hash=HASH_A))
h.check("LC-02/LC-26 proposed hash changed after READY -> commit refused "
        "in-lock", s == 409, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_hash}/conclusion/commit",
                  commit_body(final_content_hash=HASH_B))
h.check("LC-26 commit with the re-read (current) hash succeeds",
        s == 200 and b["routed"] == "COMMITTED", f"{s} {b}")

draft_dep = draft_contract("dep")
issue_explanation(draft_dep, f"CONCL:{draft_dep}")
s, guard = svc.call("POST", f"{G105}/dependency-guards/ensure",
                    {"target_type": "LEGAL_BASELINE", "target_id": 770001})
h.require("LC-26 fixture: dependency guard ensured", s == 201, f"{s} {guard}")
guard_version = int(h.sql("SELECT version FROM dependency_object_guards "
                          f"WHERE guard_id={guard['guard_id']}"))
deps = [{"guard_id": guard["guard_id"], "expected_version": guard_version}]
s, b = manager.call("POST", f"{G105}/dependency-guards/{guard['guard_id']}/touch",
                    {"contract_ids": [draft_dep]})
h.require("LC-26 fixture: dependency touched after READY", s == 200, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/contracts/{draft_dep}/conclusion/commit",
                  commit_body(dependencies=deps))
h.check("LC-26 counter-example A: dependency changed after READY -> "
        "in-lock re-read refuses the commit", s == 409, f"{s} {b}")
row = h.sql(f"SELECT status FROM management_contracts WHERE id={draft_dep}")
h.check("LC-26 counter-example A: contract remains DRAFT", row == "DRAFT", row)

# ------------------------------------------------- review isolation (3.4)
ver2 = int(h.sql("SELECT id FROM contract_terms_versions "
                 f"WHERE contract_id={CONTRACT_ID} ORDER BY id LIMIT 1"))
s, b = manager.call("POST", f"{G105}/versions/{ver2}/review-isolation",
                    {"reason": "等価性審査中"})
h.check("LC-31 layer-2 isolation opens (block_registry VERSION guard)",
        s == 201 and b["is_blocked"] is True, f"{s} {b}")
blocked = h.sql("SELECT is_blocked FROM block_registry WHERE "
                f"target_type='VERSION' AND target_id={ver2}")
h.check("LC-31 block_registry shows the version blocked",
        blocked == "1", blocked)
# Layer-1 differential: settlement generation for a fresh contract whose
# only version is the isolated one must now hit the consumption block.
iso_contract = h.clone_contract("iso")
h.sql("INSERT INTO contract_terms_versions (tenant_id, contract_id, "
      "terms_version, terms_snapshot, effective_from, version_status, "
      "created_by, updated_by, created_actor_type) SELECT tenant_id, "
      f"{iso_contract}, 1, terms_snapshot, effective_from, 'EFFECTIVE', 4, 4, "
      f"'USER' FROM contract_terms_versions WHERE id={ver2}")
iso_ver = int(h.sql("SELECT id FROM contract_terms_versions "
                    f"WHERE contract_id={iso_contract}"))
s, b = manager.call("POST", f"{G105}/versions/{iso_ver}/review-isolation",
                    {"reason": "層1検証"})
h.sql(f"INSERT INTO owner_settlements (tenant_id, settlement_code, management_contract_id, settlement_month, cutoff_date, opening_available_balance, collected_income, management_fee, approved_expenses, adjustment_amount, payable_amount, closing_available_balance, outstanding_expense_balance, calculation_snapshot, status, settlement_kind, created_by, updated_by) VALUES "
      f"(1, 'STL-B2-{uuid.uuid4().hex[:8]}', {iso_contract}, "
      "'2026-12-01', '2026-12-31', 0, 0, 0, 0, 0, 1000, 0, 0, '{}', "
      "'FINALIZED', 'REGULAR', 4, 4)")
iso_stl = int(h.sql("SELECT id FROM owner_settlements WHERE "
                    f"management_contract_id={iso_contract} ORDER BY id "
                    "DESC LIMIT 1"))
s2, gen_blocked = exec1.call(
    "POST", f"{G103}/settlements/{iso_stl}/generate-obligation")
h.check("LC-31 layer-1: fee/settlement generation refuses a "
        "VERSION_UNDER_REVIEW version (consumption block wired)",
        s2 == 409 and "VERSION_UNDER_REVIEW" in str(gen_blocked),
        f"{s2} {gen_blocked}")
s, b = manager.call("POST", f"{G105}/versions/{iso_ver}/review-isolation/release",
                    {"reason": "x", "equivalence_evidence_ref": "file:1"})
h.check("LC-31 release is executive-only (manager refused)",
        s == 403, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/versions/{iso_ver}/review-isolation/release",
                  {"reason": "等価性確認済み",
                   "equivalence_evidence_ref": "record:eq-1"})
h.check("LC-31 release only by equivalence confirmation (executive)",
        s == 200 and b["is_blocked"] is False, f"{s} {b}")
s2, gen_after = exec1.call(
    "POST", f"{G103}/settlements/{iso_stl}/generate-obligation")
h.check("LC-31 after release the version is consumable again",
        not (s2 == 409 and "VERSION_UNDER_REVIEW" in str(gen_after)),
        f"{s2} {gen_after}")
# Equivalence confirmation path (4.3) releases an isolation with an event.
s, b = exec1.call("POST", f"{G105}/versions/{ver2}/equivalence-confirmation",
                  {"agreement_at": "2026-11-30T13:30:00",
                   "agreeing_parties": ["OWNER", "MANAGER"],
                   "agreement_evidence_ref": "receipt:eq-conf",
                   "final_content_hash": HASH_A,
                   "equivalence_evidence": {"method": "FULL_COMPARISON"}})
h.check("LC-31/4.3 equivalence confirmation creates the event and releases "
        "the isolation", s == 200 and b["isolation_released"] is True,
        f"{s} {b}")
blocked = h.sql("SELECT is_blocked FROM block_registry WHERE "
                f"target_type='VERSION' AND target_id={ver2}")
h.check("LC-31 version 2 consumable after equivalence confirmation",
        blocked == "0", blocked)

# ---------------------------------------------------------------- ENDED 3.6
s, ev = manager.call("POST", f"{G105}/lifecycle-events", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": CONTRACT_ID,
    "event_kind": "TERMINATION_EFFECTIVE", "fact_at": "2026-11-20T10:00:00",
    "fact_precision": "DATETIME", "source": "MANUAL",
    "request_key": rk("teff"), "payload": {"end_kind": "EXPIRY", "basis_ref": "record:term-1", "qualification_ref": "record:qual-1"}})
h.require("LC-E11 fixture: TERMINATION_EFFECTIVE registered", s == 201,
          f"{s} {ev}")
ended_contract = h.clone_contract("ended")
s, ev2 = manager.call("POST", f"{G105}/lifecycle-events", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": ended_contract,
    "event_kind": "TERMINATION_EFFECTIVE", "fact_at": "2026-11-20T10:00:00",
    "fact_precision": "DATETIME", "source": "MANUAL",
    "request_key": rk("teff2"), "payload": {"end_kind": "EXPIRY", "basis_ref": "record:term-2", "qualification_ref": "record:qual-2"}})
h.require("LC-E11 fixture: second TERMINATION_EFFECTIVE registered",
          s == 201, f"{s} {ev2}")
s, b = exec1.call("POST",
                  f"{G105}/lifecycle-events/{ev2['id']}/ended-transition", {})
h.check("LC-E11 ENDED transition at TERMINATION_EFFECTIVE registration "
        "persists post-termination tasks in the same transaction",
        s == 200 and b["contract_status"] == "ENDED", f"{s} {b}")
tasks = h.sql("SELECT COUNT(*) FROM post_event_tasks WHERE "
              f"source_event_id={ev2['id']} AND "
              "task_kind='POST_TERMINATION_TASKS'")
h.check("LC-E11 post-termination task row persisted", tasks == "1", tasks)

# ------------------------------------------------------------- succession
successor = h.clone_party("succ")
nev_before = h.sql("SELECT COUNT(*) FROM lifecycle_events WHERE "
                   f"subject_id={CONTRACT_ID} AND event_kind='CONCLUSION_INITIAL'")
s, m1 = manager.call("POST", f"{G105}/succession-mappings", {
    "mapping_id": 910001, "contract_id": CONTRACT_ID,
    "predecessor_party_id": PARTY_ID, "successor_party_id": successor,
    "effective_from": "2026-12-01", "effective_precision": "DATE",
    "rights_scope": {"receivables": True}, "basis_ref": "record:succ-1"})
h.check("LC-05 succession mapping registered (no new contract / no new "
        "agreement event created)",
        s == 201 and m1["status"] == "REGISTERED", f"{s} {m1}")
nev = h.sql("SELECT COUNT(*) FROM lifecycle_events WHERE "
            f"subject_id={CONTRACT_ID} AND event_kind='CONCLUSION_INITIAL'")
h.check("LC-05 legal succession creates no CONCLUSION event",
        nev == nev_before, f"before={nev_before} after={nev}")
s, b = exec1.call("GET",
                  f"{G105}/contracts/{CONTRACT_ID}/payee-attribution?on=2026-11-15")
h.check("LC-06 attribution before effective_from stays with predecessor "
        "(history never rewritten)",
        s == 200 and b["payee_party_id"] == PARTY_ID
        and b["source"] == "CONTRACT", f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/succession-mappings/{m1['id']}/confirm", {})
h.check("PATCH-02-08 mapping confirm by executive (registrar is manager)",
        s == 200 and b["status"] == "CONFIRMED", f"{s} {b}")
s, b = exec1.call("GET",
                  f"{G105}/contracts/{CONTRACT_ID}/payee-attribution?on=2026-12-05")
h.check("LC-06 attribution from effective_from follows the CONFIRMED "
        "mapping", s == 200 and b["payee_party_id"] == successor
        and b["b16_exception_eligible"] is True, f"{s} {b}")
# registrar != confirmer (section 15): a mapping registered BY exec1
# cannot be confirmed by exec1.
s, m2 = exec1.call("POST", f"{G105}/succession-mappings", {
    "mapping_id": 910002, "contract_id": CONTRACT_ID,
    "predecessor_party_id": PARTY_ID,
    "basis_ref": "record:succ-2"})
h.require("LC-E05 fixture: second mapping registered by exec1", s == 201,
          f"{s} {m2}")
s, b = exec1.call("POST", f"{G105}/succession-mappings/{m2['id']}/confirm",
                  {"successor_party_id": successor})
h.check("LC-E05 succession confirm by the registrar is refused (15)",
        s == 422, f"{s} {b}")
s, b = exec1.call(
    "GET", f"{G105}/contracts/{CONTRACT_ID}/document-attribution?on=2026-12-05")
h.check("PATCH-04-07 new documents follow the mapping; issued ones are "
        "untouched", s == 200 and b["party_id"] == successor
        and b["issuance_held"] is False, f"{s} {b}")
# B16 exception needs BOTH the mapping and an ACTIVE successor destination.
dest_id = int(h.sql(
    "SELECT id FROM remittance_destinations WHERE tenant_id=1 "
    f"AND payee_party_id={successor} ORDER BY id LIMIT 1") or 0)
if not dest_id:
    h.sql("INSERT INTO remittance_destinations (tenant_id, payee_party_id, "
          "destination_version, bank_account_type, "
          "bank_account_number, bank_account_holder, status, "
          "effective_from, created_by, updated_by, "
          "created_actor_type) VALUES (1, " + str(successor) + ", 1, "
          "'ORDINARY', '1234567', '後継者', "
          "'PENDING_CONFIRMATION', '2026-12-01', 4, 4, 'USER')")
    dest_id = int(h.sql(
        "SELECT id FROM remittance_destinations WHERE tenant_id=1 "
        f"AND payee_party_id={successor} ORDER BY id LIMIT 1"))
s, b = exec1.call(
    "GET", f"{G105}/contracts/{CONTRACT_ID}/b16-exception-check"
    f"?on=2026-12-05&destination_id={dest_id}")
h.check("LC-07/LC-08 B16 exception refused while the new destination is "
        "not yet confirmed (both conditions required)",
        s == 200 and b["eligible"] is False, f"{s} {b}")
h.sql(f"UPDATE remittance_destinations SET status='ACTIVE' WHERE id={dest_id}")
s, b = exec1.call(
    "GET", f"{G105}/contracts/{CONTRACT_ID}/b16-exception-check"
    f"?on=2026-12-05&destination_id={dest_id}")
h.check("LC-07/LC-08 B16 exception eligible with CONFIRMED mapping + "
        "ACTIVE destination", s == 200 and b["eligible"] is True, f"{s} {b}")

# ------------------------------------------- execution blocks / successors
acct = int(h.sql("SELECT id FROM fund_accounts WHERE tenant_id=1 "
                 "ORDER BY id LIMIT 1"))
stl = int(h.sql("SELECT id FROM owner_settlements WHERE tenant_id=1 "
                f"AND management_contract_id={CONTRACT_ID} ORDER BY id "
                "LIMIT 1") or 0)
if not stl:
    h.sql(f"INSERT INTO owner_settlements (tenant_id, settlement_code, management_contract_id, settlement_month, cutoff_date, opening_available_balance, collected_income, management_fee, approved_expenses, adjustment_amount, payable_amount, closing_available_balance, outstanding_expense_balance, calculation_snapshot, status, settlement_kind, created_by, updated_by) VALUES "
          f"(1, 'STL-B2-{uuid.uuid4().hex[:8]}', {CONTRACT_ID}, "
          "'2026-11-01', '2026-11-30', 0, 0, 0, 0, 0, 100000, 0, 0, "
          "'{}', 'FINALIZED', 'REGULAR', 4, 4)")
    stl = int(h.sql("SELECT id FROM owner_settlements WHERE tenant_id=1 "
                    f"AND management_contract_id={CONTRACT_ID} ORDER BY id "
                    "LIMIT 1"))
obl_key = rk("obl")
h.sql("INSERT INTO remittance_obligations (tenant_id, settlement_id, "
      "payee_destination_id, destination_snapshot, amount, status, "
      "fund_account_id, idempotency_key, created_by, updated_by, "
      "created_actor_type) VALUES (1, " + str(stl) + ", " + str(dest_id) +
      ", '{}', 80000, 'INSTRUCTED', " + str(acct) + ", '" + obl_key +
      "', 4, 4, 'USER')")
obl = int(h.sql("SELECT id FROM remittance_obligations WHERE "
                f"idempotency_key='{obl_key}'"))
s, b = manager.call("POST", f"{G105}/execution-blocks/succession-risk",
                    {"contract_id": CONTRACT_ID, "basis_ref": "record:risk-1"})
h.check("PATCH-03-02 succession-risk registration blocks every unfinished "
        "obligation (two-layer hold)",
        s == 201 and b["blocked_obligations"] >= 1, f"{s} {b}")
s, b = exec1.call("GET",
                  f"{G105}/obligations/{obl}/execution-gate?gate=EXECUTE")
h.check("PATCH-03-02 gate EXECUTE closed while a block is ACTIVE",
        s == 200 and b["allowed"] is False, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/obligations/{obl}/successor",
                  {"idempotency_key": rk("succ")})
h.check("PATCH-03-02 INSTRUCTED successor requires a determined result "
        "first", s == 422, f"{s} {b}")
# Identity-establishment separation: an unconfirmed-succession block
# bars even identity establishment.
h.sql("INSERT INTO execution_blocks (tenant_id, block_id, obligation_id, "
      "reason, status, basis_ref, set_by, set_at, created_by, updated_by, "
      "created_actor_type) VALUES (1, 920001, " + str(obl) + ", "
      "'SUCCESSION_UNCONFIRMED', 'ACTIVE', 'record:risk-2', 2, NOW(6), "
      "2, 2, 'USER')")
unc_block = int(h.sql("SELECT id FROM execution_blocks WHERE "
                      f"obligation_id={obl} AND "
                      "reason='SUCCESSION_UNCONFIRMED'"))
s, b = exec1.call("POST", f"{G105}/obligations/{obl}/successor",
                  {"idempotency_key": rk("succ2"),
                   "result_determination": {"outcome": "FAILED"},
                   "paid_amount": 30000})
h.check("PATCH-03-02 identity establishment barred while succession is "
        "unconfirmed (identity vs payment-execution separation)",
        s == 409, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/execution-blocks/{unc_block}/release",
                  {"reason": "承継確定書を確認"})
h.check("PATCH-03-02 block release by executive with reason",
        s == 200 and b["status"] == "RELEASED", f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/obligations/{obl}/successor",
                  {"idempotency_key": rk("succ3"),
                   "result_determination": {"outcome": "FAILED"},
                   "paid_amount": 30000})
h.check("PATCH-03-02 successor created for the remaining amount only, "
        "atomically with SUCCESSION_REPLACED",
        s == 201 and b["amount"] == 50000
        and b["predecessor_obligation_id"] == obl, f"{s} {b}")
succ_obl = b["id"] if s == 201 else -1
pred_status = h.sql(f"SELECT status FROM remittance_obligations WHERE id={obl}")
h.check("PATCH-03-02 predecessor closed as SUCCESSION_REPLACED",
        pred_status == "SUCCESSION_REPLACED", pred_status)
s, b = exec1.call("GET",
                  f"{G105}/obligations/{succ_obl}/execution-gate?gate=EXECUTE")
h.check("PATCH-03-02 remaining blocks carried to the successor atomically "
        "(still not executable)", s == 200 and b["allowed"] is False,
        f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/obligations/{obl}/successor",
                  {"idempotency_key": rk("succ4"),
                   "result_determination": {"outcome": "FAILED"},
                   "paid_amount": 0})
h.check("PATCH-03-02 a second successor is refused (predecessor UNIQUE)",
        s == 409, f"{s} {b}")
for blk in h.sql("SELECT GROUP_CONCAT(id) FROM execution_blocks WHERE "
                 f"obligation_id={succ_obl} AND status='ACTIVE'").split(","):
    if blk:
        exec1.call("POST", f"{G105}/execution-blocks/{int(blk)}/release",
                   {"reason": "全阻断解消"})
s, b = exec1.call("GET",
                  f"{G105}/obligations/{succ_obl}/execution-gate?gate=EXECUTE")
h.check("PATCH-03-02 execution allowed only after ALL blocks are released",
        s == 200 and b["allowed"] is True, f"{s} {b}")

# -------------------------------------------------------------- amendments
# Base contract: draft_ok was concluded above (ACTIVE, V1 from master).
amd_contract = draft_ok
base_snap = json.loads(h.sql(
    "SELECT terms_snapshot FROM contract_terms_versions WHERE "
    f"contract_id={amd_contract} AND terms_version=1"))
h.check("LC-04 fixture: V1 snapshot readable for amendment base",
        isinstance(base_snap, dict), str(base_snap)[:80])

def latest_snap(contract_id):
    return json.loads(h.sql(
        "SELECT terms_snapshot FROM contract_terms_versions WHERE "
        f"contract_id={contract_id} ORDER BY terms_version DESC LIMIT 1"))


def proposal(client, pid, change_type, after, date_="2026-12-10"):
    return client.call("POST", f"{G105}/amendment-proposals", {
        "proposal_id": pid, "contract_id": amd_contract,
        "change_type": change_type, "after_snapshot": after,
        "reason": "テスト変更", "planned_effective_date": date_})

after_sched = dict(base_snap, remittance_day=20)
s, p1 = proposal(manager, 930001, "SCHEDULE_TERMS", after_sched)
h.require("LC-04 fixture: proposal registered", s == 201, f"{s} {p1}")
s, b = exec1.call("POST", f"{G105}/amendment-proposals/{p1['id']}/review",
                  {"decision": "APPROVED"})
h.check("LC-04 review pre-creates the PENDING amendment",
        s == 200 and b["proposal_status"] == "PENDING_CREATED"
        and b["amendment_id"], f"{s} {b}")
amd1 = b["amendment_id"]
# The change re-explanation's proposed snapshot is the PENDING
# amendment's after_snapshot, rooted at EXPL-CHG:<amendment_id>.
_, _, ver_chg = h.ensure_active_template(manager, exec1, "EXPLANATION_CHANGE")
h.create_and_issue_doc(manager, exec1, "EXPLANATION_CHANGE", ver_chg,
                       amd_contract, PARTY_ID,
                       business_root_key=f"EXPL-CHG:{amd1}",
                       auto_link_evidence=False)
s, b = manager.call("POST", f"{G105}/contracts/{amd_contract}/amendments/commit",
                    {"proposal_ids": [p1["id"]],
                     "agreement_at": "2026-11-30T13:00:00",
                     "agreeing_parties": ["OWNER", "MANAGER"],
                     "agreement_evidence_ref": "receipt:chg-1",
                     "final_content_hash": HASH_A,
                     "effective_date": "2026-12-10"})
h.check("LC-33 amendment commit is executive-only (manager refused)",
        s == 403, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/contracts/{amd_contract}/amendments/commit",
                  {"proposal_ids": [p1["id"]],
                   "agreement_at": "2026-11-30T13:00:00",
                   "agreeing_parties": ["OWNER", "MANAGER"],
                   "agreement_evidence_ref": "receipt:chg-1",
                   "final_content_hash": HASH_A,
                   "effective_date": "2026-12-10"})
h.check("LC-04 amendment atomic commit succeeds with amendment_ids + "
        "amendment_version_map in the event payload",
        s == 200 and b["amendment_ids"] == [amd1]
        and str(amd1) in b["amendment_version_map"], f"{s} {b}")
chg_event = b["event_id"] if s == 200 else -1
s, b = exec1.call("GET",
                  f"{G105}/conclusion-events/{chg_event}/document-obligation")
h.check("PATCH-04-05 one merged document obligation per event "
        "(root CONCL:<event_id>, children preserved)",
        s == 200 and b["root"] == f"CONCL:{chg_event}"
        and b["amendment_ids"] == [amd1], f"{s} {b}")
new_snap = json.loads(h.sql(
    "SELECT terms_snapshot FROM contract_terms_versions WHERE "
    f"contract_id={amd_contract} ORDER BY terms_version DESC LIMIT 1"))
h.check("LC-04 new version carries the merged change (remittance_day=20)",
        new_snap.get("remittance_day") == 20, str(new_snap)[:120])

# LC-33 sub-scenario: FEE_TERMS second-person rule -- the PENDING
# creator (exec1 via review) cannot confirm their own FEE_TERMS change.
other_plan = h.sql("SELECT id FROM fee_plans WHERE id<>%d ORDER BY id "
                   "LIMIT 1" % int(base_snap.get("fee_plan_id") or 0))
after_fee = dict(latest_snap(amd_contract), fee_plan_id=int(other_plan))
s, p2 = proposal(manager, 930002, "FEE_TERMS", after_fee, "2026-12-15")
h.require("LC-33 fixture: FEE_TERMS proposal registered", s == 201,
          f"{s} {p2}")
s, b = exec1.call("POST", f"{G105}/amendment-proposals/{p2['id']}/review",
                  {"decision": "APPROVED"})
amd2 = b["amendment_id"] if s == 200 else -1
h.create_and_issue_doc(manager, exec1, "EXPLANATION_CHANGE", ver_chg,
                       amd_contract, PARTY_ID,
                       business_root_key=f"EXPL-CHG:{amd2}",
                       auto_link_evidence=False)
s, b = exec1.call("POST", f"{G105}/contracts/{amd_contract}/amendments/commit",
                  {"proposal_ids": [p2["id"]],
                   "agreement_at": "2026-11-30T13:00:00",
                   "agreeing_parties": ["OWNER", "MANAGER"],
                   "agreement_evidence_ref": "receipt:chg-2",
                   "final_content_hash": HASH_A,
                   "effective_date": "2026-12-15"})
h.check("LC-33 FEE_TERMS commit by the PENDING creator is refused "
        "(confirmed_by != created_by)", s == 422, f"{s} {b}")
s, b = exec2.call("POST", f"{G105}/contracts/{amd_contract}/amendments/commit",
                  {"proposal_ids": [p2["id"]],
                   "agreement_at": "2026-11-30T13:00:00",
                   "agreeing_parties": ["OWNER", "MANAGER"],
                   "agreement_evidence_ref": "receipt:chg-2",
                   "final_content_hash": HASH_A,
                   "effective_date": "2026-12-15"})
h.check("LC-33 FEE_TERMS commit by a different executive succeeds",
        s == 200, f"{s} {b}")
conf_by = h.sql("SELECT confirmed_by FROM management_contract_amendments "
                f"WHERE id={amd2}")
h.check("LC-33 CONFIRMED amendment's confirmed_by is a real second user",
        conf_by not in ("", "0"), conf_by)

# LC-32 sub-scenario: same-day multiple changes compose into ONE version.
after_a = dict(latest_snap(amd_contract), remittance_day=25)
after_b = dict(latest_snap(amd_contract), settlement_cutoff_day=15)
s, pa = proposal(manager, 930003, "SCHEDULE_TERMS", after_a, "2026-12-20")
s2, pb = proposal(manager, 930004, "SCHEDULE_TERMS", after_b, "2026-12-20")
h.require("LC-32 fixture: two same-day proposals registered",
          s == 201 and s2 == 201, f"{s} {pa} / {s2} {pb}")
exec1.call("POST", f"{G105}/amendment-proposals/{pa['id']}/review",
           {"decision": "APPROVED"})
exec1.call("POST", f"{G105}/amendment-proposals/{pb['id']}/review",
           {"decision": "APPROVED"})
pa_row = json.loads(h.sql("SELECT CONCAT('{\\\"amendment_id\\\":', "
                          "amendment_id, '}') FROM amendment_proposals "
                          f"WHERE id={pa['id']}"))
pb_row = json.loads(h.sql("SELECT CONCAT('{\\\"amendment_id\\\":', "
                          "amendment_id, '}') FROM amendment_proposals "
                          f"WHERE id={pb['id']}"))
for amd_id in (pa_row["amendment_id"], pb_row["amendment_id"]):
    h.create_and_issue_doc(manager, exec1, "EXPLANATION_CHANGE", ver_chg,
                           amd_contract, PARTY_ID,
                           business_root_key=f"EXPL-CHG:{amd_id}",
                           auto_link_evidence=False)
versions_before = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions "
    f"WHERE contract_id={amd_contract}"))
s, b = exec2.call("POST", f"{G105}/contracts/{amd_contract}/amendments/commit",
                  {"proposal_ids": [pa["id"], pb["id"]],
                   "agreement_at": "2026-11-30T13:00:00",
                   "agreeing_parties": ["OWNER", "MANAGER"],
                   "agreement_evidence_ref": "receipt:chg-3",
                   "final_content_hash": HASH_A,
                   "effective_date": "2026-12-20"})
versions_after = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions "
    f"WHERE contract_id={amd_contract}"))
h.check("LC-32 same-day multiple changes compose into exactly ONE new "
        "version (02 3.3 full rule)",
        s == 200 and versions_after == versions_before + 1, f"{s} {b}")
merged = json.loads(h.sql(
    "SELECT terms_snapshot FROM contract_terms_versions WHERE "
    f"contract_id={amd_contract} ORDER BY terms_version DESC LIMIT 1"))
h.check("LC-32 merged version carries both changes",
        merged.get("remittance_day") == 25
        and merged.get("settlement_cutoff_day") == 15, str(merged)[:120])

# LC-33/4.4: withdrawal cancels the PENDING amendment in the same
# transaction; no reverse amendment is created.
s, p3 = proposal(manager, 930005, "SCHEDULE_TERMS",
                 dict(latest_snap(amd_contract), remittance_day=28),
                 "2026-12-25")
exec1.call("POST", f"{G105}/amendment-proposals/{p3['id']}/review",
           {"decision": "APPROVED"})
p3_row = h.sql("SELECT amendment_id FROM amendment_proposals "
               f"WHERE id={p3['id']}")
s, b = exec1.call("POST", f"{G105}/amendment-proposals/{p3['id']}/review",
                  {"decision": "WITHDRAWN"})
amd3_status = h.sql("SELECT approval_status FROM "
                    "management_contract_amendments "
                    f"WHERE id={p3_row}")
h.check("LC-33/4.4 WITHDRAWN cancels the PENDING amendment in the same "
        "transaction", s == 200 and b["proposal_status"] == "WITHDRAWN"
        and amd3_status == "CANCELLED", f"{s} {b} / {amd3_status}")

# ----------------------------------------------------------------- renewal
ren_contract = h.clone_contract("ren")
ren_ver = int(h.sql("SELECT id FROM contract_terms_versions WHERE "
                    f"contract_id={CONTRACT_ID} ORDER BY id LIMIT 1"))
h.sql("INSERT INTO contract_terms_versions (tenant_id, contract_id, "
      "terms_version, terms_snapshot, effective_from, version_status, "
      "created_by, updated_by, created_actor_type) SELECT tenant_id, "
      f"{ren_contract}, 1, JSON_SET(terms_snapshot, '$.start_date', "
      "'2032-06-10', '$.end_date', '2032-06-20'), '2032-06-10', "
      f"'EFFECTIVE', 4, 4, 'USER' FROM contract_terms_versions "
      f"WHERE id={ren_ver}")
s, b = manager.call("POST", f"{G105}/renewals/extract",
                    {"as_of": "2032-06-01", "window_days": 30})
h.check("LC-E03 extraction reconciles: class counts sum to the mother set",
        s == 200 and b["total"] == b["mother_count"], f"{s} {b}")
identity = None
for ident, cid in (b["case_ids"] or {}).items():
    if ident.startswith(f"{ren_contract}:"):
        identity, ren_case_row = ident, cid
h.require("LC-E03 fixture: renewal case extracted for the fixture contract",
          identity is not None, str(b)[:200])
mother1 = b["mother_count"]
s, b2x = manager.call("POST", f"{G105}/renewals/extract",
                      {"as_of": "2032-06-01", "window_days": 30})
h.check("LC-E03 extraction re-run is idempotent (same mother set, no "
        "duplicate cases)", s == 200 and b2x["mother_count"] == mother1,
        f"{s} {b2x}")
ren_case = json.loads(h.sql(
    "SELECT CONCAT('{\\\"case_id\\\":', case_id, '}') FROM renewal_cases "
    f"WHERE id={ren_case_row}"))
s, g = manager.call("POST",
                    f"{G105}/renewal-cases/{ren_case_row}/generations",
                    {"generation_kind": "INITIAL_NOTICE",
                     "delivery_status": "DELIVERED"})
h.check("5.2 notice generation registered with root "
        "RENEWAL:<case_id>:<seq>", s == 201
        and g["business_root_key"] == f"RENEWAL:{ren_case['case_id']}:1",
        f"{s} {g}")
s, b = manager.call("POST",
                    f"{G105}/renewal-cases/{ren_case_row}/generations",
                    {"generation_kind": "INITIAL_NOTICE",
                     "delivery_status": "DELIVERED"})
h.check("5.2 generations are append-only (seq increments, never rewritten)",
        s == 201 and b["generation_seq"] == 2, f"{s} {b}")

h.create_and_issue_doc(manager, exec1, "EXPLANATION_INITIAL",
                       h.ensure_active_template(
                           manager, exec1, "EXPLANATION_INITIAL")[2],
                       ren_contract, PARTY_ID,
                       business_root_key=f"EXPL-RENEWAL:{ren_case['case_id']}",
                       auto_link_evidence=False)
s, b = exec1.call("POST", f"{G105}/renewal-cases/{ren_case_row}/commit", {
    "agreement_at": "2026-11-30T13:00:00",
    "agreeing_parties": ["OWNER", "MANAGER"],
    "agreement_evidence_ref": "receipt:ren-1",
    "final_content_hash": HASH_A, "branch": "A",
    "new_term": {"start_date": "2032-06-21", "end_date": "2033-06-20"},
    "receivable_clauses": [{
        "receivable_kind": "RENEWAL_ADMIN_FEE",
        "basis_terms_version_id": int(h.sql(
            "SELECT id FROM contract_terms_versions WHERE "
            f"contract_id={ren_contract} ORDER BY id LIMIT 1")),
        "basis_clause_ref": "clause:renewal-fee",
        "amount": 10000,
        "amount_derivation": {"base_amount": 5000, "quantity": 2}}],
    "post_steps": {"step6_successor_case": True,
                   "step7_notice_generation": True}})
h.check("LC-E03/5.3 renewal atomic commit reaches FULLY_CLOSED only via "
        "steps 6+7", s == 200 and b["case_status"] == "FULLY_CLOSED",
        f"{s} {b}")
ren_event = b["event_id"] if s == 200 else -1
nev = h.sql("SELECT COUNT(*) FROM lifecycle_events WHERE "
            f"subject_id={ren_contract} AND event_kind='CONCLUSION_RENEWAL'")
h.check("PATCH-04-06 exactly one CONCLUSION_RENEWAL is the normative "
        "identity", nev == "1", nev)
rcv = h.sql("SELECT id FROM owner_nonperiodic_receivables WHERE "
            "idempotency_key='owner-receivable:"
            f"{ren_contract}:{ren_event}:RENEWAL_ADMIN_FEE'")
h.check("5.7 receivable generated in the same transaction with the strict "
        "idempotency key form", bool(rcv), rcv)
ren_receivable = int(rcv) if rcv else -1

# 5.5 tacit renewal: unconfirmed -> escalation only.
tacit_case = h.sql("SELECT id FROM renewal_cases WHERE "
                   f"term_identity='{ren_contract}:2032-06-21:2033-06-20'")
tacit_case = int(tacit_case) if tacit_case else None
h.require("5.5 fixture: successor case exists", tacit_case is not None,
          "successor case missing")
s, b = exec1.call("POST", f"{G105}/renewal-cases/{tacit_case}/tacit-renewal",
                  {"confirmed": False})
h.check("LC-E05/5.5 unconfirmed tacit renewal escalates only (never "
        "presumed ended)", s == 200 and b["case_status"] == "ESCALATED"
        and b["event_id"] is None, f"{s} {b}")

# ------------------------------------------------------- 5.7 worked example
# Settlement payable capacity 30,000 (eligible fund balance) against a
# 50,000 receivable -> deduction 30,000, remaining 20,000 stays ACCRUED;
# the remainder is then extinguished by an evidenced direct payment.
w_contract = h.clone_contract("w57")
w_ver = int(h.sql("SELECT id FROM contract_terms_versions WHERE "
                  f"contract_id={w_contract} ORDER BY id LIMIT 1") or 0)
if not w_ver:
    h.sql("INSERT INTO contract_terms_versions (tenant_id, contract_id, "
          "terms_version, terms_snapshot, effective_from, version_status, "
          "created_by, updated_by, created_actor_type) SELECT tenant_id, "
          f"{w_contract}, 1, terms_snapshot, '2026-11-01', 'EFFECTIVE', "
          f"4, 4, 'USER' FROM contract_terms_versions WHERE id={ren_ver}")
    w_ver = int(h.sql("SELECT id FROM contract_terms_versions WHERE "
                      f"contract_id={w_contract} ORDER BY id LIMIT 1"))
w_acct = int(h.sql("SELECT id FROM fund_accounts WHERE tenant_id=1 "
                   "ORDER BY id LIMIT 1"))
svc.call("POST", f"{G105}/fund-accounts/{w_acct}/adjust-balance",
         {"delta": 30000, "basis_ref": "test:b2-w57"})
bal = int(h.sql("SELECT balance_amount FROM fund_accounts "
                f"WHERE id={w_acct}"))
h.sql(f"INSERT INTO owner_settlements (tenant_id, settlement_code, management_contract_id, settlement_month, cutoff_date, opening_available_balance, collected_income, management_fee, approved_expenses, adjustment_amount, payable_amount, closing_available_balance, outstanding_expense_balance, calculation_snapshot, status, settlement_kind, created_by, updated_by) VALUES "
      f"(1, 'STL-B2-{uuid.uuid4().hex[:8]}', {w_contract}, "
      "'2026-11-01', '2026-11-30', 0, 0, 0, 0, 0, 999999, 0, 0, '{}', "
      "'FINALIZED', 'REGULAR', 4, 4)")
w_stl = int(h.sql("SELECT id FROM owner_settlements WHERE "
                  f"management_contract_id={w_contract} ORDER BY id DESC "
                  "LIMIT 1"))
w_event = ren_event
h.sql("INSERT INTO owner_nonperiodic_receivables (tenant_id, contract_id, "
      "receivable_kind, basis_terms_version_id, basis_clause_ref, amount, "
      "amount_derivation, debtor_party_id, creditor, source_event_id, "
      "idempotency_key, status, recovered_amount, created_by, updated_by, "
      "created_actor_type) VALUES (1, " + str(w_contract) + ", "
      "'DAMAGE_REPAIR', " + str(w_ver) + ", 'clause:damage', 50000, "
      "'{\"base_amount\": 50000, \"quantity\": 1}', " + str(PARTY_ID) + ", "
      "'COMPANY', " + str(w_event) + ", 'owner-receivable:" + str(w_contract)
      + ":" + str(w_event) + ":DAMAGE_REPAIR', 'ACCRUED', 0, 4, 4, 'USER')")
w_rcv = int(h.sql("SELECT id FROM owner_nonperiodic_receivables WHERE "
                  f"contract_id={w_contract} ORDER BY id DESC LIMIT 1"))
s, b = exec1.call("POST", f"{G105}/receivables/{w_rcv}/apply-settlement",
                  {"settlement_id": w_stl, "fund_account_id": w_acct})
h.check("5.7 worked example: deduction is capped at the eligible balance "
        "30,000 of a 50,000 receivable",
        s == 200 and b["deduction"] == 30000, f"{s} {b} bal={bal}")
s, b = exec1.call("GET", f"{G105}/receivables/{w_rcv}")
h.check("5.7 worked example: remaining 20,000 stays ACCRUED (partial "
        "recovery preserved)", s == 200 and b["status"] == "ACCRUED"
        and b["recovered_amount"] == 30000
        and b["amount"] - b["recovered_amount"] == 20000, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/receivables/{w_rcv}/direct-payment",
                    {"amount": 20000, "fund_account_id": w_acct})
h.check("PATCH-03-04 direct payment without bank evidence is refused",
        s == 422, f"{s} {b}")
evidence, _digest = h.make_stored_file("b2-bank-evidence")
s, b = manager.call("POST", f"{G105}/receivables/{w_rcv}/direct-payment",
                    {"amount": 20000, "fund_account_id": w_acct,
                     "bank_evidence_ref": f"stored_file:{evidence}"})
h.check("5.7 worked example: evidenced direct payment extinguishes the "
        "remaining 20,000 -> SETTLED",
        s == 200 and b["status"] == "SETTLED" and b["remaining"] == 0,
        f"{s} {b}")
# Reversal: partial reversal restores ACCRUED and never rewrites the row.
s, b = exec1.call("POST", f"{G105}/receivables/{w_rcv}/reverse",
                  {"amount": 10000, "reversal_kind": "SETTLEMENT_DEDUCTION",
                   "idempotency_key": rk("rev")})
h.check("PATCH-03-04 reversal recorded via reversal_records (original "
        "row untouched)", s == 200 and b["recovered_amount"] == 40000,
        f"{s} {b}")
row = h.sql("SELECT CONCAT(status, '/', recovered_amount) FROM "
            f"owner_nonperiodic_receivables WHERE id={w_rcv}")
h.check("PATCH-03-04 receivable status stays ACCRUED after partial "
        "reversal (progress lives in recovered_amount)",
        row == "ACCRUED/40000", row)
s, b = exec1.call("POST", f"{G105}/receivables/{w_rcv}/reverse",
                  {"amount": 99999, "reversal_kind": "SETTLEMENT_DEDUCTION",
                   "idempotency_key": rk("rev2")})
h.check("PATCH-03-04 cumulative reversals never exceed the recovered "
        "amount", s == 422, f"{s} {b}")
svc.call("POST", f"{G105}/fund-accounts/{w_acct}/adjust-balance",
         {"delta": -30000, "basis_ref": "test:b2-w57-restore"})

h.finish()
