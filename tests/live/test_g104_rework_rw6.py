"""G1-04 RW-6 schema, conclusion identity, and file recovery counterexamples."""

import hashlib
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from threading import Barrier

import g104harness as h


APP_CONTAINER = h.APP_CONTAINER
VERIFIERS = (
    "verify_g104_schema",
    "verify_g104_rw3_schema",
    "verify_g104_rw4_schema",
    "verify_g104_rw6_schema",
)
VERIFY_SCRIPT = """
import sys
import pymysql
from pymysql.cursors import DictCursor
from backend import rental

conn = pymysql.connect(host="127.0.0.1", port=13306, user="sb_g104",
                       password="g104test-password", database="sb_g104",
                       cursorclass=DictCursor, autocommit=True)

class DB:
    def execute(self, q, params=()):
        cur = conn.cursor()
        cur.execute(q.replace("?", "%s"), params)
        return cur
    def executescript(self, script):
        for st in script.split(";"):
            if st.strip():
                self.execute(st)

db = DB()
for name in sys.argv[1:]:
    try:
        assert getattr(rental, name)(db) is True
    except RuntimeError as error:
        print(f"{name}: {error}")
        sys.exit(2)
    print(f"{name}: OK")
"""


def verify(*names):
    return subprocess.run(
        ["docker", "exec", "-w", "/app", APP_CONTAINER,
         "python", "-c", VERIFY_SCRIPT, *names],
        capture_output=True, text=True, timeout=60,
    )


def check_clean_schema(name):
    result = verify(*VERIFIERS)
    h.check(name, result.returncode == 0, result.stdout + result.stderr)


def check_tamper(name, tamper, restore, verifier, expected):
    h.sql(tamper)
    try:
        result = verify(verifier)
        h.check(name, result.returncode == 2 and expected in result.stdout,
                result.stdout + result.stderr)
    finally:
        h.sql(restore)


def check_column_tamper(table, column, definition, expected):
    # Keep the original values and their indexes intact during the type probe.
    backup = f"rw6_{column}_{uuid.uuid4().hex[:8]}"
    h.sql(f"ALTER TABLE {table} RENAME COLUMN {column} TO {backup}")
    try:
        check_tamper(
            f"M03 rejects wrong type for {table}.{column}",
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}",
            f"ALTER TABLE {table} DROP COLUMN {column}",
            "verify_g104_schema", expected,
        )
    finally:
        h.sql(f"ALTER TABLE {table} RENAME COLUMN {backup} TO {column}")


def schema_checks():
    check_clean_schema("M02/M03 all G104 verifiers accept the clean schema")
    index_name = h.sql("""
        SELECT INDEX_NAME FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='report_required_sets' AND NON_UNIQUE=0
        GROUP BY INDEX_NAME
        HAVING GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)='tenant_id,instance_id'
    """)
    assert index_name and "\n" not in index_name, index_name
    quoted_index = "`" + index_name.replace("`", "``") + "`"
    check_tamper(
        "M02 rejects missing report required-set identity",
        f"ALTER TABLE report_required_sets DROP INDEX {quoted_index}",
        f"ALTER TABLE report_required_sets ADD UNIQUE KEY {quoted_index} (tenant_id, instance_id)",
        "verify_g104_rw4_schema", "missing UNIQUE report_required_sets",
    )
    check_column_tamper("document_instances", "content_hash", "CHAR(32) NOT NULL DEFAULT ''",
                        "document_instances.content_hash has type char(32)")
    check_column_tamper("conclusion_events", "fact_at",
                        "DATETIME(0) NOT NULL DEFAULT '2026-01-01 00:00:00'",
                        "conclusion_events.fact_at has type datetime")
    check_tamper(
        "M03 rejects MyISAM fiscal years",
        "ALTER TABLE fiscal_years ENGINE=MyISAM",
        "ALTER TABLE fiscal_years ENGINE=InnoDB",
        "verify_g104_schema", "fiscal_years engine is MyISAM",
    )
    check_clean_schema("M02/M03 all G104 verifiers accept the restored schema")


def conclusion_checks(manager, contract):
    path = f"{h.G104}/conclusion-events"
    base = dict(
        contract_id=contract, event_kind="INITIAL", terms_version_id=None,
        source="MANUAL",
    )

    def count_at(fact_at):
        return int(h.sql(
            "SELECT COUNT(*) FROM conclusion_events WHERE tenant_id=1 "
            f"AND contract_id={contract} AND event_kind='INITIAL' "
            f"AND fact_at='{fact_at}' AND terms_version_id IS NULL"
        ))

    payload = dict(base, fact_at="2026-11-23T01:02:03Z")
    first, second = [manager.call("POST", path, payload) for _ in range(2)]
    h.check("M05 repeated NULL terms event returns the same id and stores one row",
            first[0] == second[0] == 201 and isinstance(first[1], dict)
            and isinstance(second[1], dict) and first[1].get("id") is not None
            and first[1]["id"] == second[1].get("id")
            and count_at("2026-11-23 01:02:03") == 1, repr((first, second)))

    sql_time = "2026-11-23 02:02:03"
    statement = (
        "INSERT INTO conclusion_events "
        "(tenant_id, contract_id, event_kind, fact_at, terms_version_id, source, recorded_by) "
        f"VALUES (1, {contract}, 'INITIAL', '{sql_time}', NULL, 'MANUAL', 4)"
    )
    h.sql(statement)
    try:
        try:
            h.sql(statement)
        except RuntimeError as error:
            h.check("M05 direct duplicate NULL insert is rejected",
                    "ERROR 1062" in str(error) and count_at(sql_time) == 1, str(error))
        else:
            h.check("M05 direct duplicate NULL insert is rejected", False)
    finally:
        h.sql(
            f"DELETE FROM conclusion_events WHERE tenant_id=1 AND contract_id={contract} "
            f"AND event_kind='INITIAL' AND fact_at='{sql_time}' AND terms_version_id IS NULL"
        )

    payload = dict(base, fact_at="2026-11-23T03:02:03Z")
    clients = [h.demo(2) for _ in range(8)]
    start = Barrier(len(clients), timeout=30)

    def create_concurrently(client):
        start.wait()
        return client.call("POST", path, payload)

    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        replies = list(pool.map(create_concurrently, clients))
    ids = {body["id"] for status, body in replies if status == 201}
    h.check("M05 eight concurrent creates share one stored conclusion event",
            len(ids) == 1 and all(status in (201, 409) for status, _ in replies)
            and count_at("2026-11-23 03:02:03") == 1, repr(replies))


