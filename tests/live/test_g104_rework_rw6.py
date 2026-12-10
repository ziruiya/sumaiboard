"""G1-04 RW-6 schema, conclusion identity, and file recovery counterexamples."""

import hashlib
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from threading import Barrier

import g104harness as h

# S3C fixture alignment: six statutory items for seeded book entries.
FULL_ITEMS_JSON = (
    '{\"委託者名\": \"帳簿検証委託者\", \"締結年月日\": \"2026-05-01\", '
    '\"対象住宅\": \"帳簿検証住宅 101号室\", \"受託業務内容\": \"維持管理\", '
    '\"報酬の額\": 50000, \"特約・参考事項\": \"NONE_CONFIRMED\"}'
)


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


# PATCH-04-09 (G1-05 B1): the conclusion_events precision CHECK
# references fact_at/fact_date, and MySQL refuses to rename a column
# a CHECK depends on; the probe drops the CHECK for the rename and
# re-adds it verbatim on restore.
_CE_CHECK = ("((fact_precision = 'DATETIME' AND fact_at IS NOT NULL "
             "AND fact_date IS NULL) OR (fact_precision = 'DATE' "
             "AND fact_at IS NULL AND fact_date IS NOT NULL) OR "
             "(fact_precision = 'UNKNOWN' AND fact_at IS NULL "
             "AND fact_date IS NULL))")


def check_column_tamper(table, column, definition, expected):
    # Keep the original values and their indexes intact during the type probe.
    backup = f"rw6_{column}_{uuid.uuid4().hex[:8]}"
    guarded = table == "conclusion_events" and column in (
        "fact_at", "fact_date")
    if guarded:
        h.sql("ALTER TABLE conclusion_events DROP CHECK "
              "ck_conclusion_events_fact_precision")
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
        if guarded:
            h.sql("ALTER TABLE conclusion_events ADD CONSTRAINT "
                  "ck_conclusion_events_fact_precision "
                  f"CHECK {_CE_CHECK}")
            # T-4(b): self-assert the re-added CHECK -- read its clause
            # back from information_schema instead of trusting the ALTER
            # succeeded. The readback is MySQL-normalized (charset
            # introducers like _utf8mb4, escaped quotes, full
            # parenthesization, lowercase connectives), so a verbatim
            # string compare is invalid (acceptance ledger T-4(a)
            # correction); compare existence + the canonical token
            # sequence, which is invariant under that normalization and
            # still changes if any literal, column, nullness or
            # connective of the clause changes.
            clause = h.sql("""
                SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS
                WHERE CONSTRAINT_SCHEMA=DATABASE()
                  AND CONSTRAINT_NAME='ck_conclusion_events_fact_precision'
            """)
            import re as _re

            def _canon_check(text):
                # Backslashes in the readback are pure escape
                # artifacts (the clause body contains none); drop
                # them all, then the charset introducers.
                s = (text or "").replace("\\", "")
                s = _re.sub(r"_[a-z0-9]+(?=')", "", s)
                s = s.replace("`", "")
                return _re.sub(r"[\s()]+", "", s).lower()

            h.check("T-4b re-added fact CHECK readback: exists and "
                    "logically equivalent (normalized compare)",
                    bool(clause)
                    and _canon_check(clause) == _canon_check(_CE_CHECK),
                    f"readback={clause!r}")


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


