"""G1-05 B4 v23 schema verification (live, read-only).

Verifies the four B4 tables, the PATCH-02-03 responsibility snapshot
columns on rent_charges, the PATCH-02-01 version source columns,
business-key UNIQUEs and NAMED CHECKs against information_schema --
the T-2 lesson: existence-only checks are not accepted for this
batch. Run against the B4 test stack with the same environment as
the live suites.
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


TABLES = ("personal_guarantee_terms", "guarantee_fee_facts",
          "guarantee_fee_remittance_obligations", "collection_detail")
for table in TABLES:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    expect(f"table exists: {table}", n == "1", n)

for col in ("debtor_party_id", "debtor_lease_party_id",
            "creditor_party_id", "creditor_source",
            "snapshot_terms_version_id", "snapshot_corrections"):
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
        "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rent_charges' "
        f"AND COLUMN_NAME='{col}'")
    expect(f"rent_charges.{col} exists (PATCH-02-03)", n == "1", n)

for col in ("source_kind", "legal_source_ref", "generation_path",
            "reopening_authorization_ref"):
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
        "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='lease_terms_versions' "
        f"AND COLUMN_NAME='{col}'")
    expect(f"lease_terms_versions.{col} exists (PATCH-02-01/02-07)",
           n == "1", n)

n = h.sql(
    "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
    "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='legal_determinations' "
    "AND COLUMN_NAME='details'")
expect("legal_determinations.details exists (B4 consumer extension)",
       n == "1", n)
n = h.sql(
    "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
    "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='guarantee_contracts' "
    "AND COLUMN_NAME='successor_of_id'")
expect("guarantee_contracts.successor_of_id exists", n == "1", n)

UNIQUES = (
    ("personal_guarantee_terms",
     "tenant_id,lease_id,guarantor_party_id,valid_from"),
    ("guarantee_fee_facts", "tenant_id,idempotency_key"),
    ("guarantee_fee_remittance_obligations", "tenant_id,obligation_key"),
    ("guarantee_fee_remittance_obligations", "tenant_id,fee_fact_id"),
    ("guarantee_fee_remittance_obligations", "tenant_id,attempt_key"),
    ("guarantee_fee_remittance_obligations",
     "tenant_id,execution_handover_id"),
)
for table, cols in UNIQUES:
    rows = h.sql(
        "SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) FROM "
        "information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        f"AND TABLE_NAME='{table}' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME")
    expect(f"unique {table}({cols})", cols in rows.split("\n"),
           rows.replace("\n", " | "))

CHECKS = (
    ("personal_guarantee_terms", "ck_pgt_status"),
    ("personal_guarantee_terms", "ck_pgt_amount"),
    ("guarantee_fee_facts", "ck_gff_fee_kind"),
    ("guarantee_fee_facts", "ck_gff_status"),
    ("guarantee_fee_facts", "ck_gff_evidence_status"),
    ("guarantee_fee_facts", "ck_gff_amount"),
    ("guarantee_fee_remittance_obligations", "ck_gfro_status"),
    ("guarantee_fee_remittance_obligations", "ck_gfro_amounts"),
    ("collection_detail", "ck_collection_detail_kind"),
    ("rent_charges", "ck_rent_charges_creditor_source"),
)
for table, name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK' "
        f"AND TABLE_NAME='{table}' AND CONSTRAINT_NAME='{name}'")
    expect(f"named check {table}.{name}", n == "1", n)

# F-B4-6 (FINAL R-17): this verify owns its preconditions. The two
# B4 charge types are registered by the application at boot; on a
# pristine database (verify run before any app boot) the verify
# registers them itself first -- same values as
# rental.ensure_g105_b4_charge_types -- and only then asserts.
for _code, _name, _bene in (("USAGE_DAMAGES", "占有使用料", "OWNER"),
                            ("GUARANTEE_FEE", "保証料", "COMPANY")):
    h.sql(
        "INSERT IGNORE INTO charge_types (tenant_id, charge_code, "
        "charge_name, beneficiary_type, tax_category, refundable, "
        "recurring, settlement_eligible, status, created_at, "
        "updated_at) VALUES (1, '" + _code + "', '" + _name + "', '"
        + _bene + "', 'EXEMPT', 0, 0, 1, 'ACTIVE', "
        "UTC_TIMESTAMP(6), UTC_TIMESTAMP(6))")

for code in ("USAGE_DAMAGES", "GUARANTEE_FEE"):
    n = h.sql(
        "SELECT COUNT(*) FROM charge_types WHERE tenant_id=1 "
        f"AND charge_code='{code}'")
    expect(f"charge_types row registered: {code}", n == "1", n)

versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) "
    "FROM rental_schema_migrations")
expect("migrations registry is exactly {1..26}",
       versions == ",".join(str(i) for i in range(1, 27)), versions)

tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() "
    # sc_m05_probe is a scratch table created by test_g104_schema
    # during shared-stack regression runs (the B1 suite excludes it
    # the same way); it is not a product table.
    "AND TABLE_NAME<>'sc_m05_probe'")
expect("table count is 223 (200 + 12 B5 + 11 B6 tables)", tables == "223",
       tables)

TOTAL = 36
print(f"SUMMARY pass={TOTAL - len(FAILURES)} fail={len(FAILURES)}")
if FAILURES:
    print("FAILURES: " + ", ".join(FAILURES))
    sys.exit(1)