def app(*args, input_bytes=None):
    return subprocess.run(
        ["docker", "exec", "-i", APP_CONTAINER, *args],
        input=input_bytes, capture_output=True, check=True, timeout=60,
    ).stdout


def file_checks(manager, executive, contract, party, tag):
    _, _, version_id = h.ensure_active_template(manager, executive, "OPERATIONAL")
    issued = h.create_and_issue_doc(
        manager, executive, "OPERATIONAL", version_id, contract, party,
        business_root_key=f"rw6-file-{tag}", applicability_mode=None,
    )
    file_row = h.sql(
        f"SELECT storage_key, sha256 FROM stored_files WHERE id={int(issued['file_id'])}"
        " AND tenant_id=1 AND status='ACTIVE'"
    )
    key, digest = file_row.split("\t")
    assert key.startswith("g104/instances/"), key
    root = PurePosixPath(app("printenv", "ATTACHMENT_STORAGE_DIR").decode().strip())
    path = str(root / key)

    def file_digest():
        return hashlib.sha256(app("cat", path)).hexdigest()

    h.check("M10 ISSUE commits the stored_files row and publishes matching PDF bytes",
            file_digest() == digest)
    endpoint = f"{h.G104}/files/reconciliation"

    def reconcile(*, repair=False):
        if repair:
            status, body = executive.call("POST", endpoint + "/repair", {})
        else:
            status, body = manager.call("GET", endpoint)
        assert status == 200, (status, body)
        return body

    def has_status(body, state):
        return any(item["storage_key"] == key and item["status"] == state
                   for item in body["details"])

    orphan_key = f"g104/instances/orphan-rw6-{tag}.pdf"
    orphan = str(root / orphan_key)
    orphan_bytes = b"untracked RW6 evidence\n"
    try:
        app("tee", orphan, input_bytes=orphan_bytes)
        result = reconcile()
        h.check("M10 reconciliation reports an orphan and preserves its bytes",
                orphan_key in result["orphans"] and app("cat", orphan) == orphan_bytes,
                repr(result))
    finally:
        app("rm", "-f", orphan)

    backup = f"{path}.tmp-rw6-{tag}"
    app("mv", path, backup)
    try:
        missing = reconcile()
        h.check("M10 read-only reconciliation reports the missing PDF",
                missing["missing"] >= 1 and has_status(missing, "MISSING"), repr(missing))
        repaired = reconcile(repair=True)
        h.check("M10 executive repair restores the exact PDF",
                repaired["repaired"] >= 1 and has_status(repaired, "REPAIRED")
                and file_digest() == digest, repr(repaired))
        verified = reconcile()
        h.check("M10 restored PDF verifies as OK", has_status(verified, "OK"), repr(verified))

        bad_bytes = b"RW6 hash mismatch probe\n"
        app("tee", path, input_bytes=bad_bytes)
        mismatch = reconcile()
        h.check("M10 reconciliation reports an existing PDF hash mismatch",
                mismatch["hash_mismatch"] >= 1 and has_status(mismatch, "HASH_MISMATCH"),
                repr(mismatch))
        after = reconcile(repair=True)
        h.check("M10 repair preserves the existing mismatched bytes",
                has_status(after, "HASH_MISMATCH") and app("cat", path) == bad_bytes,
                repr(after))
    finally:
        app("mv", "-f", backup, path)


def run_section(name, operation, *args):
    try:
        operation(*args)
    except (AssertionError, KeyError, RuntimeError, ValueError, OSError,
            subprocess.SubprocessError) as error:
        h.check(name, False, repr(error))


h.guard_environment()
run_section("M02/M03 schema counterexamples", schema_checks)
tag = uuid.uuid4().hex[:10]
manager = h.demo(2)
executive = h.guest()
party = h.clone_party(f"rw6-{tag}")
contract = h.clone_contract(f"rw6-{tag}", owner_party_id=party)
run_section("M05 conclusion identity counterexamples", conclusion_checks, manager, contract)
run_section("M10 file reconciliation counterexamples", file_checks,
            manager, executive, contract, party, tag)
h.finish()
