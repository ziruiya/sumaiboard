"""G1-06 B2 v28 schema verification (live).

Verifies the two B2 tables (import_templates / mapping_profiles,
spec 3.1 / 3.2) against information_schema with exact column types /
nullability, the business-key UNIQUEs and the named CHECKs, plus the
frozen section 2.2 party supplement columns and buildings.branch_id.
Also pins the product shape after v28: 235 tables and the migration
registry exactly {1..28}. The expectations below are stated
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
    ("import_templates", "template_code", "varchar(32)/NO"),
    ("import_templates", "template_version", "varchar(32)/NO"),
    ("import_templates", "eligibility", "varchar(16)/NO"),
    ("import_templates", "sheet_kinds", "json/YES"),
    ("import_templates", "dictionary", "json/YES"),
    ("import_templates", "description", "varchar(255)/YES"),
    ("mapping_profiles", "profile_code", "varchar(32)/NO"),
    ("mapping_profiles", "template_code", "varchar(32)/NO"),
    ("mapping_profiles", "template_version", "varchar(32)/NO"),
    ("mapping_profiles", "mapping", "json/NO"),
    ("mapping_profiles", "version", "int/NO"),
    ("mapping_profiles", "status", "varchar(16)/NO"),
    ("parties", "representative_name", "varchar(120)/YES"),
    ("parties", "invoice_registrant_number", "varchar(20)/YES"),
    ("parties", "remittance_account_holder", "varchar(200)/YES"),
    ("buildings", "branch_id", "bigint/YES"),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected, actual)

UNIQUES = [
    ("import_templates", "tenant_id,template_code,template_version"),
    ("mapping_profiles", "tenant_id,profile_code,version"),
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
    ("import_templates", "ck_import_templates_eligibility"),
    ("mapping_profiles", "ck_mapping_profiles_status"),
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
expect("migrations registry is exactly {1..28}",
       versions == ",".join(str(i) for i in range(1, 29)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 235 (233 at v27 + 2 B2 tables)", tables == "235",
       tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS) + 2)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
