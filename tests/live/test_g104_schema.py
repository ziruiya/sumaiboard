"""G1-04 live schema tests: table counts, migrations {1..22}, 35 g104 tables,
additive columns on company_settings/complaints, seed baseline, and restart idempotency.
"""
import subprocess
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

G104_TABLES = (
    "doc_number_sequences",
    "document_types",
    "document_templates",
    "document_template_versions",
    "statutory_baselines",
    "applicability_determinations",
    "legal_confirmation_records",
    "legal_confirmation_versions",
    "legal_confirmation_corrections",
    "legal_confirmation_correction_tasks",
    "legal_confirmation_historical_reviews",
    "document_instances",
    "document_deliveries",
    "delivery_events",
    "electronic_consents",
    "consent_grants",
    "provision_blocks",
    "portal_grants",
    "explanation_records",
    "explanation_exemptions",
    "conclusion_events",
    "fiscal_years",
    "statutory_book_entries",
    "statutory_book_closures",
    "closure_gap_dispositions",
    "report_exemption_determinations",
    "complaint_actions",
    "complaint_attribution_history",
    "complaint_case_links",
    "external_document_receipts",
    "delivery_execution_receipts",
    "manual_delivery_verifications",
    "manual_verification_corrections",
    "manual_verification_correction_tasks",
    "report_required_sets",
)

COMPANY_SETTINGS_COLS = (
    "management_license_authority",
    "management_license_number",
    "management_license_date",
)

COMPLAINTS_COLS = (
    "statutory_class",
    "classification_note",
    "reporter_attribute",
    "management_contract_id",
    "occurred_at",
    "occurred_unknown",
    "classification_history",
)

# 1. Total tables == 196 (172 baseline + 10 G1-05 B1 v20 tables
#    + 7 G1-05 B2 v21 tables)
total_tables = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"
))
h.check("SC-01 total tables == 235", total_tables == 235, f"got {total_tables}")

# 2. rental_schema_migrations == {1..22}
versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) FROM rental_schema_migrations"
)
expected_versions = ",".join(str(i) for i in range(1, 29))
h.check("SC-02 rental_schema_migrations == {1..28}",
        versions == expected_versions, f"got {versions}")

# 3. All 35 g104 tables exist
h.check("SC-03a g104 table list has 35 tables", len(G104_TABLES) == 35,
        f"len={len(G104_TABLES)}")
for table in G104_TABLES:
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        f"WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'"
    )
    h.check(f"SC-03 table exists: {table}", exists == "1", f"exists={exists}")

# 4. company_settings has 3 new columns
for col in COMPANY_SETTINGS_COLS:
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='company_settings' "
        f"AND COLUMN_NAME='{col}'"
    )
    h.check(f"SC-04 company_settings.{col} exists", exists == "1", f"exists={exists}")

# 5. complaints has new columns
for col in COMPLAINTS_COLS:
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='complaints' "
        f"AND COLUMN_NAME='{col}'"
    )
    h.check(f"SC-05 complaints.{col} exists", exists == "1", f"exists={exists}")

# 6. Baseline counts: buildings 20 / units 200 / rent_charges 4680
baseline = (
    int(h.sql("SELECT COUNT(*) FROM buildings")),
    int(h.sql("SELECT COUNT(*) FROM units")),
    int(h.sql("SELECT COUNT(*) FROM rent_charges")),
)
h.check("SC-06 baseline counts 20/200/4680",
        baseline == (20, 200, 4680), f"got {baseline}")

