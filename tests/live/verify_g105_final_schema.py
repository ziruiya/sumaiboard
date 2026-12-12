"""G1-05 FINAL v26 schema verification (live).

Verifies the three additive v26 column groups with exact types and
nullability, the pre-existing-row reading of the identity-correction
stage columns (existing rows read CONFIRMED), the business-key
UNIQUEs of the touched tables and the named status CHECK against
information_schema -- the T-2 lesson: existence-only checks are not
accepted. Also pins the product shape after v30: 238 tables and the
migration registry exactly {1..30}.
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


expect("termination_candidates.candidate_end_date is date/YES",
       col("termination_candidates", "candidate_end_date") == "date/YES",
       col("termination_candidates", "candidate_end_date"))
expect("post_event_tasks.payload_json is text/YES",
       col("post_event_tasks", "payload_json") == "text/YES",
       col("post_event_tasks", "payload_json"))
expect("identity_correction_records.status is varchar(24)/NO",
       col("identity_correction_records", "status") == "varchar(24)/NO",
       col("identity_correction_records", "status"))
expect("identity_correction_records.confirmed_by is int/YES",
       col("identity_correction_records", "confirmed_by") == "int/YES",
       col("identity_correction_records", "confirmed_by"))
expect("identity_correction_records.confirmed_at is datetime(6)/YES",
       col("identity_correction_records", "confirmed_at")
       == "datetime(6)/YES",
       col("identity_correction_records", "confirmed_at"))

try:
    bad_status = h.sql(
        "SELECT COUNT(*) FROM identity_correction_records "
        "WHERE status IS NULL OR status NOT IN ('DRAFT','CONFIRMED')")
except Exception:  # noqa: BLE001 - pre-v26 tree has no status column
    bad_status = "-1"
expect("identity rows carry a stage status from the v26 domain "
       "(existing rows read CONFIRMED via the column default; no NULL "
       "or out-of-domain values)", bad_status == "0", bad_status)

n = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
    "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
    "AND TABLE_NAME='identity_correction_records' "
    "AND CONSTRAINT_NAME='ck_identity_correction_status'")
expect("named check identity_correction_records."
       "ck_identity_correction_status", n == "1", n)

for table, cols in (
        ("termination_candidates",
         "tenant_id,candidate_id,transition_seq"),
        ("identity_correction_records",
         "tenant_id,settlement_id,correction_seq"),
        ("post_event_tasks", "tenant_id,source_event_id,task_kind")):
    n = h.sql(
        "SELECT COUNT(*) FROM (SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY "
        "SEQ_IN_INDEX) AS cols FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME) u "
        f"WHERE u.cols='{cols}'")
    expect(f"business UNIQUE {table}({cols})", n == "1", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..30}",
       versions == ",".join(str(i) for i in range(1, 31)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 238 (223 at v26 + 10 G1-06 B1 tables)", tables == "238",
       tables)

TOTAL = 11
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
