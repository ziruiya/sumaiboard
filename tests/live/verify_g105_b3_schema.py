"""G1-05 B3 v22 schema verification (live, read-only).

Verifies the seven B3 tables, the PATCH-03-07 settlement snapshot
columns, business-key UNIQUEs and NAMED CHECKs against
information_schema -- the T-2 lesson: existence-only checks are not
accepted for this batch. Run against the B3 test stack with the same
environment as the live suites.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h
import schema_pin

h.guard_environment()

FAILURES = []


def expect(name, condition, detail=""):
    if condition:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} :: {detail}")
        FAILURES.append(name)


TABLES = ("termination_cases", "termination_case_items",
          "termination_candidates", "legal_determinations",
          "responsibility_transfers", "identity_correction_records",
          "owner_refund_executions")
for table in TABLES:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    expect(f"table exists: {table}", n == "1", n)

for col in ("end_event_id", "end_event_head_id", "effective_end_date",
            "terms_version_id"):
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
        "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='owner_settlements' "
        f"AND COLUMN_NAME='{col}'")
    expect(f"owner_settlements.{col} exists (PATCH-03-07)", n == "1", n)

UNIQUES = (
    ("termination_cases", "tenant_id,case_id"),
    ("termination_cases", "tenant_id,active_process_key"),
    ("termination_case_items", "tenant_id,case_id,item_key"),
    ("termination_candidates", "tenant_id,candidate_id,transition_seq"),
    ("legal_determinations", "tenant_id,determination_id"),
    ("responsibility_transfers", "tenant_id,transfer_id"),
    ("identity_correction_records", "tenant_id,settlement_id,correction_seq"),
    ("owner_refund_executions", "tenant_id,execution_key"),
    ("owner_refund_executions", "tenant_id,attempt_key"),
    ("owner_refund_executions", "tenant_id,active_obligation_key"),
)
for table, cols in UNIQUES:
    rows = h.sql(
        "SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) FROM "
        "information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 GROUP BY INDEX_NAME")
    expect(f"UNIQUE {table} ({cols})", cols in (rows or ""), rows)

CHECKS = (
    ("termination_cases", "ck_term_cases_status"),
    ("termination_cases", "ck_term_cases_subject"),
    ("termination_case_items", "ck_term_items_applicability"),
    ("termination_case_items", "ck_term_items_status"),
    ("termination_candidates", "ck_term_candidates_qualification"),
    ("legal_determinations", "ck_legal_det_status"),
    ("responsibility_transfers", "ck_resp_transfers_kind"),
    ("responsibility_transfers", "ck_resp_transfers_status"),
    ("owner_refund_executions", "ck_owner_refund_status"),
    ("owner_refund_executions", "ck_owner_refund_amounts"),
)
for table, name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{name}'")
    expect(f"named CHECK {name} on {table}", n == "1", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations complete and contiguous (registry-derived max)",
       schema_pin.migrations_complete(versions),
       f"registry_max={schema_pin.registry_max_version()} applied={versions}")

print(f"SUMMARY verify_g105_b3_schema: "
      f"{10 + 4 + len(UNIQUES) + len(CHECKS) + 1 - len(FAILURES)} PASS / "
      f"{len(FAILURES)} FAIL")
sys.exit(1 if FAILURES else 0)
