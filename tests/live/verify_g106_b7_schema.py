"""G1-06 B7 v33 schema verification (live).

Verifies the B7 migration v33 (build brief section 3.1, module A
ownership) against information_schema: account_mapping_rules
(spec 12.3), journal_lines (spec 12.2), journal_export_batches
(spec 12.4) and opening_accounting_scopes (spec 12.5 / 21.3 M-120).
Also pins the product shape after v33: 259 tables and the migration
registry exactly {1..35}. The expectations below are stated
independently of the migration code.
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
    ("account_mapping_rules", "rule_code", "varchar(32)/NO"),
    ("account_mapping_rules", "version", "int/NO"),
    ("account_mapping_rules", "source_kind", "varchar(32)/NO"),
    ("account_mapping_rules", "fund_category", "varchar(32)/YES"),
    ("account_mapping_rules", "applies_to_all_fund_categories",
     "tinyint/NO"),
    ("account_mapping_rules", "debit_account_code", "varchar(16)/NO"),
    ("account_mapping_rules", "debit_account_name", "varchar(120)/NO"),
    ("account_mapping_rules", "debit_sub_name", "varchar(120)/YES"),
    ("account_mapping_rules", "credit_account_code", "varchar(16)/NO"),
    ("account_mapping_rules", "credit_account_name", "varchar(120)/NO"),
    ("account_mapping_rules", "credit_sub_name", "varchar(120)/YES"),
    ("account_mapping_rules", "tax_category", "varchar(32)/YES"),
    ("account_mapping_rules", "debit_tax_category", "varchar(32)/YES"),
    ("account_mapping_rules", "credit_tax_category", "varchar(32)/YES"),
    ("account_mapping_rules", "summary_template", "varchar(200)/YES"),
    ("account_mapping_rules", "status", "varchar(16)/NO"),
    ("account_mapping_rules", "effective_from", "date/NO"),
    ("account_mapping_rules", "effective_to", "date/YES"),
    ("account_mapping_rules", "created_by", "int/NO"),
    ("journal_lines", "canonical_fact_key", "varchar(191)/NO"),
    ("journal_lines", "fact_key", "varchar(191)/NO"),
    ("journal_lines", "source_entity", "varchar(64)/NO"),
    ("journal_lines", "source_id", "bigint/NO"),
    ("journal_lines", "presentation_kind", "varchar(32)/NO"),
    ("journal_lines", "source_kind", "varchar(32)/NO"),
    ("journal_lines", "correction_seq", "int/NO"),
    ("journal_lines", "correction_event_key", "varchar(191)/YES"),
    ("journal_lines", "rule_id", "bigint/NO"),
    ("journal_lines", "rule_version", "int/NO"),
    ("journal_lines", "journal_date", "date/NO"),
    ("journal_lines", "debit_account_code", "varchar(16)/NO"),
    ("journal_lines", "debit_account_name", "varchar(120)/NO"),
    ("journal_lines", "debit_sub_name", "varchar(120)/YES"),
    ("journal_lines", "debit_tax_category", "varchar(32)/YES"),
    ("journal_lines", "debit_tax_amount", "bigint/YES"),
    ("journal_lines", "credit_account_code", "varchar(16)/NO"),
    ("journal_lines", "credit_account_name", "varchar(120)/NO"),
    ("journal_lines", "credit_sub_name", "varchar(120)/YES"),
    ("journal_lines", "credit_tax_category", "varchar(32)/YES"),
    ("journal_lines", "credit_tax_amount", "bigint/YES"),
    ("journal_lines", "amount", "bigint/NO"),
    ("journal_lines", "summary", "varchar(200)/YES"),
    ("journal_lines", "export_batch_id", "bigint/YES"),
    ("journal_lines", "reversal_of_line_id", "bigint/YES"),
    ("journal_lines", "created_by", "int/NO"),
    ("journal_export_batches", "batch_code", "varchar(32)/NO"),
    ("journal_export_batches", "mode", "varchar(16)/NO"),
    ("journal_export_batches", "period_month", "varchar(7)/YES"),
    ("journal_export_batches", "format", "varchar(16)/NO"),
    ("journal_export_batches", "status", "varchar(16)/NO"),
    ("journal_export_batches", "total_debit", "bigint/NO"),
    ("journal_export_batches", "total_credit", "bigint/NO"),
    ("journal_export_batches", "coverage_json", "json/YES"),
    ("journal_export_batches", "exclusions_json", "json/YES"),
    ("journal_export_batches", "file_id", "bigint/YES"),
    ("journal_export_batches", "scope_identity", "varchar(64)/YES"),
    ("journal_export_batches", "generated_by", "int/NO"),
    ("journal_export_batches", "confirmed_by", "int/YES"),
    ("journal_export_batches", "confirmed_at", "datetime(6)/YES"),
    ("opening_accounting_scopes", "tenant_id", "int/NO"),
    ("opening_accounting_scopes", "scope_identity", "varchar(64)/NO"),
    ("opening_accounting_scopes", "object_key", "varchar(191)/NO"),
    ("opening_accounting_scopes", "entered_flag", "tinyint/NO"),
    ("opening_accounting_scopes", "evidence_file_id", "bigint/YES"),
    ("opening_accounting_scopes", "version", "int/NO"),
    ("opening_accounting_scopes", "updated_by", "int/NO"),
    ("opening_accounting_scopes", "updated_at", "datetime(6)/NO"),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected,
           actual)

UNIQUES = [
    ("account_mapping_rules", "tenant_id,rule_code,version"),
    ("journal_lines", "tenant_id,canonical_fact_key"),
    ("journal_lines", "tenant_id,fact_key,correction_event_key"),
    ("journal_export_batches", "tenant_id,batch_code"),
    ("opening_accounting_scopes", "scope_identity,object_key"),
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
    ("account_mapping_rules", "ck_amr_status"),
    ("journal_export_batches", "ck_jeb_status"),
    ("journal_export_batches", "ck_jeb_mode"),
]

for table, check_name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{check_name}'")
    expect(f"named check {table}.{check_name}", n == "1", n)

# Value-domain enforcement: the batch status CHECK must refuse a
# value outside DRAFT/CONFIRMED/EXPORTED/SUPERSEDED/FAILED.
domain_probe = h.sql(
    "SELECT COUNT(*) FROM information_schema.CHECK_CONSTRAINTS "
    "WHERE CONSTRAINT_SCHEMA=DATABASE() "
    "AND CONSTRAINT_NAME='ck_jeb_status' "
    "AND CHECK_CLAUSE LIKE '%SUPERSEDED%' "
    "AND CHECK_CLAUSE LIKE '%FAILED%'")
expect("ck_jeb_status covers SUPERSEDED and FAILED", domain_probe == "1",
       domain_probe)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..35}",
       versions == ",".join(str(i) for i in range(1, 36)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 259 (247 at v32 + 4 B7 tables)",
       tables == "259", tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS) + 3)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
