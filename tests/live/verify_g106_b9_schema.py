"""G1-06 B9 v35 schema verification (live).

Verifies the B9 migration v35 (build brief road B, B9-C-10 partial
activation; acceptance record 15.2/15.4) against information_schema:
onboarding_plans.completion_report_file_id, the section 21.2 FILE_ID
reference for the onboarding completion report. The column type is
stated independently of the migration code: BIGINT (the type of the
existing FILE_ID columns referencing stored_files, e.g.
file_links.file_id and migration_batch_items.evidence_file_id),
nullable, no default. Also pins the product shape after v35:
259 tables (unchanged -- v35 adds a column, not a table) and the
migration registry exactly {1..35}.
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
    ('onboarding_plans', 'completion_report_file_id', 'bigint/YES'),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected,
           actual)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..35}",
       versions == ",".join(str(i) for i in range(1, 36)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 259 (v35 adds a column, not a table)",
       tables == "259", tables)

TOTAL = (len(COLUMN_SPECS) + 2)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
