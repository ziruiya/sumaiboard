"""G1-04 live schema tests: table counts, migrations {1..19}, 35 g104 tables,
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

# 1. Total tables == 172
total_tables = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"
))
h.check("SC-01 total tables == 172", total_tables == 172, f"got {total_tables}")

# 2. rental_schema_migrations == {1..19}
versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) FROM rental_schema_migrations"
)
expected_versions = ",".join(str(i) for i in range(1, 20))
h.check("SC-02 rental_schema_migrations == {1..19}",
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

# 7. Idempotency: restart app container -> still healthy, migrations {1..19}, no duplicate tables
before_tables = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE()"
))
restart = subprocess.run(
    ["docker", "restart", h.APP_CONTAINER],
    capture_output=True, text=True,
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
h.check("SC-08 post-restart tables == 172, migrations == {1..19}, no duplicates",
        after_tables == before_tables == 172
        and after_versions == expected_versions
        and dup_tables == 0,
        f"tables={after_tables}, versions={after_versions}, dups={dup_tables}")

h.finish()
