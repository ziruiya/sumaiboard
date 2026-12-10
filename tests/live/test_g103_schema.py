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
import hashlib
import json
import os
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
# Startup adds one audit chain entry and migration records v6 through v17.
ALLOWED_COUNT_DIFFS = {"audit_events": 1, "audit_logs": 1,
                       "audit_outbox": 1, "rental_schema_migrations": 15}  # R3 alignment: +v18/+v19 registrations on upgrade; G1-05 B1: +v20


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
check("S01 fresh install has 182 tables", table_count == 182,
      str(table_count))
versions = sql("SELECT GROUP_CONCAT(version ORDER BY version) "
               "FROM rental_schema_migrations")
# RW-13 fixture alignment: include the v13 schema addition.
check("S02 migrations are exactly {1..20}",
      versions == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20", versions)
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
check("S08 rerun keeps 182 tables and migrations {1..20}",
      after_tables == before_tables == "182"
      and after_versions == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20",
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
check("S13 upgraded DB has 182 tables", up_tables == 182, str(up_tables))
up_versions = sql("SELECT GROUP_CONCAT(version ORDER BY version) "
                  "FROM rental_schema_migrations", db="sb_g103up_b",
                  root=True)
# RW-13 fixture alignment: include the v13 schema addition.
check("S14 upgraded migrations are {1..20}",
      up_versions == "1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20", up_versions)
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

# --- S19+ content-level comparison (COV08-M06 / F-1) -----------------------
# FK columns are part of each table full column list below, so key
# association values are covered by the content digests.
CONTENT_MISMATCH = []


def _cols_of(table):
    rows = sql("SELECT COLUMN_NAME, DATA_TYPE FROM "
               "information_schema.COLUMNS "
               f"WHERE TABLE_SCHEMA='sb_g103up_a' AND TABLE_NAME='{table}' "
               "ORDER BY ORDINAL_POSITION", db="sb_g103up_a", root=True)
    return [line.split("\t") for line in rows.splitlines() if line]


def _row_expr(cols):
    parts = []
    for name, dtype in cols:
        if dtype in ("blob", "tinyblob", "mediumblob", "longblob",
                     "binary", "varbinary"):
            frag = f"HEX(`{name}`)"
        else:
            frag = f"HEX(CAST(`{name}` AS CHAR))"
        parts.append(f"COALESCE({frag},'NULL')")
    return "MD5(CONCAT_WS('|'," + ",".join(parts) + "))"


def _table_digest(table, cols, db, where=""):
    expr = _row_expr(cols)
    return sql("SET SESSION group_concat_max_len=1073741824; "
               f"SELECT MD5(GROUP_CONCAT(rd ORDER BY rd)) FROM "
               f"(SELECT {expr} AS rd FROM `{table}` {where}) _rows",
               db=db, root=True)


for _t in table_names:
    if _t in ALLOWED_COUNT_DIFFS:
        continue
    # audit_chain is carved out of the S19 digest set (not added to
    # ALLOWED_COUNT_DIFFS): it is a single-row chain-head table whose
    # last_hash legitimately advances when the one allowed startup
    # audit append (S16/S20 audit_events +1) lands. S22 below proves
    # that advance by chain-head continuity instead of exempting it.
    if _t == "audit_chain":
        continue
    _cols = _cols_of(_t)
    _da = _table_digest(_t, _cols, "sb_g103up_a")
    _db = _table_digest(_t, _cols, "sb_g103up_b")
    _ok = _da == _db
    if not _ok:
        CONTENT_MISMATCH.append(_t)
    check(f"S19 content digest equal: {_t}", _ok, f"{_da} != {_db}")

for _t, _expected_new in ALLOWED_COUNT_DIFFS.items():
    _cols = _cols_of(_t)
    _colnames = [c[0] for c in _cols]
    _pk_rows = sql("SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                   f"WHERE TABLE_SCHEMA='sb_g103up_a' AND TABLE_NAME='{_t}' "
                   "AND COLUMN_KEY='PRI' ORDER BY ORDINAL_POSITION",
                   db="sb_g103up_a", root=True)
    _pk = [line for line in _pk_rows.splitlines() if line]
    if not _pk and "id" in _colnames:
        _pk = ["id"]
    _da = _table_digest(_t, _cols, "sb_g103up_a")
    if _pk:
        if len(_pk) == 1:
            _where = (f"WHERE `{_pk[0]}` IN (SELECT `{_pk[0]}` FROM "
                      f"sb_g103up_a.`{_t}`)")
        else:
            _collist = ",".join(f"`{c}`" for c in _pk)
            _where = (f"WHERE ({_collist}) IN (SELECT {_collist} FROM "
                      f"sb_g103up_a.`{_t}`)")
        _db_sub = _table_digest(_t, _cols, "sb_g103up_b", _where)
    else:
        _db_sub = "<no-pk>"
    _new_rows = (int(sql(f"SELECT COUNT(*) FROM `{_t}`", db="sb_g103up_b",
                         root=True)) - pristine_counts[_t])
    _ok = _db_sub == _da and _new_rows == _expected_new
    if not _ok:
        CONTENT_MISMATCH.append(_t)
    check(f"S20 allowed-diff subset content equal + exact new rows: {_t}",
          _ok, f"digest {_db_sub} vs {_da}; new={_new_rows} "
               f"exp={_expected_new}")

_candidate_tree = os.environ.get("G104_CANDIDATE_TREE", "")
check("S21 drill record binds candidate tree",
      re.fullmatch(r"[0-9a-f]{40}", _candidate_tree or "") is not None,
      f"G104_CANDIDATE_TREE={_candidate_tree!r}")

# --- S22 audit_chain chain-head continuity (F-1 ruling) --------------------
# The only legitimate audit_chain change is the head advance driven by
# the single allowed startup audit append: prove the linkage item by
# item instead of exempting the table.
_chain_a = sql("SELECT id, last_hash FROM audit_chain ORDER BY id",
               db="sb_g103up_a", root=True).splitlines()
_chain_b = sql("SELECT id, last_hash FROM audit_chain ORDER BY id",
               db="sb_g103up_b", root=True).splitlines()
_head_a = _chain_a[0].split("\t") if len(_chain_a) == 1 else []
_head_b = _chain_b[0].split("\t") if len(_chain_b) == 1 else []
_s22_a_ok = len(_chain_a) == 1 and len(_head_a) == 2 and _head_a[0] == "1"
check("S22 audit_chain _a has exactly one row with id=1", _s22_a_ok,
      f"rows={_chain_a}")
_s22_b_ok = len(_chain_b) == 1 and len(_head_b) == 2 and _head_b[0] == "1"
check("S22 audit_chain _b has exactly one row with id=1", _s22_b_ok,
      f"rows={_chain_b}")
_new_event_ids = sql(
    "SELECT id FROM audit_events WHERE id NOT IN "
    "(SELECT id FROM sb_g103up_a.audit_events) ORDER BY id",
    db="sb_g103up_b", root=True).splitlines()
_s22_count_ok = len(_new_event_ids) == 1
check("S22 exactly one new audit_events row in _b (the S16/S20 allowed "
      "append)", _s22_count_ok, f"new_ids={_new_event_ids}")
_new_event = []
if _s22_count_ok:
    _new_event = sql(
        "SELECT id, action, event_type, actor_role, object_type, "
        f"previous_hash, event_hash FROM audit_events "
        f"WHERE id={_new_event_ids[0]}",
        db="sb_g103up_b", root=True).split("\t")
_s22_ident_ok = (len(_new_event) == 7
                 and _new_event[1] == "STARTUP_SELF_CHECK"
                 and _new_event[2] == "STARTUP_SELF_CHECK"
                 and _new_event[3] == "system"
                 and _new_event[4] == "system")
check("S22 new audit_events row is the startup self-check append "
      "(action/event_type STARTUP_SELF_CHECK, actor system)",
      _s22_ident_ok, f"row={_new_event}")
_s22_prev_ok = (len(_new_event) == 7 and len(_head_a) == 2
                and _new_event[5] == _head_a[1])
check("S22 new event previous_hash == _a audit_chain last_hash",
      _s22_prev_ok,
      f"previous_hash={_new_event[5] if len(_new_event) == 7 else None} "
      f"vs _a last_hash={_head_a[1] if len(_head_a) == 2 else None}")
_s22_head_ok = (len(_new_event) == 7 and len(_head_b) == 2
                and _new_event[6] == _head_b[1])
check("S22 new event event_hash == _b audit_chain last_hash",
      _s22_head_ok,
      f"event_hash={_new_event[6] if len(_new_event) == 7 else None} "
      f"vs _b last_hash={_head_b[1] if len(_head_b) == 2 else None}")
_chain_cols = [c for c in _cols_of("audit_chain") if c[0] != "last_hash"]
_chain_digest_a = _table_digest("audit_chain", _chain_cols, "sb_g103up_a")
_chain_digest_b = _table_digest("audit_chain", _chain_cols, "sb_g103up_b")
_s22_rest_ok = _chain_digest_a == _chain_digest_b
check("S22 audit_chain columns other than last_hash are equal",
      _s22_rest_ok, f"{_chain_digest_a} != {_chain_digest_b}")
if not all((_s22_a_ok, _s22_b_ok, _s22_count_ok, _s22_ident_ok,
            _s22_prev_ok, _s22_head_ok, _s22_rest_ok)):
    CONTENT_MISMATCH.append("audit_chain")

with open(BACKUP, "rb") as _bh:
    _backup_sha = hashlib.sha256(_bh.read()).hexdigest()
print(f"DRILL_RECORD: candidate_tree={_candidate_tree} "
      f"backup_sha256={_backup_sha} tables_compared={len(table_names)} "
      f"(110 content-equal + 4 allowed-subset + 1 chain-head-continuity) "
      f"content_mismatch={len(CONTENT_MISMATCH)}")

run("docker rm -f g103up-app")
sql("DROP DATABASE IF EXISTS sb_g103up_a", db="mysql", root=True)
sql("DROP DATABASE IF EXISTS sb_g103up_b", db="mysql", root=True)

print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
sys.exit(len(FAILURES))