def residual_schema_checks():
    def generated_column(expression):
        return f"""
            ALTER TABLE conclusion_events DROP INDEX uq_conclusion_events_identity;
            ALTER TABLE conclusion_events DROP COLUMN terms_version_key;
            ALTER TABLE conclusion_events ADD COLUMN terms_version_key BIGINT
                GENERATED ALWAYS AS ({expression}) STORED;
            ALTER TABLE conclusion_events ADD UNIQUE KEY uq_conclusion_events_identity
                (tenant_id, contract_id, event_kind, fact_at, terms_version_key)
        """

    check_tamper(
        "FIXF-R1-M01 rejects an outer NULLIF in the generation expression",
        generated_column("NULLIF(COALESCE(terms_version_id, -1), -1)"),
        generated_column("COALESCE(terms_version_id, -1)"),
        "verify_g104_rw6_schema", "unexpected generation for conclusion_events.terms_version_key",
    )
    check_clean_schema("FIXF-R1-M01 accepts the restored generation expression")

    index_name = h.sql("""
        SELECT INDEX_NAME FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='document_instances' AND NON_UNIQUE=0
        GROUP BY INDEX_NAME
        HAVING GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)='tenant_id,doc_number'
           AND COUNT(SUB_PART)=0
    """)
    assert index_name and "\n" not in index_name, index_name
    quoted_index = "`" + index_name.replace("`", "``") + "`"
    # Issued numbers can share the first ten characters. Preserve them while
    # testing the prefix on a nullable stand-in with the same column name.
    backup = f"rw6_doc_number_{uuid.uuid4().hex[:8]}"
    h.sql(f"""
        ALTER TABLE document_instances RENAME COLUMN doc_number TO {backup};
        ALTER TABLE document_instances ADD COLUMN doc_number VARCHAR(32) NULL
    """)
    check_tamper(
        "FIXF-R1-M02 rejects a unique prefix index",
        f"""
            ALTER TABLE document_instances DROP INDEX {quoted_index};
            ALTER TABLE document_instances ADD UNIQUE KEY {quoted_index} (tenant_id, doc_number(10))
        """,
        f"""
            ALTER TABLE document_instances DROP INDEX {quoted_index};
            ALTER TABLE document_instances DROP COLUMN doc_number;
            ALTER TABLE document_instances RENAME COLUMN {backup} TO doc_number;
            ALTER TABLE document_instances ADD UNIQUE KEY {quoted_index} (tenant_id, doc_number)
        """,
        "verify_g104_schema", "missing UNIQUE document_instances",
    )
    check_clean_schema("FIXF-R1-M02 accepts the restored full unique index")

    # Preserve populated approvals while probing a width that cannot hold them.
    backup = f"rw6_approval_hash_{uuid.uuid4().hex[:8]}"
    h.sql(f"ALTER TABLE document_instances RENAME COLUMN approval_hash TO {backup}")
    try:
        h.sql("ALTER TABLE document_instances ADD COLUMN approval_hash CHAR(64) NULL")
        try:
            check_tamper(
                "FIXF-R1-M02 rejects a short approval_hash",
                "ALTER TABLE document_instances MODIFY approval_hash CHAR(32) NULL",
                "ALTER TABLE document_instances MODIFY approval_hash CHAR(64) NULL",
                "verify_g104_schema", "document_instances.approval_hash has type char(32)",
            )
        finally:
            h.sql("ALTER TABLE document_instances DROP COLUMN approval_hash")
    finally:
        h.sql(f"ALTER TABLE document_instances RENAME COLUMN {backup} TO approval_hash")
    check_clean_schema("FIXF-R1-M02 accepts the restored approval_hash")
    for table, column, definition, original, expected in (
        ("document_instances", "package_manifest", "TEXT NULL", "JSON NULL",
         "document_instances.package_manifest has type text"),
        ("document_deliveries", "destination_snapshot", "JSON NULL", "JSON NOT NULL",
         "document_deliveries.destination_snapshot has type json and IS_NULLABLE=YES"),
    ):
        check_tamper(
            f"FIXF-R1-M02 rejects the wrong definition for {table}.{column}",
            f"ALTER TABLE {table} MODIFY {column} {definition}",
            f"ALTER TABLE {table} MODIFY {column} {original}",
            "verify_g104_schema", expected,
        )
        check_clean_schema(f"FIXF-R1-M02 accepts the restored {table}.{column}")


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


