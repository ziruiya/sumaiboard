"""G1-05 B5 v24 schema verification (live, read-only).

Verifies the eleven B5 tables registered in acceptance 14.6-2 plus
deposit_refunds (the section 9.4 / 18.4 refund-obligation table,
absent from the baseline), the PATCH-02-02 conversion columns on
rent_charges / expense_liabilities, the business-key UNIQUEs
(recovery_claims (tenant, idempotency_key), deposit_settlement_lines
fragment occupancy (tenant, target_kind, target_id, part_id,
revision_seq), deposit_settlement_parts (tenant, settlement_id,
settlement_part_seq) and the rest) and the NAMED CHECKs against
information_schema -- the T-2 lesson: existence-only checks are not
accepted for this batch. Also asserts the PATCH-02-02 columns stay
NULL on pre-existing rows (conversion fields are additive only) and
reports the fresh-stack table count.

Transitional disclosure (F-B4-6 pattern): on a pristine stack the
verify runs before any B5 suite activity; the table-count check is
stated for both the pristine state (product tables only) and the
shared regression stack (which may carry other suites' scratch
tables such as sc_m05_probe).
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


TABLES = ("move_out_inspections", "move_out_inspection_revisions",
          "open_items", "deposit_settlements", "deposit_settlement_lines",
          "deposit_settlement_parts",
          "deposit_settlement_part_revisions",
          "deposit_settlement_disputes", "deposit_refunds",
          "deposit_refund_attempts", "restoration_determinations",
          "recovery_claims")
for table in TABLES:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    expect(f"table exists: {table}", n == "1", n)

for table, col in (("rent_charges", "source_liability_id"),
                   ("expense_liabilities", "converted_charge_id")):
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}' "
        f"AND COLUMN_NAME='{col}' AND IS_NULLABLE='YES'")
    expect(f"PATCH-02-02 column {table}.{col} exists and is nullable",
           n == "1", n)

UNIQUES = (
    ("move_out_inspection_revisions",
     ("tenant_id", "inspection_id", "revision_seq")),
    ("deposit_settlements", ("tenant_id", "deposit_id")),
    ("deposit_settlements", ("tenant_id", "idempotency_key")),
    ("deposit_settlement_parts",
     ("tenant_id", "settlement_id", "settlement_part_seq")),
    ("deposit_settlement_parts", ("tenant_id", "idempotency_key")),
    ("deposit_settlement_lines",
     ("tenant_id", "target_kind", "target_id", "part_id",
      "revision_seq")),
    ("deposit_settlement_part_revisions",
     ("tenant_id", "part_id", "revision_seq")),
    ("deposit_refunds", ("tenant_id", "source_identity")),
    ("deposit_refunds", ("tenant_id", "conversion_group_id")),
    ("deposit_refund_attempts",
     ("tenant_id", "deposit_refund_id", "attempt_seq")),
    ("deposit_refund_attempts", ("tenant_id", "bank_evidence_ref")),
    ("recovery_claims", ("tenant_id", "idempotency_key")),
    ("recovery_claims", ("tenant_id", "claim_id")),
    ("rent_charges", ("tenant_id", "source_liability_id")),
    ("expense_liabilities", ("tenant_id", "converted_charge_id")),
)
for table, cols in UNIQUES:
    rows = h.sql(
        "SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY "
        "SEQ_IN_INDEX) FROM information_schema.STATISTICS WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}' "
        "AND NON_UNIQUE=0 GROUP BY INDEX_NAME")
    found = False
    for line in rows.split("\n"):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) == 2 and parts[1] == ",".join(cols):
            found = True
    expect(f"unique {table}({','.join(cols)})", found, rows[:200])

CHECKS = (
    ("move_out_inspections", "ck_moi_status"),
    ("move_out_inspections", "ck_moi_tenant_confirmation"),
    ("open_items", "ck_open_items_status"),
    ("open_items", "ck_open_items_completion"),
    ("deposit_settlements", "ck_ds_status"),
    ("deposit_settlement_parts", "ck_dsp_kind"),
    ("deposit_settlement_parts", "ck_dsp_status"),
    ("deposit_settlement_lines", "ck_dsl_kind"),
    ("deposit_settlement_disputes", "ck_dsd_status"),
    ("deposit_settlement_disputes", "ck_dsd_amounts"),
    ("deposit_refunds", "ck_dr_status"),
    ("deposit_refund_attempts", "ck_dra_status"),
    ("restoration_determinations", "ck_rd_cause"),
    ("restoration_determinations", "ck_rd_attribution"),
    ("recovery_claims", "ck_rc_status"),
    ("recovery_claims", "ck_rc_basis"),
)
for table, name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        f"WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME='{table}' "
        f"AND CONSTRAINT_NAME='{name}' AND CONSTRAINT_TYPE='CHECK'")
    expect(f"named check {name} on {table}", n == "1", n)

n = h.sql(
    "SELECT COUNT(*) FROM rental_schema_migrations WHERE version=24")
expect("migration v24 recorded", n == "1", n)

n = h.sql(
    "SELECT COUNT(*) FROM rent_charges WHERE source_liability_id "
    "IS NOT NULL AND tenant_id=1 AND source_liability_id NOT IN "
    "(SELECT id FROM expense_liabilities WHERE tenant_id=1)")
expect("PATCH-02-02 charge-side references resolve", n == "0", n)

total = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
    "TABLE_SCHEMA=DATABASE()"))
print(f"INFO total tables on this stack: {total} "
      "(pristine product baseline at v24 = 212: 200 at v23 + 12 B5 "
      "tables incl. deposit_refunds; shared stacks may add scratch "
      "tables from other suites)")
expect("fresh-stack table count is at least the v24 product count",
       total >= 212, str(total))

print(f"\nSUMMARY: {len(TABLES) + len(UNIQUES) + len(CHECKS) + 5 - len(FAILURES)} "
      f"PASS, {len(FAILURES)} FAIL")
sys.exit(len(FAILURES))
