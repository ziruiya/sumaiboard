"""G1-06 B3 v29 schema verification (live).

Verifies the B3 table (migration_obligation_notes, spec 6.3 / M-032)
against information_schema with exact column types / nullability, the
business-key UNIQUE and the named CHECKs, plus the guarded-add
columns: management_contracts.remittance_destination_id (coordinator
pre-ruling 1) and migration_obligation_note_id on the three M-032
domain record tables (pre-ruling 2). Also pins the product shape
after v30: 238 tables and the migration registry exactly {1..30}.
The expectations below are stated independently of the migration
code.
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
    ("migration_obligation_notes", "target_type", "varchar(24)/NO"),
    ("migration_obligation_notes", "target_id", "bigint/NO"),
    ("migration_obligation_notes", "obligation_type", "varchar(48)/NO"),
    ("migration_obligation_notes", "status", "varchar(16)/NO"),
    ("migration_obligation_notes", "evidence_ref", "varchar(255)/YES"),
    ("migration_obligation_notes", "due_date", "date/YES"),
    ("migration_obligation_notes", "assignee_user_id", "int/YES"),
    ("migration_obligation_notes", "domain_record_type", "varchar(32)/YES"),
    ("migration_obligation_notes", "domain_record_id", "bigint/YES"),
    ("migration_obligation_notes", "job_id", "bigint/NO"),
    ("migration_obligation_notes", "staging_row_id", "bigint/YES"),
    ("migration_obligation_notes", "closed_at", "datetime(6)/YES"),
    ("management_contracts", "remittance_destination_id", "bigint/YES"),
    ("document_instances", "migration_obligation_note_id", "bigint/YES"),
    ("renewal_cases", "migration_obligation_note_id", "bigint/YES"),
    ("termination_cases", "migration_obligation_note_id", "bigint/YES"),
]

for table, column, expected in COLUMN_SPECS:
    actual = col(table, column)
    expect(f"{table}.{column} is {expected}", actual == expected, actual)

UNIQUES = [
    ("migration_obligation_notes", "tenant_id,staging_row_id"),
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
    ("migration_obligation_notes", "ck_mon_target"),
    ("migration_obligation_notes", "ck_mon_status"),
    ("migration_obligation_notes", "ck_mon_domain"),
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
expect("table count is 238 (235 at v28 + 1 B3 table)", tables == "238",
       tables)

TOTAL = (len(COLUMN_SPECS) + len(UNIQUES) + len(CHECKS) + 2)
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
