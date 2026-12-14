"""G1-06 B6 v32 schema verification (live).

Verifies the B6 migration v32 (build brief section 3.1, module A
ownership) against information_schema: operation_cases (spec 11.4),
parallel_runs / parallel_run_decisions / parallel_run_results
(spec 11.3), takeover_absorbed_identities (B6-C-7), and the three
takeover watermark columns on migration_batches. Also pins the
product shape after v32: 259 tables and the migration registry
exactly {1..34}. The expectations below are stated independently of
the migration code.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

FAILURES = []


def expect(name, condition, detail=""):
    if condition:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} :: {detail}")
        FAILURES.append(name)


def col(table, column):
    return h.sql(
        "SELECT CONCAT(COLUMN_TYPE, '/', IS_NULLABLE) FROM "
        "information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND COLUMN_NAME='{column}'")


COLUMN_SPECS = [
    ("operation_cases", "case_code", "varchar(32)/NO"),
    ("operation_cases", "case_type", "varchar(32)/NO"),
    ("operation_cases", "ref_object_type", "varchar(64)/NO"),
    ("operation_cases", "ref_object_id", "bigint/NO"),
    ("operation_cases", "owner_user_id", "int/NO"),
    ("operation_cases", "due_date", "date/YES"),
    ("operation_cases", "status", "varchar(16)/NO"),
    ("operation_cases", "closure_basis", "text/YES"),
    ("operation_cases", "go_live_impact", "varchar(16)/NO"),
    ("operation_cases", "customer_confirmation", "json/YES"),
    ("parallel_runs", "plan_id", "bigint/NO"),
    ("parallel_runs", "target_month", "varchar(7)/NO"),
    ("parallel_runs", "status", "varchar(16)/NO"),
    ("parallel_runs", "comparison_summary", "json/YES"),
    ("parallel_runs", "diff_items", "json/YES"),
    ("parallel_runs", "decision", "varchar(16)/YES"),
    ("parallel_runs", "decided_by", "int/YES"),
    ("parallel_runs", "decided_at", "datetime(6)/YES"),
    ("parallel_runs", "cutover_effective_date", "date/YES"),
    ("parallel_runs", "holds_execution_right", "tinyint/NO"),
    ("parallel_runs", "exec_right_key", "varchar(64)/YES"),
    ("parallel_run_decisions", "parallel_run_id", "bigint/NO"),
    ("parallel_run_decisions", "decision", "varchar(16)/NO"),
    ("parallel_run_decisions", "decided_by", "int/NO"),
    ("parallel_run_decisions", "decided_at", "datetime(6)/NO"),
    ("parallel_run_decisions", "effective_date", "date/YES"),
    ("parallel_run_decisions", "boundary_value", "datetime(6)/YES"),
    ("parallel_run_decisions", "reconciliation_hash", "varchar(64)/YES"),
    ("parallel_run_decisions", "qualification_snapshot", "json/YES"),
    ("parallel_run_decisions", "comparison_ref", "json/YES"),
    ("parallel_run_decisions", "note", "text/YES"),
    ("parallel_run_results", "parallel_run_id", "bigint/NO"),
    ("parallel_run_results", "target_month", "varchar(7)/NO"),
    ("parallel_run_results", "calc_kind", "varchar(32)/NO"),
    ("parallel_run_results", "input_snapshot_ref", "json/YES"),
    ("parallel_run_results", "result_json", "json/NO"),
    ("takeover_absorbed_identities", "batch_id", "bigint/NO"),
    ("takeover_absorbed_identities", "identity_kind", "varchar(24)/NO"),
    ("takeover_absorbed_identities", "identity_key", "varchar(191)/NO"),
    ("takeover_absorbed_identities", "source_ref", "varchar(191)/YES"),
    ("takeover_absorbed_identities", "absorbed_amount", "bigint/NO"),
    ("takeover_absorbed_identities", "status", "varchar(16)/NO"),
    ("takeover_absorbed_identities", "active_key", "varchar(255)/YES"),
    ("migration_batches", "takeover_boundary_at", "datetime(6)/YES"),
    ("migration_batches", "takeover_identity_digest", "varchar(64)/YES"),
    ("migration_batches", "takeover_absorbed_total", "bigint/YES"),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected,
           actual)

UNIQUES = [
    ("operation_cases", "tenant_id,case_code"),
    ("parallel_runs", "exec_right_key"),
    ("takeover_absorbed_identities", "active_key"),
]

for table, cols in UNIQUES:
    n = h.sql(
        "SELECT COUNT(*) FROM (SELECT GROUP_CONCAT(COLUMN_NAME "
        "ORDER BY SEQ_IN_INDEX) AS cols FROM "
        "information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME) u "
        f"WHERE u.cols='{cols}'")
    expect(f"business UNIQUE {table}({cols})", n == "1", n)

CHECKS = [
    ("operation_cases", "ck_oc_status"),
    ("operation_cases", "ck_oc_impact"),
    ("operation_cases", "ck_oc_type"),
    ("parallel_runs", "ck_pr_status"),
    ("takeover_absorbed_identities", "ck_tai_status"),
]

for table, check_name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{check_name}'")
    expect(f"named check {table}.{check_name}", n == "1", n)

GENERATED = [
    ("parallel_runs", "exec_right_key", "holds_execution_right"),
    ("takeover_absorbed_identities", "active_key", "ACTIVE"),
]

for table, column, marker in GENERATED:
    expr = h.sql(
        "SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND COLUMN_NAME='{column}' "
        "AND EXTRA LIKE '%STORED GENERATED%'")
    expect(f"generated column {table}.{column} keys on {marker}",
           marker in expr, expr)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..34}",
       versions == ",".join(str(i) for i in range(1, 35)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 259 (242 at v31 + 5 B6 tables)",
       tables == "259", tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS)
         + len(GENERATED) + 2)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