# ---------------------------------------------------------------------------
# S5-H2 (COV08-M05): independent structural assertions for the frozen key
# unique constraints. The expected set mirrors, item for item, the
# constraint set the FIX-F startup validators enforce (backend/rental.py:
# _G104_UNIQUE_KEYS plus the unique keys required by the rw3/rw4/rw6/
# m13/m20 schema verifiers). A missing or weakened UNIQUE index on any of
# these must fail here even when every table and column exists.
# ---------------------------------------------------------------------------
EXPECTED_UNIQUE_KEYS = (
    ("doc_number_sequences", ("tenant_id", "fiscal_year")),
    ("document_types", ("tenant_id", "document_type")),
    ("document_template_versions", ("tenant_id", "template_id", "version_no")),
    ("statutory_baselines", ("tenant_id", "legal_class", "version")),
    ("legal_confirmation_records", ("tenant_id", "lq_id")),
    ("document_instances", ("tenant_id", "doc_number")),
    ("document_instances", ("tenant_id", "business_root_key", "revision_no")),
    ("document_deliveries", ("tenant_id", "execution_idempotency_key")),
    ("document_deliveries", ("tenant_id", "instance_id", "attempt_no")),
    ("fiscal_years", ("tenant_id", "fiscal_year")),
    ("statutory_book_entries", ("tenant_id", "source_event_ref", "entry_kind")),
    ("statutory_book_entries", ("tenant_id", "correction_event_ref")),
    ("statutory_book_entries", ("tenant_id", "corrects_entry_id", "correction_seq")),
    ("statutory_book_closures", ("tenant_id", "branch_id", "fiscal_year")),
    ("complaint_case_links", ("tenant_id", "complaint_id", "management_contract_id")),
    ("external_document_receipts",
     ("tenant_id", "external_namespace", "external_reference", "returned_file_hash")),
    ("delivery_execution_receipts", ("tenant_id", "delivery_id")),
    ("report_required_sets", ("tenant_id", "instance_id")),
    ("conclusion_events",
     ("tenant_id", "contract_id", "event_kind", "fact_at", "terms_version_key")),
    ("manual_verification_corrections", ("tenant_id", "original_verification_id")),
    ("manual_verification_correction_tasks", ("tenant_id", "correction_id")),
    ("legal_confirmation_versions", ("tenant_id", "lq_id", "version_no")),
    ("legal_confirmation_correction_tasks",
     ("tenant_id", "correction_id", "explanation_record_id")),
    ("legal_confirmation_historical_reviews", ("tenant_id", "explanation_record_id")),
)


def _unique_index_sets():
    rows = h.sql(
        "SELECT TABLE_NAME, INDEX_NAME, "
        "GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND NON_UNIQUE=0 "
        "GROUP BY TABLE_NAME, INDEX_NAME"
    )
    found = set()
    for line in rows.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            found.add((parts[0], tuple(parts[2].split(","))))
    return found


UNIQUE_SETS = _unique_index_sets()
for _tbl, _cols in EXPECTED_UNIQUE_KEYS:
    h.check(f"SC-M05 unique constraint present: {_tbl}({','.join(_cols)})",
            (_tbl, _cols) in UNIQUE_SETS,
            f"unique sets for {_tbl}: "
            f"{sorted(c for t, c in UNIQUE_SETS if t == _tbl)}")
h.check("SC-M05 detector rejects fabricated unique key (discrimination)",
        ("document_instances", ("tenant_id", "doc_number", "revision_no"))
        not in UNIQUE_SETS)

# ---------------------------------------------------------------------------
# S5-H2 (COV08-M07): record-level pre-restart snapshot. SC-08 previously
# compared only counts after a restart; here the actual business records
# (seed buildings/units/rent_charges) are digested row by row and their
# natural-key uniqueness is asserted, so the post-restart comparison
# below is an equality assertion over record content, not a recount.
# ---------------------------------------------------------------------------
RECORD_SPECS = (
    ("buildings", "tenant_id, building_code",
     "CONCAT(id, ':', tenant_id, ':', building_code, ':', building_name, ':', status)"),
    ("units", "tenant_id, building_id, unit_number",
     "CONCAT(id, ':', tenant_id, ':', building_id, ':', unit_number, ':', "
     "owner_party_id, ':', advertised_rent)"),
    ("rent_charges", "tenant_id, charge_code",
     "CONCAT(id, ':', tenant_id, ':', charge_code, ':', lease_id, ':', "
     "charge_type_id, ':', service_month, ':', amount, ':', status)"),
)


def _record_digest(table, expr):
    return h.sql(
        "SET SESSION group_concat_max_len=100000000; "
        f"SELECT SHA2(GROUP_CONCAT({expr} ORDER BY id SEPARATOR '|'), 256) "
        f"FROM {table}")


def _dup_key_count(table, key_cols):
    return int(h.sql(
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {table} "
        f"GROUP BY {key_cols} HAVING COUNT(*) > 1) d"))


pre_restart_records = {}
for _tbl, _keys, _expr in RECORD_SPECS:
    pre_restart_records[_tbl] = _record_digest(_tbl, _expr)
    h.check(f"SC-M07 pre-restart business records unique on natural key: {_tbl}",
            _dup_key_count(_tbl, _keys) == 0,
            f"dup key groups in {_tbl} on ({_keys})")

# 7. Idempotency: restart app container -> still healthy, migrations {1..20}, no duplicate tables
before_tables = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"
))
restart = subprocess.run(
    ["docker", "restart", h.APP_CONTAINER],
    capture_output=True, text=True, timeout=300,
)
# R4 fixture alignment (disclosed): poll the port this stack
# actually serves (harness BASE), not a hard-coded port of another
# stack; on the original stack BASE is 18299 and behaviour is
# unchanged.
healthy = (restart.returncode == 0) and h.wait_health(
    int(h.BASE.rsplit(":", 1)[1].strip("/")), seconds=180)