def closure_file_checks(manager, executive, contract, party, tag):
    finance = h.demo(3)
    status, years = finance.call("GET", f"{h.G104}/fiscal-years")
    assert status == 200, (status, years)
    # S3C fixture alignment (COV03-M06/STAGE0-M21): the closure scenario
    # runs on an ENDED fiscal year and its entry carries the six
    # statutory items; the entry is seeded directly because ORIGINAL
    # writes into an ended year are forbidden by the Sec.9.2 boundary
    # rule. Assertions below are unchanged.
    ended_years = [y for y in years if str(y["end_date"]) < "2026-11-30"]
    if ended_years:
        fiscal_year = int(ended_years[0]["fiscal_year"])
    else:
        # R4 fixture alignment (disclosed): the closure scenario needs
        # an ENDED fiscal year (COV03-M06 forbids final closure of a
        # year that has not ended).  On a fresh stack only the current
        # un-ended year is seeded, so create the ended FY2025 here --
        # the same ensure pattern as the stage3c closure suite.  The
        # previous fallback silently used the un-ended current year.
        fiscal_year = 2025
        status, year = manager.call("POST", f"{h.G104}/fiscal-years", {
            "fiscal_year": fiscal_year,
            "start_date": "2025-04-01",
            "end_date": "2026-03-31",
        })
        assert status == 201, (status, year)

    branch = h.clone_branch(f"RW6-{tag}")
    # R4 fixture alignment (disclosed): bind a REAL terms document
    # stating the six facts recorded in FULL_ITEMS_JSON (N05) -- the
    # same alignment the R4 A cluster applied to the neighbour
    # closure suites (stage3c_closure / stage3r2_closure).  The entry
    # previously carried terms_version_id=NULL: no terms document, no
    # conclusion event, no source confirmation and no unit assignment
    # proved five of its six items (only the entrustor name was proven,
    # by the cloned party record), and it passed closure only through
    # the shape-pass compatibility fallback that R4 eliminated.
    # Assertions below are unchanged.
    terms_snapshot = (
        '{"owner_party_id": %d, "fee_amount": 50000, '
        '"business": "\u7dad\u6301\u7ba1\u7406", '
        '"special": "NONE_CONFIRMED", '
        '"conclusion_date": "2026-05-01", '
        '"housing": [{"building": "\u5e33\u7c3f\u691c\u8a3c\u4f4f\u5b85", '
        '"unit": "101"}]}'
    ) % party
    h.sql(
        "INSERT INTO contract_terms_versions "
        "(tenant_id, contract_id, terms_version, terms_snapshot, "
        "effective_from, effective_to, created_by) VALUES "
        f"(1, {contract}, 91, '{h.sql_escape(terms_snapshot)}', "
        "'2025-04-01', NULL, 2)")
    terms_id = int(h.sql(
        "SELECT id FROM contract_terms_versions "
        f"WHERE contract_id={contract} AND terms_version=91"))
    h.sql(
        "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
        "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, "
        "entry_kind, management_contract_id, owner_party_id, "
        "statutory_items, source_event_ref, recorded_by, terms_version_id) VALUES "
        f"(1, {branch}, {fiscal_year}, {branch}, {fiscal_year}, 'ORIGINAL', "
        f"{contract}, {party}, '{h.sql_escape(FULL_ITEMS_JSON)}', "
        f"'ORIG-RW6-{tag}', 3, {terms_id})")
    entry = {"id": int(h.sql(
        "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
        f"AND source_event_ref='ORIG-RW6-{tag}'"))}
    status, prepared = finance.call("POST", f"{h.G104}/book-closures/prepare", {
        "branch_id": branch,
        "fiscal_year": fiscal_year,
    })
    assert status == 201, (status, prepared)
    status, closure = executive.call(
        "POST", f"{h.G104}/book-closures/{prepared['id']}/close", {},
    )
    assert status == 200 and closure["status"] == "CLOSED", (status, closure)
    key, digest = h.sql(
        f"SELECT storage_key, sha256 FROM stored_files WHERE id={int(closure['export_file_id'])}"
        " AND tenant_id=1 AND status='ACTIVE'"
    ).split("\t")
    assert key.startswith("g104/closures/"), key
    root = PurePosixPath(app("printenv", "ATTACHMENT_STORAGE_DIR").decode().strip())
    path = str(root / key)

    def file_digest():
        return hashlib.sha256(app("cat", path)).hexdigest()

    def reconcile(state, *, repair=False):
        endpoint = f"{h.G104}/files/reconciliation"
        if repair:
            status, result = executive.call("POST", endpoint + "/repair", {})
        else:
            status, result = manager.call("GET", endpoint)
        assert status == 200, (status, result)
        return any(item["storage_key"] == key and item["status"] == state
                   for item in result["details"])

    h.check("FIXF-R1-M03 close publishes matching JSON bytes",
            file_digest() == digest == closure["export_hash"])
    backup = f"{path}.tmp-rw6-{tag}"
    app("mv", path, backup)
    try:
        h.check("FIXF-R1-M03 reconciliation reports missing JSON", reconcile("MISSING"))
        h.check("FIXF-R1-M03 repair restores exact JSON",
                reconcile("REPAIRED", repair=True) and file_digest() == digest)
        predicate = f"WHERE tenant_id=1 AND id={int(entry['id'])}"
        original = h.sql(f"SELECT HEX(statutory_items) FROM statutory_book_entries {predicate}")
        try:
            h.sql("UPDATE statutory_book_entries SET statutory_items=JSON_OBJECT('fee', '9%') "
                  + predicate)
            app("rm", "-f", path)
            refused = reconcile("REPAIR_REFUSED_HASH", repair=True)
            app("test", "!", "-e", path)
            h.check("FIXF-R1-M03 repair refuses JSON after a book entry changes", refused)
        finally:
            h.sql("UPDATE statutory_book_entries "
                  f"SET statutory_items=CONVERT(UNHEX('{original}') USING utf8mb4) " + predicate)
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
run_section("FIX-F R2 schema counterexamples", residual_schema_checks)
tag = uuid.uuid4().hex[:10]
manager = h.demo(2)
executive = h.guest()
party = h.clone_party(f"rw6-{tag}")
contract = h.clone_contract(f"rw6-{tag}", owner_party_id=party)
run_section("M05 conclusion identity counterexamples", conclusion_checks, manager, contract)
run_section("M10 file reconciliation counterexamples", file_checks,
            manager, executive, contract, party, tag)
run_section("FIX-F R2 JSON reconciliation counterexamples", closure_file_checks,
            manager, executive, contract, party, tag)
h.finish()
