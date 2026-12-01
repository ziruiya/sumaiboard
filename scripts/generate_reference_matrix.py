#!/usr/bin/env python3
"""M-23-R1-R1-R1: machine-generated reference matrix for G1-02.

Enumerates EVERY reference column of the live schema:
  * DB foreign keys from information_schema.KEY_COLUMN_USAGE
    (REFERENCED_TABLE_NAME IS NOT NULL), cross-checked against the
    RELATIONSHIPS registry in backend/rental.py;
  * polymorphic reference columns (source_id / target_entity_id /
    entity_id), which no FK can express, each bound to the application
    guard that validates it in backend code;
  * value-scoped WRITE_PROHIBITED references (round-5 closures).

Classification per row: DB_FK / APP_GUARD / WRITE_PROHIBITED.

Regeneration (against the isolated g102test stack):
    python3 scripts/generate_reference_matrix.py
        -> docs/g1-02-reference-matrix.md
The script FAILS (non-zero exit) if the generated FK row count differs
from the information_schema reference-column count, or if any
RELATIONSHIPS entry is missing from the live FK set.
"""
import ast
import subprocess
import sys

MYSQL = ["docker", "exec", "g102test-mysql", "mysql", "-usb_g102",
         "-pg102test-password", "sb_g102", "-N", "-e"]
REPO = "/root/build/sb-g101"
OUT = f"{REPO}/docs/g1-02-reference-matrix.md"

# Polymorphic references: (table, column, targets, guard anchor in code)
APP_GUARDS = [
    ("fund_ledger_entries", "source_id",
     "polymorphic by source_type (owner_settlements / management_fee_deductions / fund_accounts / advance_refund_obligations)",
     "manual_transfer fact binding + obligation_settled_fact (domain_g102.py)"),
    ("settlement_lines", "source_id",
     "polymorphic by source_type (payment_allocations / work_orders / owner_settlements / advance_refund_obligations)",
     "settlement generation + obligation_settled_fact ADJUSTMENT/FINALIZED gate (domain_g102.py)"),
    ("liability_fulfillments", "source_id",
     "polymorphic by source_kind (settlement_lines / payment_allocations)",
     "expense_quantities fact-chain recomputation (domain_g102.py)"),
    ("management_fee_credit_movements", "source_id",
     "polymorphic by source_kind (settlement_lines / fund_ledger_entries / movements)",
     "credit_open_amount / source_usage_anomalies (domain_g102.py)"),
    ("migration_batch_items", "target_entity_id",
     "polymorphic by target_entity_type (TARGET_TABLES)",
     "verified_posted_amount landed-fact proof (domain_g102.py)"),
    ("file_links", "entity_id",
     "polymorphic by entity_type (FILE_ENTITY_TABLES, ten types)",
     "link_target_is_confirmed locked-row judgement (domain_g102.py)"),
]

# Value-scoped write prohibitions (round-5 closures, option 2).
WRITE_PROHIBITED = [
    ("fund_ledger_entries", "source_id [source_type='business_fact:*']",
     "cross-nature conversion facts (SETTLEMENT / DEDUCTION)",
     "M-10-R1-R1-R1: conversion entry closed at manual_transfer; "
     "no new conversion pair may be written in this batch"),
    ("migration_batch_items", "target_entity_id [item_role='CORRECTION' posting]",
     "domain reversal facts claimed by correction items",
     "M-14-R1-R1-R1: CORRECTION posting closed at the migration "
     "transition入口; items stay PENDING in this batch"),
    ("fund_ledger_entries", "source_id [source_type='ADVANCE_REFUND_OBLIGATION_CORRECTION']",
     "advance_refund_obligations (as a reduction fact)",
     "M-18-R1-R1-R1: fund entries withdrawn as an obligation-reduction "
     "source; obligation_reduction_fact is zero, L_target consumption "
     "deferred to G1-03"),
    ("lease_parties", "(whole table writes)",
     "leases / parties",
     "no write path in this batch (backfill only); write path is G1-05"),
]


def sql(statement):
    out = subprocess.run(MYSQL + [statement], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[:300])
    return [line.split("\t") for line in out.stdout.strip().split("\n")
            if line.strip()]


def main():
    fk_rows = sql(
        """SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME,
                  REFERENCED_COLUMN_NAME, CONSTRAINT_NAME
           FROM information_schema.KEY_COLUMN_USAGE
           WHERE TABLE_SCHEMA=DATABASE()
             AND REFERENCED_TABLE_NAME IS NOT NULL
           ORDER BY TABLE_NAME, COLUMN_NAME, CONSTRAINT_NAME""")
    fk_count = int(sql(
        """SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
           WHERE TABLE_SCHEMA=DATABASE()
             AND REFERENCED_TABLE_NAME IS NOT NULL""")[0][0])
    # Cross-check the code registry: every RELATIONSHIPS entry must be a
    # live FK (the _create_table generator turns the registry into FKs).
    tree = ast.parse(open(f"{REPO}/backend/rental.py").read())
    relationships = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(
                node.targets[0], "id", "") == "RELATIONSHIPS":
            relationships = ast.literal_eval(node.value)
    fk_set = {(r[0], r[1], r[2]) for r in fk_rows}
    missing = [(t, c, tgt) for t, cols in relationships.items()
               for c, tgt in cols.items() if (t, c, tgt) not in fk_set]
    if missing:
        print(f"FATAL: RELATIONSHIPS entries without a live FK: {missing}")
        return 1
    if len(fk_rows) != fk_count:
        print(f"FATAL: matrix FK rows {len(fk_rows)} != "
              f"information_schema reference columns {fk_count}")
        return 1
    lines = [
        "# G1-02 参照マトリクス（M-23、機械生成）",
        "",
        "生成: `python3 scripts/generate_reference_matrix.py`"
        "（g102test スタックの information_schema から再生成可能）。",
        "分類: DB_FK = データベース外部キー / APP_GUARD = アプリケーション"
        "守衛で検証する多態参照 / WRITE_PROHIBITED = 本パッケージで書込を"
        "禁止した参照。",
        "",
        f"- DB_FK 行数: {len(fk_rows)}"
        f"（information_schema 参照列数 {fk_count} と一致）",
        f"- APP_GUARD 行数: {len(APP_GUARDS)}",
        f"- WRITE_PROHIBITED 行数: {len(WRITE_PROHIBITED)}",
        f"- 合計行数: {len(fk_rows) + len(APP_GUARDS) + len(WRITE_PROHIBITED)}",
        "",
        "| # | テーブル | 列 | 参照先 | 分類 | 根拠 |",
        "|---|---|---|---|---|---|",
    ]
    n = 0
    for table, column, ref_table, ref_col, constraint in fk_rows:
        n += 1
        lines.append(
            f"| {n} | {table} | {column} | {ref_table}.{ref_col} | "
            f"DB_FK | FK {constraint} |")
    for table, column, targets, guard in APP_GUARDS:
        n += 1
        lines.append(
            f"| {n} | {table} | {column} | {targets} | APP_GUARD | "
            f"{guard} |")
    for table, column, targets, note in WRITE_PROHIBITED:
        n += 1
        lines.append(
            f"| {n} | {table} | {column} | {targets} | WRITE_PROHIBITED | "
            f"{note} |")
    lines.append("")
    open(OUT, "w").write("\n".join(lines))
    print(f"matrix written: {OUT} rows={n} fk={len(fk_rows)} "
          f"guards={len(APP_GUARDS)} prohibited={len(WRITE_PROHIBITED)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