h.check("SC-07 app container restarts healthy", healthy,
        restart.stderr[:200] if restart.returncode != 0 else "health timeout")

after_tables = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"
))
after_versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) FROM rental_schema_migrations"
)
dup_tables = int(h.sql(
    "SELECT COUNT(*) FROM ("
    "SELECT TABLE_NAME FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() GROUP BY TABLE_NAME HAVING COUNT(*) > 1"
    ") d"
))
h.check("SC-08 post-restart tables == 235, migrations == {1..28}, no duplicates",
        after_tables == before_tables == 235
        and after_versions == expected_versions
        and dup_tables == 0,
        f"tables={after_tables}, versions={after_versions}, dups={dup_tables}")

# S5-H1 (COV08-M03): physical stored-file byte integrity. make_stored_file
# writes real bytes; verification must read them back and must FAIL when
# the physical bytes are tampered with or deleted (metadata row alone is
# not integrity evidence).
fid_m03, _sha_m03 = h.make_stored_file(tag="sc-m03", content=b"SCHEMA-M03-BYTES")
ok_m03, det_m03 = h.verify_stored_file_bytes(
    fid_m03, expected_content=b"SCHEMA-M03-BYTES")
h.check("SC-M03a stored file physical bytes read back & verified", ok_m03, det_m03)
key_m03 = h.sql(f"SELECT storage_key FROM stored_files WHERE id={fid_m03}")
h.write_stored_file_physical(key_m03, b"TAMPERED-BYTES")
ok_m03b, det_m03b = h.verify_stored_file_bytes(fid_m03)
h.check("SC-M03b tampered physical bytes detected (must not verify)",
        not ok_m03b, det_m03b)
h.delete_stored_file_physical(key_m03)
ok_m03c, det_m03c = h.verify_stored_file_bytes(fid_m03)
h.check("SC-M03c deleted physical file detected (must not verify)",
        not ok_m03c, det_m03c)

for _tbl, _keys, _expr in RECORD_SPECS:
    _post_digest = _record_digest(_tbl, _expr)
    h.check(f"SC-M07 post-restart record-level equality: {_tbl}",
            _post_digest == pre_restart_records[_tbl]
            and _dup_key_count(_tbl, _keys) == 0,
            f"pre={pre_restart_records[_tbl]} post={_post_digest}")

# ---------------------------------------------------------------------------
# S5-H2 (COV08-M05) failure counter-examples: the structural detector must
# (a) see a UNIQUE constraint that really enforces uniqueness, and
# (b) stop seeing it once the index is dropped -- i.e. the SC-M05
# assertions above would FAIL against a schema whose frozen constraint
# was broken. A scratch table is used so no frozen table is harmed; the
# app startup verifier is not re-run against the dropped index.
# ---------------------------------------------------------------------------
h.sql("DROP TABLE IF EXISTS sc_m05_probe")
h.sql("CREATE TABLE sc_m05_probe ("
      "id BIGINT AUTO_INCREMENT PRIMARY KEY, tenant_id BIGINT NOT NULL, "
      "probe_key VARCHAR(40) NOT NULL, "
      "UNIQUE KEY uq_sc_m05_probe (tenant_id, probe_key))")
h.check("SC-M05x probe unique constraint detected by structural assertion",
        ("sc_m05_probe", ("tenant_id", "probe_key")) in _unique_index_sets())
dup_insert = subprocess.run(
    ["docker", "exec", h.MYSQL_CONTAINER, "mysql",
     "--default-character-set=utf8mb4", f"-u{h.DB_USER}", f"-p{h.DB_PASS}",
     h.DB_NAME, "-N", "-e",
     "INSERT INTO sc_m05_probe (tenant_id, probe_key) VALUES (1, 'dup'); "
     "INSERT INTO sc_m05_probe (tenant_id, probe_key) VALUES (1, 'dup');"],
    capture_output=True, text=True, timeout=h.SQL_TIMEOUT)
h.check("SC-M05y duplicate insert rejected by the unique constraint itself",
        dup_insert.returncode != 0, dup_insert.stderr[:200])
h.sql("ALTER TABLE sc_m05_probe DROP INDEX uq_sc_m05_probe")
h.check("SC-M05z dropped unique constraint no longer detected (SC-M05 would fail)",
        ("sc_m05_probe", ("tenant_id", "probe_key")) not in _unique_index_sets())
h.sql("DROP TABLE sc_m05_probe")

h.finish()
