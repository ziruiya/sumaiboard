"""G1-03 B1 schema tests: fresh install, migration rerun idempotency,
and the stored-sample upgrade path (in the style of
tests/live/test_g102_migration.py).

Runs on the UMIDORI host against the isolated g103test stack
(127.0.0.1:18299, DB sb_g103). The upgrade phase restores the frozen
sample backup (/root/muse-backups-20261201-g1-03/sample-db-mallboard.sql.gz)
into scratch databases inside the SAME isolated test MySQL and boots the
candidate image against one of them. Exit code = number of failures.
"""
import gzip
import json
import re
import subprocess
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:18299"
COMPOSE = "/root/build/g103/docker-compose.g103test.yml"
BACKUP = "/root/muse-backups-20261201-g1-03/sample-db-mallboard.sql.gz"
FAILURES = []

NEW_TABLES = [
    "bank_csv_profiles", "utility_tariff_plans", "utility_meters",
    "meter_readings", "bank_statement_files", "bank_statement_lines",
    "bank_statement_line_parses", "bank_transactions",
    "bank_transaction_sources", "payment_attributions",
    "bank_evidence_lines", "fund_account_reconciliations",
    "expense_payment_instructions", "expense_payment_instruction_lines",
    "tenant_refund_records", "fund_transfer_instructions",
    "remittance_differences", "g103_cutover_transitions",
    "manual_fact_sources",  # RW-13 fixture alignment: v13 table.
]
ADDED_COLUMNS = [
    ("remittance_attempts", "attempt_amount"),
    ("month_closes", "origin_period_status"),
    ("month_closes", "origin_scope_ref"),
    ("fund_accounts", "remitter_code"),
    ("remittance_batches", "exposed_at"),
    ("remittance_batches", "exposed_by"),
    ("remittance_obligations", "fund_account_id"),
    ("remittance_obligations", "idempotency_key"),
    ("remittance_batches", "batch_status"),
    ("remittance_batches", "version_hash"),
    ("fund_accounts", "bank_name_kana"),
    ("fund_accounts", "remitter_name_kana"),
    ("bank_evidences", "recorded_by"),
    ("bank_evidences", "recorded_at"),
    ("bank_evidences", "summary"),
]
# Startup side effects that legitimately add rows on the upgrade boot:
# one audit event chain entry and the v6 through v14 migration records.
# G1-04 alignment: count the v14 migration record too; the RW-3 v15 and
# RW-4 v16 migration records raise the allowed diff to 11.
ALLOWED_COUNT_DIFFS = {"audit_events": 1, "audit_logs": 1,
                       "audit_outbox": 1, "rental_schema_migrations": 11}


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name
          + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def run(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                          **kw)


def compose_value(key):
    text = open(COMPOSE).read()
    match = re.search(rf"{key}: (.+)", text)
    return match.group(1).strip()


ROOT_PW = compose_value("MYSQL_ROOT_PASSWORD")
DB_PW = compose_value("DB_PASSWORD")


def sql(statement, db="sb_g103", root=False):
    user, pw = ("root", ROOT_PW) if root else ("sb_g103", DB_PW)
    proc = subprocess.run(
        ["docker", "exec", "g103test-mysql", "mysql", f"-u{user}",
         f"-p{pw}", db, "-N", "-e", statement],
        capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[:300])
    return proc.stdout.strip()


def sql_stdin(sql_text, db):
    proc = subprocess.run(
        ["docker", "exec", "-i", "g103test-mysql", "mysql", "-uroot",
         f"-p{ROOT_PW}", db], input=sql_text, capture_output=True,
        text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[:300])


def guard_environment():
    out = run("docker exec g103test-app printenv DEPLOYMENT_ID")
    deployment_id = out.stdout.strip()
    assert deployment_id == "sumaiboard-g103test", deployment_id
    assert sql("SELECT DATABASE()") == "sb_g103"
    print(f"environment guard OK: DEPLOYMENT_ID={deployment_id}, DB=sb_g103")


def wait_health(port, seconds=180):
    deadline = time.time() + seconds
    while time.time() < deadline:
        out = run(f"curl -s http://127.0.0.1:{port}/api/health")
        try:
            if json.loads(out.stdout).get("db") == "ok":
                return True
        except (ValueError, AttributeError):
            pass
        time.sleep(3)
    return False


guard_environment()

