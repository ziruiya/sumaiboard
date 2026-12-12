"""G1-06 B1 v27 schema verification (live).

Verifies the ten B1 tables against information_schema with exact
column types / nullability, the business-key UNIQUEs and the named
CHECKs -- the T-2 lesson: existence-only checks are not accepted.
Also pins the product shape after v28: 235 tables and the migration
registry exactly {1..28}. The expectations below are stated
independently of the migration code (spec sections 1.2 / 1.3 / 2.1 /
2.2 / 2.5 as the source).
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


# (table, column, expected "type/nullability")
COLUMN_SPECS = [
    ("onboarding_plans", "plan_code", "varchar(32)/NO"),
    ("onboarding_plans", "customer_name", "varchar(200)/NO"),
    ("onboarding_plans", "cutoff_date", "date/NO"),
    ("onboarding_plans", "first_open_month", "date/NO"),
    ("onboarding_plans", "required_scopes", "json/NO"),
    ("onboarding_plans", "status", "varchar(24)/NO"),
    ("onboarding_plans", "approved_by", "int/YES"),
    ("onboarding_plans", "approved_at", "datetime(6)/YES"),
    ("job_executions", "execution_id", "varchar(36)/NO"),
    ("job_executions", "job_kind", "varchar(32)/NO"),
    ("job_executions", "job_ref", "varchar(64)/NO"),
    ("job_executions", "idempotency_key", "varchar(191)/NO"),
    ("job_executions", "attempt_no", "int/NO"),
    ("job_executions", "status", "varchar(16)/NO"),
    ("job_executions", "progress_done", "bigint/NO"),
    ("job_executions", "progress_total", "bigint/NO"),
    ("job_executions", "started_at", "datetime(6)/YES"),
    ("job_executions", "finished_at", "datetime(6)/YES"),
    ("job_executions", "result_summary", "json/YES"),
    ("job_executions", "error_detail", "text/YES"),
    ("job_executions", "posting_generation", "int/YES"),
    ("job_executions", "worker_connection_id", "bigint/YES"),
    ("source_namespaces", "source_system", "varchar(64)/NO"),
    ("source_namespaces", "name", "varchar(64)/NO"),
    ("source_namespaces", "description", "text/YES"),
    ("source_namespaces", "status", "varchar(16)/NO"),
    ("source_namespaces", "registered_by", "int/YES"),
    ("onboarding_import_jobs", "job_code", "varchar(32)/NO"),
    ("onboarding_import_jobs", "plan_id", "bigint/NO"),
    ("onboarding_import_jobs", "track", "varchar(16)/NO"),
    ("onboarding_import_jobs", "source_system", "varchar(64)/NO"),
    ("onboarding_import_jobs", "source_namespace", "varchar(64)/NO"),
    ("onboarding_import_jobs", "source_description", "text/NO"),
    ("onboarding_import_jobs", "cutoff_date", "date/YES"),
    ("onboarding_import_jobs", "first_open_month", "date/YES"),
    ("onboarding_import_jobs", "template_code", "varchar(32)/NO"),
    ("onboarding_import_jobs", "template_version", "int/NO"),
    ("onboarding_import_jobs", "mapping_profile_id", "bigint/YES"),
    ("onboarding_import_jobs", "mapping_version", "int/YES"),
    ("onboarding_import_jobs", "status", "varchar(24)/NO"),
    ("onboarding_import_jobs", "file_set", "json/NO"),
    ("onboarding_import_jobs", "declared_totals", "json/YES"),
    ("onboarding_import_jobs", "approval_package_hash", "char(64)/YES"),
    ("onboarding_import_jobs", "posting_generation", "int/NO"),
    ("onboarding_import_jobs", "origin_job_id", "bigint/YES"),
    ("onboarding_import_jobs", "requested_by", "int/YES"),
    ("onboarding_import_jobs", "prechecked_by", "int/YES"),
    ("onboarding_import_jobs", "validated_by", "int/YES"),
    ("onboarding_import_jobs", "posted_by", "int/YES"),
    ("onboarding_import_jobs", "result_summary", "json/YES"),
    ("import_staging_rows", "job_id", "bigint/NO"),
    ("import_staging_rows", "file_seq", "int/NO"),
    ("import_staging_rows", "sheet_kind", "varchar(32)/NO"),
    ("import_staging_rows", "row_no", "int/NO"),
    ("import_staging_rows", "source_record_key", "varchar(191)/NO"),
    ("import_staging_rows", "object_category", "varchar(32)/YES"),
    ("import_staging_rows", "raw_payload", "json/NO"),
    ("import_staging_rows", "normalized_payload", "json/YES"),
    ("import_staging_rows", "payload_hash", "char(64)/NO"),
    ("import_staging_rows", "row_status", "varchar(24)/NO"),
    ("import_staging_rows", "disposition", "varchar(24)/YES"),
    ("import_staging_rows", "candidate_flag", "tinyint(1)/NO"),
    ("import_staging_rows", "superseded_by_row_id", "bigint/YES"),
    ("import_staging_rows", "target_entity_type", "varchar(32)/YES"),
    ("import_staging_rows", "target_entity_id", "bigint/YES"),
    ("import_staging_rows", "error_refs", "json/YES"),
    ("import_errors", "job_id", "bigint/NO"),
    ("import_errors", "staging_row_id", "bigint/YES"),
    ("import_errors", "error_code", "varchar(48)/NO"),
    ("import_errors", "severity", "varchar(16)/NO"),
    ("import_errors", "message", "varchar(500)/NO"),
    ("import_errors", "detail", "json/YES"),
    ("master_source_registry", "source_identity_key", "varchar(320)/NO"),
    ("master_source_registry", "target_entity_type", "varchar(32)/NO"),
    ("master_source_registry", "target_entity_id", "bigint/NO"),
    ("master_source_registry", "initial_payload_hash", "char(64)/NO"),
    ("master_source_registry", "status", "varchar(16)/NO"),
    ("master_source_registry", "job_id", "bigint/NO"),
    ("master_source_registry", "registered_at", "datetime(6)/NO"),
    ("master_source_corrections", "root_registry_id", "bigint/NO"),
    ("master_source_corrections", "correction_seq", "int/NO"),
    ("master_source_corrections", "kind", "varchar(16)/NO"),
    ("master_source_corrections", "before_payload_hash", "char(64)/YES"),
    ("master_source_corrections", "after_payload_hash", "char(64)/NO"),
    ("master_source_corrections", "job_id", "bigint/NO"),
    ("posting_receipts", "job_id", "bigint/NO"),
    ("posting_receipts", "execution_id", "varchar(36)/NO"),
    ("posting_receipts", "registered_count", "int/NO"),
    ("posting_receipts", "idempotent_count", "int/NO"),
    ("posting_receipts", "restored_count", "int/NO"),
    ("posting_receipts", "total_count", "int/NO"),
    ("posting_receipts", "control_totals", "json/YES"),
    ("posting_receipts", "committed_at", "datetime(6)/NO"),
    ("import_evidence_archive", "job_id", "bigint/NO"),
    ("import_evidence_archive", "file_seq", "int/NO"),
    ("import_evidence_archive", "sheet_kind", "varchar(32)/NO"),
    ("import_evidence_archive", "row_no", "int/NO"),
    ("import_evidence_archive", "staging_row_id", "bigint/YES"),
    ("import_evidence_archive", "raw_payload", "json/NO"),
    ("import_evidence_archive", "payload_hash", "char(64)/NO"),
    ("import_evidence_archive", "target_entity_type", "varchar(32)/YES"),
    ("import_evidence_archive", "target_entity_id", "bigint/YES"),
    ("import_evidence_archive", "disposition_record", "json/YES"),
    ("import_evidence_archive", "archived_at", "datetime(6)/NO"),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected, actual)

UNIQUES = [
    ("onboarding_plans", "tenant_id,plan_code"),
    ("job_executions", "tenant_id,execution_id"),
    ("job_executions", "tenant_id,idempotency_key,attempt_no"),
    ("source_namespaces", "tenant_id,source_system,name"),
    ("onboarding_import_jobs", "tenant_id,job_code"),
    ("import_staging_rows", "tenant_id,job_id,file_seq,sheet_kind,row_no"),
    ("master_source_registry", "tenant_id,source_identity_key"),
    ("master_source_corrections", "tenant_id,root_registry_id,correction_seq"),
    ("posting_receipts", "tenant_id,execution_id"),
    ("import_evidence_archive", "tenant_id,job_id,file_seq,sheet_kind,row_no"),
]

for table, cols in UNIQUES:
    n = h.sql(
        "SELECT COUNT(*) FROM (SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY "
        "SEQ_IN_INDEX) AS cols FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME) u "
        f"WHERE u.cols='{cols}'")
    expect(f"business UNIQUE {table}({cols})", n == "1", n)

# The spec forbids a single-column UNIQUE on idempotency_key (1.3).
n = h.sql(
    "SELECT COUNT(*) FROM (SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY "
    "SEQ_IN_INDEX) AS cols FROM information_schema.STATISTICS "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='job_executions' "
    "AND NON_UNIQUE=0 GROUP BY INDEX_NAME) u "
    "WHERE u.cols='tenant_id,idempotency_key'")
expect("job_executions has no (tenant_id, idempotency_key) UNIQUE "
       "(spec 1.3 forbids the single-key unique)", n == "0", n)

CHECKS = [
    ("onboarding_plans", "ck_onboarding_plans_status"),
    ("job_executions", "ck_job_executions_status"),
    ("source_namespaces", "ck_source_namespaces_status"),
    ("onboarding_import_jobs", "ck_oij_track"),
    ("onboarding_import_jobs", "ck_oij_status"),
    ("master_source_registry", "ck_msr_status"),
    ("master_source_corrections", "ck_msc_kind"),
]

for table, check_name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{check_name}'")
    expect(f"named check {table}.{check_name}", n == "1", n)

# Legacy import_jobs untouched: it still exists with its legacy shape
# (id CHAR(36)) and none of the B1 columns leaked into it.
expect("legacy import_jobs.id remains char(36)",
       col("import_jobs", "id") == "char(36)/NO", col("import_jobs", "id"))
n = h.sql(
    "SELECT COUNT(*) FROM information_schema.COLUMNS "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='import_jobs' "
    "AND COLUMN_NAME='posting_generation'")
expect("legacy import_jobs has no B1 columns", n == "0", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..28}",
       versions == ",".join(str(i) for i in range(1, 29)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 235 (223 at v26 + 10 B1 tables)", tables == "235",
       tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS) + 5)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
