"""G1-06 B4 v30 schema verification (live).

Verifies the B4 schema (spec section 7) against information_schema:
the two-layer opening attribution tables opening_fund_segments /
opening_allocations (7.4) with their business-key UNIQUEs and named
CHECKs, the per-account migration cutoff columns on fund_accounts
(7.2 / INV-A), the item-level evidence reference on
migration_batch_items (21.3), the completeness declaration column on
onboarding_import_jobs (7.6) and the generated opening identity on
expense_items (cross-batch F5/F7/F8 uniqueness). Also pins the
product shape after v30: 238 tables and the migration registry
exactly {1..30}. The expectations below are stated independently of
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
    ("opening_fund_segments", "fund_entry_id", "bigint/NO"),
    ("opening_fund_segments", "segment_key", "varchar(255)/NO"),
    ("opening_fund_segments", "purpose", "varchar(24)/NO"),
    ("opening_fund_segments", "contract_id", "bigint/YES"),
    ("opening_fund_segments", "amount", "bigint/NO"),
    ("opening_fund_segments", "status", "varchar(16)/NO"),
    ("opening_fund_segments", "basis_type", "varchar(32)/YES"),
    ("opening_fund_segments", "basis_key", "varchar(255)/YES"),
    ("opening_allocations", "segment_id", "bigint/NO"),
    ("opening_allocations", "ref_object_type", "varchar(24)/NO"),
    ("opening_allocations", "ref_object_id", "bigint/NO"),
    ("opening_allocations", "amount", "bigint/NO"),
    ("opening_allocations", "status", "varchar(16)/NO"),
    ("opening_allocations", "active_segment_key", "bigint/YES"),
    ("opening_allocations", "active_ref_key", "varchar(120)/YES"),
    ("fund_accounts", "migration_cutoff_date", "date/YES"),
    ("fund_accounts", "migration_cutoff_batch_id", "bigint/YES"),
    ("migration_batch_items", "evidence_file_id", "bigint/YES"),
    ("onboarding_import_jobs", "completeness_declaration", "json/YES"),
    ("expense_items", "opening_source_key", "varchar(160)/YES"),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected, actual)

UNIQUES = [
    ("opening_fund_segments", "tenant_id,fund_entry_id,segment_key"),
    ("opening_allocations", "tenant_id,active_segment_key"),
    ("opening_allocations", "tenant_id,active_ref_key"),
    ("expense_items", "tenant_id,opening_source_key"),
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

CHECKS = [
    ("opening_fund_segments", "ck_ofs_purpose"),
    ("opening_fund_segments", "ck_ofs_status"),
    ("opening_fund_segments", "ck_ofs_amount"),
    ("opening_allocations", "ck_oa_ref_type"),
    ("opening_allocations", "ck_oa_status"),
    ("opening_allocations", "ck_oa_amount"),
]

for table, check_name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{check_name}'")
    expect(f"named check {table}.{check_name}", n == "1", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..30}",
       versions == ",".join(str(i) for i in range(1, 31)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 238 (236 at v29 + 2 B4 tables)", tables == "238",
       tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS) + 2)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