# --- fresh install ---------------------------------------------------------
table_count = int(sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"))
# RW-13 fixture alignment: include the v13 schema addition.
check("S01 fresh install has 166 tables", table_count == 166,
      str(table_count))
versions = sql("SELECT GROUP_CONCAT(version ORDER BY version) "
               "FROM rental_schema_migrations")
# RW-13 fixture alignment: include the v13 schema addition.
check("S02 migrations are exactly {1..16}",
      versions == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16", versions)
for table in NEW_TABLES:
    exists = sql(f"""SELECT COUNT(*) FROM information_schema.TABLES
                     WHERE TABLE_SCHEMA=DATABASE()
                       AND TABLE_NAME='{table}'""")
    check(f"S03 new table exists: {table}", exists == "1", exists)
for table, column in ADDED_COLUMNS:
    exists = sql(f"""SELECT COUNT(*) FROM information_schema.COLUMNS
                     WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'
                       AND COLUMN_NAME='{column}'""")
    check(f"S04 v6 column exists: {table}.{column}", exists == "1", exists)
generated = sql("""SELECT COUNT(*) FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA=DATABASE()
                     AND EXTRA LIKE '%GENERATED%'
                     AND TABLE_NAME IN ('fund_account_reconciliations',
                       'bank_statement_line_parses', 'payment_attributions',
                       'meter_readings')
                     AND COLUMN_NAME='current_key'""")
check("S05 current_key generated columns present (4 tables)",
      generated == "4", generated)
baseline = (sql("SELECT COUNT(*) FROM buildings"),
            sql("SELECT COUNT(*) FROM units"),
            sql("SELECT COUNT(*) FROM rent_charges"))
check("S06 seed baseline 20/200/4680", baseline == ("20", "200", "4680"),
      str(baseline))


RW6_FK_EXPECTED = [
    ("advance_obligation_reductions", "obligation_id",
     "remittance_obligations"),
    ("management_fee_repayments", "credit_id", "management_fee_credits"),
    ("management_fee_repayments", "fund_account_id", "fund_accounts"),
    ("management_fee_repayments", "fund_ledger_entry_id",
     "fund_ledger_entries"),
    ("management_fee_repayments", "movement_id",
     "management_fee_credit_movements"),
    ("remittance_differences", "obligation_id", "remittance_obligations"),
    ("remittance_differences", "attempt_id", "remittance_attempts"),
]


def fk_count(table, column, ref, db="sb_g103", root=False):
    return sql(f"""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                   WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'
                     AND COLUMN_NAME='{column}'
                     AND REFERENCED_TABLE_NAME='{ref}'""",
               db=db, root=root)


for _t, _c, _r in RW6_FK_EXPECTED:
    check(f"S17 RW-6 FK present: {_t}.{_c} -> {_r}",
          fk_count(_t, _c, _r) == "1", fk_count(_t, _c, _r))
composite_cols = sql("""SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
                   WHERE TABLE_SCHEMA=DATABASE()
                     AND TABLE_NAME='bank_transaction_sources'
                     AND CONSTRAINT_NAME='fk_rw6_bts_parse_line'
                     AND REFERENCED_TABLE_NAME='bank_statement_line_parses'
                     AND COLUMN_NAME IN ('tenant_id', 'statement_line_id',
                                         'parse_id')""")
check("S17 RW-6 composite FK fk_rw6_bts_parse_line: sources (tenant_id, "
      "statement_line_id, parse_id) -> parses (tenant_id, "
      "statement_line_id, id)", composite_cols == "3", composite_cols)

# --- migration rerun is idempotent -----------------------------------------
before_tables = sql("SELECT COUNT(*) FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE()")
before_facts = (sql("SELECT COUNT(*) FROM fund_ledger_entries"),
                sql("SELECT COUNT(*) FROM payments"))
run("docker restart g103test-app")
check("S07 app restarts healthy after migration rerun",
      wait_health(18299))
after_tables = sql("SELECT COUNT(*) FROM information_schema.TABLES "
                   "WHERE TABLE_SCHEMA=DATABASE()")
after_versions = sql("SELECT GROUP_CONCAT(version ORDER BY version) "
                     "FROM rental_schema_migrations")
after_facts = (sql("SELECT COUNT(*) FROM fund_ledger_entries"),
               sql("SELECT COUNT(*) FROM payments"))
# RW-13 fixture alignment: include the v13 schema addition.
check("S08 rerun keeps 166 tables and migrations {1..16}",
      after_tables == before_tables == "166"
      and after_versions == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16",
      f"{after_tables} / {after_versions}")
check("S09 rerun changes no ledger/payment rows",
      after_facts == before_facts, f"{before_facts} -> {after_facts}")

# --- upgrade path from the stored sample backup ----------------------------
sql("DROP DATABASE IF EXISTS sb_g103up_a", db="mysql", root=True)
sql("DROP DATABASE IF EXISTS sb_g103up_b", db="mysql", root=True)
sql("CREATE DATABASE sb_g103up_a CHARACTER SET utf8mb4", db="mysql",
    root=True)
sql("CREATE DATABASE sb_g103up_b CHARACTER SET utf8mb4", db="mysql",
    root=True)
sql("GRANT ALL ON sb_g103up_b.* TO 'sb_g103'@'%'", db="mysql", root=True)
with gzip.open(BACKUP, "rt", encoding="utf-8", errors="replace") as handle:
    dump = handle.read()
sql_stdin(dump, "sb_g103up_a")
sql_stdin(dump, "sb_g103up_b")
pre_tables = int(sql("SELECT COUNT(*) FROM information_schema.TABLES "
                     "WHERE TABLE_SCHEMA=DATABASE()", db="sb_g103up_a",
                     root=True))
check("S10 sample backup restores at 115 tables", pre_tables == 115,
      str(pre_tables))
pre_baseline = (sql("SELECT COUNT(*) FROM buildings", db="sb_g103up_a",
                    root=True),
                sql("SELECT COUNT(*) FROM units", db="sb_g103up_a",
                    root=True),
                sql("SELECT COUNT(*) FROM rent_charges", db="sb_g103up_a",
                    root=True))
check("S11 sample backup baseline 20/200/4680",
      pre_baseline == ("20", "200", "4680"), str(pre_baseline))
table_names = sql("SELECT TABLE_NAME FROM information_schema.TABLES "
                  "WHERE TABLE_SCHEMA=DATABASE() ORDER BY 1",
                  db="sb_g103up_a", root=True).splitlines()
pristine_counts = {
    t: int(sql(f"SELECT COUNT(*) FROM `{t}`", db="sb_g103up_a", root=True))
    for t in table_names}


run("docker rm -f g103up-app")
boot = run(
    "docker run -d --name g103up-app --network host --cpus 0.5 "
    "--memory 768m "
    "-e DB_HOST=127.0.0.1 -e DB_PORT=13306 -e DB_NAME=sb_g103up_b "
    f"-e DB_USER=sb_g103 -e DB_PASSWORD={DB_PW} "
    "-e DEMO_MODE=true -e PUBLIC_SAMPLE_MODE=true "
    "-e SAMPLE_RESET_TOKEN=g103up-token -e SAMPLE_GUEST_EMPLOYEE_CODE=EX-01 "
    "-e REFERRAL_STORAGE_DIR=/tmp/refdocs -e DEPLOYMENT_PROFILE=sample "
    "-e DEPLOYMENT_ID=sumaiboard-sample-001 -e DEPLOYMENT_TENANT_ID=1 "
    "-e DEPLOYMENT_NAME=sumaiboard-g103up "
    "-e PUBLIC_ORIGIN=http://127.0.0.1:18399 -e MFA_ENCRYPTION_KEY= "
    "-e ATTACHMENT_STORAGE_DIR=/tmp/attach -e BACKUP_DIR=/tmp/backups "
    "-e BUILD_REVISION=g103-candidate -e APP_VERSION=3.3.0 "
    "sumaiboard-g103test-app:latest "
    "uvicorn backend.main:app --host 127.0.0.1 --port 18399")
check("S12 candidate container boots on the sample DB",
      boot.returncode == 0 and wait_health(18399), boot.stderr[:200])
up_tables = int(sql("SELECT COUNT(*) FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE()", db="sb_g103up_b",
                    root=True))
up_fk_ok = all(fk_count(t, c, r, db="sb_g103up_b", root=True) == "1"
               for t, c, r in RW6_FK_EXPECTED)
up_composite_cols = sql("""SELECT COUNT(*)
                           FROM information_schema.KEY_COLUMN_USAGE
                           WHERE TABLE_SCHEMA=DATABASE()
                             AND TABLE_NAME='bank_transaction_sources'
                             AND CONSTRAINT_NAME='fk_rw6_bts_parse_line'
                             AND REFERENCED_TABLE_NAME=
                               'bank_statement_line_parses'
                             AND COLUMN_NAME IN ('tenant_id',
                                                 'statement_line_id',
                                                 'parse_id')""",
                        db="sb_g103up_b", root=True)
check("S18 RW-6 upgraded DB carries the M-34 FK set incl. composite",
      up_fk_ok and up_composite_cols == "3",
      f"{up_fk_ok}/{up_composite_cols}")
# RW-13 fixture alignment: include the v13 schema addition.
check("S13 upgraded DB has 166 tables", up_tables == 166, str(up_tables))
up_versions = sql("SELECT GROUP_CONCAT(version ORDER BY version) "
                  "FROM rental_schema_migrations", db="sb_g103up_b",
                  root=True)
# RW-13 fixture alignment: include the v13 schema addition.
check("S14 upgraded migrations are {1..16}",
      up_versions == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16", up_versions)
up_baseline = (sql("SELECT COUNT(*) FROM buildings", db="sb_g103up_b",
                   root=True),
               sql("SELECT COUNT(*) FROM units", db="sb_g103up_b",
                   root=True),
               sql("SELECT COUNT(*) FROM rent_charges", db="sb_g103up_b",
                   root=True))
check("S15 upgraded baseline still 20/200/4680",
      up_baseline == ("20", "200", "4680"), str(up_baseline))
diffs = {}
for table, before in pristine_counts.items():
    after = int(sql(f"SELECT COUNT(*) FROM `{table}`", db="sb_g103up_b",
                    root=True))
    if after != before:
        diffs[table] = after - before
check("S16 pre-existing row counts unchanged except startup audit/"
      "migration records", diffs == ALLOWED_COUNT_DIFFS, str(diffs))
run("docker rm -f g103up-app")
sql("DROP DATABASE IF EXISTS sb_g103up_a", db="mysql", root=True)
sql("DROP DATABASE IF EXISTS sb_g103up_b", db="mysql", root=True)

print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
sys.exit(len(FAILURES))
