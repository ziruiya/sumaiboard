"""G1-05 B6 v25 schema verification (live, read-only).

Verifies the eleven B6 tables registered in acceptance 15.3 /
spec 18.4 (dunning_cases, dunning_contacts,
dunning_promise_allocations, inspection_plans,
inspection_occurrences, inspection_reminder_deliveries,
insurance_policies, vacancy_listings, work_order_records,
work_order_acceptances, work_order_changes), the PATCH-04-01
document subject dichotomy on document_instances (lease_id added,
management_contract_id relaxed to NULL, XOR CHECK), the F-B5-5 /
F-B5-6 two-stage carrier columns on deposit_refunds /
deposit_refund_attempts, the business-key UNIQUEs (dunning case
active identity triple, insurance (tenant, insurer, policy_number),
vacancy one-per-unit, work_order (tenant, expense_item_id,
order_seq), occurrence (plan, due_period_seq) and (plan,
due_period), reminder idempotency key including status) and the
NAMED CHECKs against information_schema -- the T-2 lesson:
existence-only checks are not accepted for this batch. Also reports
the fresh-stack table count.

Transitional disclosure (F-B4-6 pattern): on a pristine stack the
verify runs before any B6 suite activity; the table-count check is
stated for both the pristine state (product tables only, 223 at
v25 = 212 at v24 + 11 B6 tables) and the post-activity shared
regression stack (which may carry other suites' scratch tables).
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


TABLES = ("dunning_cases", "dunning_contacts",
          "dunning_promise_allocations", "inspection_plans",
          "inspection_occurrences", "inspection_reminder_deliveries",
          "insurance_policies", "vacancy_listings",
          "work_order_records", "work_order_acceptances",
          "work_order_changes")
for table in TABLES:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    expect(f"table exists: {table}", n == "1", n)

COLUMNS = (
    ("dunning_cases", "debtor_party_id", "bigint", "NO"),
    ("dunning_cases", "creditor_source", "varchar(32)", "NO"),
    ("dunning_cases", "active_identity", "varchar(191)", "YES"),
    ("dunning_contacts", "case_id", "bigint", "NO"),
    ("dunning_promise_allocations", "evidence_ref", "varchar(191)",
     "NO"),
    ("inspection_plans", "anchor_date", "date", "NO"),
    ("inspection_occurrences", "due_period", "varchar(40)", "NO"),
    ("inspection_occurrences", "evidence_ref", "varchar(191)", "YES"),
    ("inspection_occurrences", "correction_history", "json", "YES"),
    ("inspection_reminder_deliveries", "assignment_generation", "int",
     "NO"),
    ("insurance_policies", "insurer", "varchar(120)", "NO"),
    ("insurance_policies", "policy_number", "varchar(120)", "NO"),
    ("insurance_policies", "evidence_ref", "varchar(191)", "YES"),
    ("vacancy_listings", "unit_id", "bigint", "NO"),
    ("vacancy_listings", "drawing_file_id", "bigint", "YES"),
    ("work_order_records", "expense_item_id", "bigint", "NO"),
    ("work_order_records", "order_seq", "int", "NO"),
    ("work_order_records", "mirror_work_order_id", "bigint", "YES"),
    ("work_order_acceptances", "evidence_ref", "varchar(191)", "YES"),
    ("work_order_changes", "evidence_ref", "varchar(191)", "YES"),
    ("document_instances", "lease_id", "bigint", "YES"),
    ("document_instances", "management_contract_id", "bigint", "YES"),
    ("deposit_refunds", "resubmit_draft_by", "bigint", "YES"),
    ("deposit_refunds", "resubmit_draft_evidence", "varchar(255)",
     "YES"),
    ("deposit_refunds", "resubmit_draft_at", "datetime", "YES"),
    ("deposit_refunds", "resubmit_draft_decision", "varchar(191)",
     "YES"),
    ("deposit_refund_attempts", "pending_result", "varchar(32)", "YES"),
    ("deposit_refund_attempts", "pending_amount", "bigint", "YES"),
    ("deposit_refund_attempts", "pending_evidence", "varchar(255)",
     "YES"),
    ("deposit_refund_attempts", "verified_by", "bigint", "YES"),
)
for table, col, col_type, nullable in COLUMNS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE "
        f"TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}' "
        f"AND COLUMN_NAME='{col}' AND COLUMN_TYPE='{col_type}' "
        f"AND IS_NULLABLE='{nullable}'")
    expect(f"column {table}.{col} is {col_type} nullable={nullable}",
           n == "1", n)

UNIQUES = (
    ("dunning_cases", ("tenant_id", "active_identity")),
    ("dunning_contacts", ("tenant_id", "case_id", "contact_seq")),
    ("dunning_promise_allocations",
     ("tenant_id", "contact_id", "charge_id", "allocation_seq")),
    ("inspection_plans", ("tenant_id", "plan_key")),
    ("inspection_occurrences",
     ("tenant_id", "plan_id", "due_period_seq")),
    ("inspection_occurrences", ("tenant_id", "plan_id", "due_period")),
    ("inspection_reminder_deliveries",
     ("tenant_id", "plan_id", "due_period_seq", "recipient_user_id",
      "assignment_generation", "status")),
    ("insurance_policies", ("tenant_id", "insurer", "policy_number")),
    ("vacancy_listings", ("tenant_id", "unit_id")),
    ("work_order_records", ("tenant_id", "expense_item_id",
                            "order_seq")),
    ("work_order_records", ("tenant_id", "idempotency_key")),
    ("work_order_records", ("tenant_id", "mirror_work_order_id")),
    ("work_order_acceptances",
     ("tenant_id", "record_id", "acceptance_seq")),
    ("work_order_changes", ("tenant_id", "record_id", "change_seq")),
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
    ("dunning_cases", "ck_dc_creditor_source"),
    ("dunning_cases", "ck_dc_status"),
    ("dunning_contacts", "ck_dct_kind"),
    ("dunning_promise_allocations", "ck_dpa_kind"),
    ("inspection_plans", "ck_ip_target"),
    ("inspection_plans", "ck_ip_status"),
    ("inspection_plans", "ck_ip_interval"),
    ("inspection_occurrences", "ck_io_status"),
    ("inspection_reminder_deliveries", "ck_ird_status"),
    ("inspection_reminder_deliveries", "ck_ird_kind"),
    ("insurance_policies", "ck_ins_target"),
    ("insurance_policies", "ck_ins_target_kind"),
    ("insurance_policies", "ck_ins_dates"),
    ("vacancy_listings", "ck_vl_status"),
    ("work_order_records", "ck_wor_status"),
    ("work_order_records", "ck_wor_category"),
    ("work_order_acceptances", "ck_woa_result"),
    ("work_order_acceptances", "ck_woa_scope"),
    ("work_order_acceptances", "ck_woa_kind"),
    ("work_order_changes", "ck_woc_kind"),
    ("document_instances", "ck_di_subject_xor"),
)
for table, name in CHECKS:
    n = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
        f"WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME='{table}' "
        f"AND CONSTRAINT_NAME='{name}' AND CONSTRAINT_TYPE='CHECK'")
    expect(f"named check {name} on {table}", n == "1", n)

n = h.sql(
    "SELECT COUNT(*) FROM rental_schema_migrations WHERE version=25")
expect("migration v25 recorded", n == "1", n)

n = h.sql(
    "SELECT COUNT(*) FROM document_instances WHERE tenant_id=1 "
    "AND lease_id IS NOT NULL AND management_contract_id IS NOT NULL")
expect("PATCH-04-01 XOR holds on existing rows (no dual subjects)",
       n == "0", n)

total = int(h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
    "TABLE_SCHEMA=DATABASE()"))
print(f"INFO total tables on this stack: {total} "
      "(pristine product baseline at v25 = 223: 212 at v24 + 11 B6 "
      "tables; post-activity shared stacks may add scratch tables "
      "from other suites - F-B4-6 transitional disclosure)")
expect("fresh-stack table count is at least the v25 product count",
       total >= 223, str(total))

print(f"\nSUMMARY: {len(TABLES) + len(COLUMNS) + len(UNIQUES) + len(CHECKS) + 3 - len(FAILURES)} "
      f"PASS, {len(FAILURES)} FAIL")
sys.exit(len(FAILURES))
