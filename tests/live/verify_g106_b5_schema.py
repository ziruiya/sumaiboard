"""G1-06 B5 v31 schema verification (live).

Verifies the B5 migration v31 (build brief section 3, module A
ownership) against information_schema: the disposition record columns
on import_staging_rows (pre-ruling C-5), the dry-run report metadata
table import_dry_run_reports (C-6), the control snapshot table
import_control_snapshots (C-7), the procedure completion records
(C-2), the reconciliation report table (spec 10.3) and the
registration-revocation fields on the five master entity tables
(buildings / units / parties / management_contracts / leases, spec
9.5). Also pins the product shape after v31: 242 tables and the
migration registry exactly {1..31}. The expectations below are
stated independently of the migration code.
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
    ("import_staging_rows", "disposition_by", "int/YES"),
    ("import_staging_rows", "disposition_at", "datetime(6)/YES"),
    ("import_staging_rows", "disposition_note", "text/YES"),
    ("import_staging_rows", "disposition_target_codes", "json/YES"),
    ("import_dry_run_reports", "job_id", "bigint/NO"),
    ("import_dry_run_reports", "version", "int/NO"),
    ("import_dry_run_reports", "report_hash", "char(64)/NO"),
    ("import_dry_run_reports", "report_file_id", "bigint/YES"),
    ("import_dry_run_reports", "summary", "json/YES"),
    ("import_control_snapshots", "job_id", "bigint/NO"),
    ("import_control_snapshots", "batch_id", "bigint/YES"),
    ("import_control_snapshots", "snapshot_kind", "varchar(24)/NO"),
    ("import_control_snapshots", "version", "int/NO"),
    ("import_control_snapshots", "computed_at", "datetime(6)/NO"),
    ("import_control_snapshots", "basis", "json/YES"),
    ("import_control_snapshots", "amounts", "json/YES"),
    ("import_control_snapshots", "snapshot_hash", "char(64)/NO"),
    ("procedure_completion_records", "procedure_kind",
     "varchar(32)/NO"),
    ("procedure_completion_records", "target_ref", "varchar(191)/NO"),
    ("procedure_completion_records", "job_id", "bigint/YES"),
    ("procedure_completion_records", "batch_id", "bigint/YES"),
    ("procedure_completion_records", "performed_by", "int/YES"),
    ("procedure_completion_records", "completed_at",
     "datetime(6)/NO"),
    ("procedure_completion_records", "prerequisite_result",
     "json/YES"),
    ("import_reconciliation_reports", "job_id", "bigint/NO"),
    ("import_reconciliation_reports", "batch_id", "bigint/YES"),
    ("import_reconciliation_reports", "version", "int/NO"),
    ("import_reconciliation_reports", "fact_version", "json/YES"),
    ("import_reconciliation_reports", "fact_version_hash",
     "char(64)/NO"),
    ("import_reconciliation_reports", "report_hash", "char(64)/NO"),
    ("import_reconciliation_reports", "report_file_id", "bigint/YES"),
    ("import_reconciliation_reports", "result", "json/YES"),
    ("import_reconciliation_reports", "confirmed_by", "int/YES"),
    ("import_reconciliation_reports", "confirmed_at",
     "datetime(6)/YES"),
] + [
    (table, column, expected)
    for table in ("buildings", "units", "parties",
                  "management_contracts", "leases")
    for column, expected in (
        ("registration_revoked_at", "datetime(6)/YES"),
        ("registration_revoked_by", "int/YES"),
        ("registration_revoked_reason", "varchar(255)/YES"))
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected,
           actual)

UNIQUES = [
    ("import_dry_run_reports", "tenant_id,job_id,version"),
    ("import_control_snapshots",
     "tenant_id,job_id,snapshot_kind,version"),
    ("import_reconciliation_reports", "tenant_id,job_id,version"),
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
    ("import_control_snapshots", "ck_ics_kind"),
    ("procedure_completion_records", "ck_pcr_kind"),
]

for table, check_name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{check_name}'")
    expect(f"named check {table}.{check_name}", n == "1", n)

n = h.sql(
    "SELECT COUNT(*) FROM information_schema.STATISTICS "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME='procedure_completion_records' "
    "AND INDEX_NAME='idx_pcr_lookup'")
expect("index procedure_completion_records.idx_pcr_lookup exists",
       n == "3", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..31}",
       versions == ",".join(str(i) for i in range(1, 32)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 242 (238 at v30 + 4 B5 tables)",
       tables == "242", tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS) + 3)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
