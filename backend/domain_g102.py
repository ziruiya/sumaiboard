"""G1-02 frozen domain model services (spec sumaiboard-g1-02 V1.0).

Rework R1 (GPT round-1 NO-GO, M-01..M-41): terms-version chain rebuild with
parallel-amendment synthesis, fail-closed share gate consumption, fund
account identity/default/transfer discipline, evidence-bound migration
transitions, shared disposition evidence with confirm-time recomputation,
spec 6.2 / 7.4 recalculation views, section-14 role matrix, verified file
registration and fact-based file-link protection.
"""

import hashlib
import json
import os
import re
import uuid
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pymysql.err import IntegrityError, OperationalError

from backend import rental
from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g102")

# Fallback role map; main passes its own _normalized_role (the single
# canonical ACCOUNT_ROLES in backend/main.py) so the two cannot drift (M-28).
NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}
ADMIN_READ_ROLES = {"executive", "hq_finance", "manager", "advisor", "hr"}

BANK_CODE_RE = re.compile(r"[0-9]{4}")
BRANCH_CODE_RE = re.compile(r"[0-9]{3}")
ACCOUNT_NUMBER_RE = re.compile(r"[0-9]{7}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
BANK_ACCOUNT_TYPES = {"ORDINARY", "CURRENT"}
FUND_ACCOUNT_TYPES = {"OWNER_FUNDS", "COMPANY_FUNDS"}
CAPABILITIES = {"CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"}
FUND_CATEGORY_BY_TYPE = {"OWNER_FUNDS": "UNALLOCATED", "COMPANY_FUNDS": "COMPANY_FUNDS"}
ACQUISITION_REASONS = {"PURCHASE", "INHERITANCE", "GIFT", "TRANSFER", "INITIAL", "OTHER"}
LINK_ROLES = {"PHOTO", "ESTIMATE", "REPORT", "EVIDENCE", "OTHER"}
VISIBILITY_CLASSES = {"INTERNAL", "OWNER_VISIBLE", "TENANT_VISIBLE"}
MIGRATION_KINDS = {"INITIAL_ONBOARDING", "OPENING_ADJUSTMENT"}

# Spec 12.1 file-link entity registry (exactly the frozen ten values).
FILE_ENTITY_TABLES = {
    "BUILDING": "buildings",
    "UNIT": "units",
    "MANAGEMENT_CONTRACT": "management_contracts",
    "LEASE": "leases",
    "WORK_ORDER": "work_orders",
    "INSPECTION": "inspections",
    "BANK_EVIDENCE": "bank_evidences",
    "DOCUMENT_INSTANCE": "document_instances",
    "COMPLAINT": "complaints",
    "MIGRATION_BATCH": "migration_batches",
}

# Migration item target tables by target_entity_type.
TARGET_TABLES = {
    "DEPOSIT": "deposits", "FUND_ENTRY": "fund_ledger_entries",
    "PAYMENT": "payments", "CHARGE": "rent_charges",
    "EXPENSE_ITEM": "expense_items", "SETTLEMENT": "owner_settlements",
    "OBLIGATION": "remittance_obligations", "ACCRUAL": "management_fee_accruals",
    "CONTRACT": "management_contracts", "LEASE": "leases",
}

CHANGE_TYPES = {
    "management": {"FEE_TERMS", "SCHEDULE_TERMS", "CONTACT_TERMS", "DESTINATION",
                   "UNITS", "TERM", "BRANCH", "OTHER"},
    "lease": {"FEE_TERMS", "SCHEDULE_TERMS", "CONTACT_TERMS", "DESTINATION",
              "TERM", "RENT_TERMS", "BRANCH", "OTHER"},
}

# M-03-R1: the field whitelist is a kind x change_type x field matrix.
# A field not listed for the (kind, change_type) pair is rejected, even
# when the same field is legal under another change type or contract kind
# (e.g. rent_amount under a management FEE_TERMS amendment).
CHANGE_FIELD_MATRIX = {
    "management": {
        "FEE_TERMS": {"fee_plan_id"},
        "SCHEDULE_TERMS": {"settlement_cutoff_day", "remittance_day"},
        "CONTACT_TERMS": {"contact_note", "deposit_custodian"},
        "DESTINATION": {"payee_destination_id", "payee_party_id"},
        "UNITS": {"unit_ids"},
        "TERM": {"start_date", "end_date"},
        "BRANCH": {"branch_id"},
        "OTHER": {"deposit_custodian"},
    },
    "lease": {
        "FEE_TERMS": set(),
        "SCHEDULE_TERMS": {"payment_due_day"},
        "CONTACT_TERMS": {"contact_note"},
        "DESTINATION": set(),
        "TERM": {"start_date", "scheduled_end_date"},
        "RENT_TERMS": {"rent_amount", "common_fee_amount", "deposit_amount",
                       "key_money_amount", "proration_rule"},
        "BRANCH": set(),
        "OTHER": {"proration_rule"},
    },
}
DEPOSIT_CUSTODIAN_VALUES = {"COMPANY", "OWNER", "OTHER"}
PRORATION_RULE_VALUES = {"ACTUAL_DAYS_FLOOR"}

# M-13-R1: a migration item may only be marked POSTED when the landed
# target fact itself proves the amount: the target row must carry this
# batch's migration_batch_id (the landing linkage) and its amount column
# must equal the item's source amount. CONTRACT / LEASE targets carry no
# amount fact, so they can never verify a posting.
TARGET_AMOUNT_COLUMNS = {
    "DEPOSIT": ("deposits", "agreed_amount"),
    "FUND_ENTRY": ("fund_ledger_entries", "amount"),
    "PAYMENT": ("payments", "amount"),
    "CHARGE": ("rent_charges", "amount"),
    "EXPENSE_ITEM": ("expense_items", "amount"),
    "SETTLEMENT": ("owner_settlements", "payable_amount"),
    "OBLIGATION": ("remittance_obligations", "amount"),
    "ACCRUAL": ("management_fee_accruals", "accrued_amount"),
}


def _in_set(value, options):
    """Membership test that never raises on unhashable / non-string JSON
    input (M-33-R1): such input is simply not a member, so callers reject
    it with 422 instead of leaking a 500."""
    return isinstance(value, str) and value in options


def invalid(message):
    raise HTTPException(422, message)


def conflict(message):
    raise HTTPException(409, message)


def _is_int(value):
    return type(value) is int


def _check_str(value, field, max_len, *, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        invalid(f"{field} が正しくありません")
    return value


def _check_day(value, field):
    if not _is_int(value) or not 1 <= value <= 31:
        invalid(f"{field} は1〜31の日で指定してください")
    return value


def _check_money(value, field, *, allow_zero=True):
    if not _is_int(value) or value < 0 or (not allow_zero and value == 0):
        invalid(f"{field} は0以上の整数で指定してください")
    return value


def _check_date(value, field):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        invalid(f"{field} の日付が正しくありません")


def register_g102_routes(app, connect, require_actor, audit, normalize_role=None):
    def role_of(actor):
        if normalize_role is not None:
            return normalize_role(actor.account_role)
        return NORMALIZED_ROLES.get(actor.account_role, actor.account_role)

    def require_roles(*roles):
        def dependency(actor=Depends(require_actor)):
            if role_of(actor) not in roles:
                raise HTTPException(403, "この操作を行う権限がありません")
            return actor

        return dependency

    admin_read = require_roles(*ADMIN_READ_ROLES)
    executive = require_roles("executive")
    finance = require_roles("hq_finance", "executive")
    manager = require_roles("manager", "executive")
    finance_read = require_roles("executive", "hq_finance", "manager")

    def get(db, table, row_id, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?{suffix}",
            (TENANT_ID, row_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "指定されたデータが見つかりません")
        return row

    def insert(db, actor, table, values):
        values = dict(values, tenant_id=TENANT_ID,
                      created_by=actor.user_id, updated_by=actor.user_id)
        placeholders = ", ".join("?" for _ in values)
        return db.execute(
            f"INSERT INTO {table} ({', '.join(values)}) VALUES ({placeholders})",
            tuple(values.values()),
        ).lastrowid

    def update(db, actor, table, row, values):
        if not values:
            return
        assignments = ", ".join(f"{key}=?" for key in values)
        result = db.execute(
            f"""UPDATE {table} SET {assignments}, updated_by=?, updated_at=UTC_TIMESTAMP(6),
                version=version+1 WHERE tenant_id=? AND id=? AND version=?""",
            (*values.values(), actor.user_id, TENANT_ID, row["id"], row["version"]),
        )
        if result.rowcount != 1:
            conflict("他の操作で更新されました。最新のデータを読み込んでください")

    def check_version(payload, row):
        version = payload.pop("version", None)
        if type(version) is not int or version < 1:
            invalid("更新には version が必要です")
        if version != row["version"]:
            conflict("他の操作で更新されました。最新のデータを読み込んでください")

    def write(operation):
        try:
            with connect() as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                return operation(db)
        except IntegrityError as error:
            if error.args[0] == 1062:
                conflict("一意制約に違反しています（重複登録）")
            if error.args[0] == 1452:
                invalid("参照先のデータが見つかりません")
            raise
        except OperationalError as error:
            if error.args[0] in {1205, 1213}:
                conflict("同時に変更されています。最新のデータを読み込んでください")
            raise

    def body_of(payload, allowed, required=()):
        if not isinstance(payload, dict):
            invalid("リクエスト形式が正しくありません")
        unknown = payload.keys() - set(allowed)
        if unknown:
            invalid(f"指定・変更できない項目です（{', '.join(sorted(map(str, unknown)))}）")
        missing = [key for key in required if payload.get(key) is None]
        if missing:
            invalid(f"必須項目を入力してください（{', '.join(missing)}）")
        return {key: payload[key] for key in allowed if key in payload}

    def month_closed(db, day):
        rows = db.execute(
            "SELECT status FROM month_closes WHERE period=?", (day.replace(day=1),),
        ).fetchall()
        return any(row["status"] == "CLOSED" for row in rows)

    def table_exists(db, table):
        return db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""", (table,),
        ).fetchone() is not None

    # ------------------------------------------------------------------
    # Branches (spec 13.1; status domain ACTIVE/CLOSED, M-26)
    # ------------------------------------------------------------------
    @router.get("/branches", dependencies=[Depends(admin_read)])
    def list_branches():
        with connect() as db:
            return db.execute(
                "SELECT * FROM branches WHERE tenant_id=? ORDER BY id", (TENANT_ID,),
            ).fetchall()

    @router.post("/branches", status_code=201)
    def create_branch(payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("branch_code", "branch_name", "address", "phone"),
                         required=("branch_code", "branch_name"))
        _check_str(values["branch_code"], "branch_code", 40)
        _check_str(values["branch_name"], "branch_name", 120)

        def operation(db):
            row_id = insert(db, actor, "branches", dict(values, status="ACTIVE"))
            audit(db, actor.user_id, "g102.branches.create", "branches", row_id,
                  values["branch_code"])
            return get(db, "branches", row_id)

        return write(operation)

    @router.patch("/branches/{row_id}")
    def update_branch(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            row = get(db, "branches", row_id, lock=True)
            check_version(payload, row)
            values = body_of(payload, ("branch_name", "address", "phone", "status"))
            if "status" in values:
                if not _in_set(values["status"], ("ACTIVE", "CLOSED")):
                    invalid("店舗 status は ACTIVE / CLOSED のいずれかです")
                if values["status"] == "CLOSED" and row["status"] != "CLOSED":
                    buildings = db.execute(
                        "SELECT COUNT(*) AS n FROM buildings WHERE tenant_id=? AND branch_id=?",
                        (TENANT_ID, row_id)).fetchone()["n"]
                    contracts = db.execute(
                        """SELECT COUNT(*) AS n FROM management_contracts
                           WHERE tenant_id=? AND branch_id=? AND status='ACTIVE'""",
                        (TENANT_ID, row_id)).fetchone()["n"]
                    if buildings or contracts:
                        invalid(f"使用中の店舗は閉鎖できません（建物 {buildings} 件・有効な管理契約 {contracts} 件）")
            update(db, actor, "branches", row, values)
            audit(db, actor.user_id, "g102.branches.update", "branches", row_id,
                  json.dumps(values, ensure_ascii=False, default=str))
            return get(db, "branches", row_id)

        return write(operation)

    # ------------------------------------------------------------------
    # Ownership shares (spec 4; M-05 gate in rental, M-07 history guard)
    # ------------------------------------------------------------------
    @router.get("/units/{unit_id}/shares", dependencies=[Depends(finance_read)])
    def list_shares(unit_id: int):
        with connect() as db:
            get(db, "units", unit_id)
            return db.execute(
                """SELECT * FROM ownership_shares WHERE tenant_id=? AND unit_id=?
                   ORDER BY valid_from, id""",
                (TENANT_ID, unit_id),
            ).fetchall()

    @router.put("/units/{unit_id}/shares")
    def replace_shares(unit_id: int, payload: dict, actor=Depends(manager)):
        payload = dict(payload)

        def operation(db):
            unit = get(db, "units", unit_id, lock=True)
            values = body_of(payload, ("valid_from", "valid_to", "shares",
                                       "acquisition_reason"),
                             required=("valid_from", "shares", "acquisition_reason"))
            if not _in_set(values["acquisition_reason"], ACQUISITION_REASONS):
                invalid("取得事由（acquisition_reason）が正しくありません")
            valid_from = _check_date(values["valid_from"], "valid_from")
            valid_to = (_check_date(values["valid_to"], "valid_to")
                        if values.get("valid_to") else None)
            if valid_to is not None and valid_to <= valid_from:
                invalid("終了日は開始日より後にしてください")
            shares = values["shares"]
            if not isinstance(shares, list) or not shares:
                invalid("持分を1件以上指定してください")
            total = Fraction(0)
            seen = set()
            normalized = []
            for share in shares:
                if not isinstance(share, dict):
                    invalid("持分の形式が正しくありません")
                party_id = share.get("party_id")
                numerator, denominator = share.get("numerator"), share.get("denominator")
                if (type(party_id) is not int or type(numerator) is not int
                        or type(denominator) is not int or denominator <= 0 or numerator <= 0):
                    invalid("持分（party_id / numerator / denominator）が正しくありません")
                if party_id in seen:
                    invalid("同じ関係者の持分が重複しています")
                seen.add(party_id)
                party = get(db, "parties", party_id)
                if party["status"] != "ACTIVE":
                    invalid("有効な関係者を指定してください")
                frac = Fraction(numerator, denominator)
                total += frac
                normalized.append((party_id, frac))
            if total != 1:
                invalid("持分の合計はちょうど1でなければなりません")
            # M-06-R1-R1-R1: the unit row is already locked (get lock=True
            # above); the share rows that drive every decision below are
            # read FOR UPDATE too, so the judged set is the locked set.
            existing = db.execute(
                """SELECT * FROM ownership_shares WHERE tenant_id=? AND unit_id=?
                   AND valid_from < COALESCE(?, DATE '9999-12-31')
                   AND (valid_to IS NULL OR valid_to > ?) FOR UPDATE""",
                (TENANT_ID, unit_id, valid_to, valid_from),
            ).fetchall()
            # M-07-R1: partial overlaps are NOT rejected up front -- the
            # truncation paths below exist exactly for them. Historical
            # share facts are never bare-deleted: a row that began in the
            # past may only be truncated at the new start (and only when no
            # FINALIZED settlement / CLOSED month covers it); a row that
            # begins in the future may be deleted when fully covered, or
            # have its start shifted when it extends past the new period.
            today = date.today()
            new_end = valid_to or date(9999, 12, 31)
            # M-06-R1-R1-R1-R1: the FINALIZED/CLOSED guard for the
            # AFFECTED period runs FIRST, before the history/future
            # branch split below -- a future-dated share row must not
            # bypass it by taking the future branch. It also runs when
            # `existing` is empty (first registration for the period).
            _settled_months = [r["settlement_month"] for r in db.execute(
                """SELECT s.settlement_month FROM owner_settlements s
                   JOIN management_contract_units cu
                     ON cu.tenant_id=s.tenant_id AND cu.management_contract_id=s.management_contract_id
                   WHERE s.tenant_id=? AND cu.unit_id=? AND s.status='FINALIZED'
                     AND s.settlement_month >= ?
                     AND s.settlement_month < COALESCE(?, DATE '9999-12-31')
                   FOR UPDATE""",
                (TENANT_ID, unit_id, valid_from.replace(day=1), valid_to),
            ).fetchall()]
            _closed_months = []
            for _crow in db.execute(
                    """SELECT period FROM month_closes WHERE status='CLOSED'
                       AND period >= ? AND period < COALESCE(?, DATE '9999-12-31')
                       FOR UPDATE""",
                    (valid_from.replace(day=1), valid_to)).fetchall():
                _cp = _crow["period"]
                _closed_months.append(
                    _cp.replace(day=1) if isinstance(_cp, date)
                    else date(int(str(_cp)[:4]), int(str(_cp)[5:7]), 1))
            if _settled_months or _closed_months:
                # M-06-R1-R1-R1-R1-R1 (GPT round 6): the POLICY (a truly
                # unchanged registration over a protected period is
                # legal) is accepted, but the previous month-start
                # sampling equivalence check was not: it sampled only
                # each affected month's first day (missing mid-month
                # replacements) and, even when it passed, still fell
                # through to the DELETE/UPDATE/INSERT paths below,
                # rewriting rows that consumed facts may already have
                # read. Conservative whitelist instead: the ONLY shape
                # provably equivalent over the WHOLE affected period is
                # a LEGACY_SINGLE unit's FIRST explicit registration --
                # no pre-existing share rows at all -- naming the
                # current mirror holder (owner_party_id) alone at 100%.
                # There is no old row a consumed fact could have read,
                # so nothing it consumed is rewritten. Every other
                # replace_shares touching a FINALIZED/CLOSED period
                # (any rewrite of existing rows, EXPLICIT mode, holder
                # or ratio changes) is refused.
                _whitelist = (
                    not existing
                    and unit["share_mode"] == "LEGACY_SINGLE"
                    and len(normalized) == 1
                    and normalized[0][0] == unit["owner_party_id"]
                    and normalized[0][1] == Fraction(1))
                if not _whitelist:
                    invalid("確定済み精算または締め済み期間を含む持分は置換できません（更正手続きが必要です）")
            for row in existing:
                row_end = row["valid_to"] or date(9999, 12, 31)
                if row["valid_from"] >= today:
                    if row["valid_from"] < valid_from and valid_to is not None \
                            and row_end > new_end:
                        # M-07-R1-R1: the new period cuts the INSIDE of an
                        # existing future row. Truncate the left part and
                        # re-register the surviving right segment as its
                        # own row -- the right segment must never be
                        # silently dropped.
                        db.execute(
                            """UPDATE ownership_shares SET valid_to=?, updated_by=?,
                               updated_at=UTC_TIMESTAMP(6), version=version+1
                               WHERE tenant_id=? AND id=?""",
                            (valid_from, actor.user_id, TENANT_ID, row["id"]))
                        insert(db, actor, "ownership_shares", dict(
                            unit_id=unit_id, party_id=row["party_id"],
                            share_numerator=row["share_numerator"],
                            share_denominator=row["share_denominator"],
                            valid_from=valid_to, valid_to=row["valid_to"],
                            acquisition_reason=row["acquisition_reason"],
                        ))
                    elif row["valid_from"] >= valid_from and row_end <= new_end:
                        db.execute(
                            "DELETE FROM ownership_shares WHERE tenant_id=? AND id=?",
                            (TENANT_ID, row["id"]))
                    elif row["valid_from"] < valid_from:
                        # Future row spanning the new start: truncate its
                        # tail at the new start.
                        db.execute(
                            """UPDATE ownership_shares SET valid_to=?, updated_by=?,
                               updated_at=UTC_TIMESTAMP(6), version=version+1
                               WHERE tenant_id=? AND id=?""",
                            (valid_from, actor.user_id, TENANT_ID, row["id"]))
                    elif valid_to is not None and row_end > valid_to:
                        # Future row starting inside the new period but
                        # extending past its end: shift its start.
                        db.execute(
                            """UPDATE ownership_shares SET valid_from=?, updated_by=?,
                               updated_at=UTC_TIMESTAMP(6), version=version+1
                               WHERE tenant_id=? AND id=?""",
                            (valid_to, actor.user_id, TENANT_ID, row["id"]))
                    continue
                settled = len(db.execute(
                    """SELECT s.id FROM owner_settlements s
                       JOIN management_contract_units cu
                         ON cu.tenant_id=s.tenant_id AND cu.management_contract_id=s.management_contract_id
                       WHERE s.tenant_id=? AND cu.unit_id=? AND s.status='FINALIZED'
                         AND s.settlement_month >= ?
                         AND s.settlement_month < COALESCE(?, DATE '9999-12-31')
                       FOR UPDATE""",
                    (TENANT_ID, unit_id, row["valid_from"].replace(day=1),
                     row["valid_to"]),
                ).fetchall())
                closed = len(db.execute(
                    """SELECT period FROM month_closes WHERE status='CLOSED'
                       AND period >= ? AND period < COALESCE(?, DATE '9999-12-31')
                       FOR UPDATE""",
                    (row["valid_from"].replace(day=1), row["valid_to"]),
                ).fetchall())
                if settled or closed:
                    invalid("確定済み精算または締め済み期間を含む持分は置換できません（更正手続きが必要です）")
                if row["valid_from"] < valid_from and row_end > valid_from:
                    db.execute(
                        """UPDATE ownership_shares SET valid_to=?, updated_by=?,
                           updated_at=UTC_TIMESTAMP(6), version=version+1
                           WHERE tenant_id=? AND id=?""",
                        (valid_from, actor.user_id, TENANT_ID, row["id"]))
                    if valid_to is not None and row_end > valid_to:
                        # M-07-R1-R1: preserve the right segment of an
                        # internally-cut historical row as its own row.
                        insert(db, actor, "ownership_shares", dict(
                            unit_id=unit_id, party_id=row["party_id"],
                            share_numerator=row["share_numerator"],
                            share_denominator=row["share_denominator"],
                            valid_from=valid_to, valid_to=row["valid_to"],
                            acquisition_reason=row["acquisition_reason"],
                        ))
                else:
                    invalid("過去期間の持分は置換できません（期間終了または更正手続きが必要です）")
            for party_id, frac in normalized:
                insert(db, actor, "ownership_shares", dict(
                    unit_id=unit_id, party_id=party_id,
                    share_numerator=frac.numerator,
                    share_denominator=frac.denominator,
                    valid_from=valid_from, valid_to=valid_to,
                    acquisition_reason=values["acquisition_reason"],
                ))
            if unit["share_mode"] != "EXPLICIT":
                update(db, actor, "units", unit, {"share_mode": "EXPLICIT"})
            # Representative mirror (spec 4.2): largest holder, ties broken
            # by registration order -- but the mirror only ever reflects
            # the shares effective TODAY (M-07-R1). Registering a future
            # share set must not switch the mirror early; an already-ended
            # registration leaves the mirror to whatever is effective now.
            today = date.today()
            representative = None
            if valid_from <= today and (valid_to is None or valid_to > today):
                representative = max(normalized, key=lambda item: item[1])[0]
            else:
                current = db.execute(
                    """SELECT party_id, SUM(share_numerator / share_denominator) AS frac
                       FROM ownership_shares WHERE tenant_id=? AND unit_id=?
                         AND valid_from<=? AND (valid_to IS NULL OR valid_to>? )
                       GROUP BY party_id ORDER BY frac DESC, MIN(id) LIMIT 1""",
                    (TENANT_ID, unit_id, today, today)).fetchone()
                if current is not None:
                    representative = current["party_id"]
            if representative is not None:
                fresh_unit = get(db, "units", unit_id)
                if fresh_unit["owner_party_id"] != representative:
                    update(db, actor, "units", fresh_unit,
                           {"owner_party_id": representative})
            contracts = db.execute(
                """SELECT DISTINCT mc.id, mc.start_date, mc.end_date
                   FROM management_contract_units cu
                   JOIN management_contracts mc
                     ON mc.tenant_id=cu.tenant_id AND mc.id=cu.management_contract_id
                   WHERE cu.tenant_id=? AND cu.unit_id=? AND mc.status='ACTIVE'""",
                (TENANT_ID, unit_id),
            ).fetchall()
            for contract in contracts:
                seg_start = max(valid_from, contract["start_date"])
                seg_end = min(valid_to or date(9999, 12, 31),
                              contract["end_date"] or date(9999, 12, 31))
                if seg_start < seg_end:
                    violation = rental.g102_share_gate_violation(
                        db, unit_id, seg_start, seg_end)
                    if violation:
                        invalid(violation)
            audit(db, actor.user_id, "g102.shares.replace", "units", unit_id,
                  json.dumps({
                      "period": f"{valid_from}..{valid_to}",
                      "replaced": [{k: str(v) for k, v in row.items()
                                    if k in ("id", "party_id", "share_numerator",
                                             "share_denominator", "valid_from", "valid_to")}
                                   for row in existing],
                      "holders": len(normalized),
                  }, ensure_ascii=False))
            return {"unit_id": unit_id, "valid_from": valid_from, "valid_to": valid_to,
                    "shares": [{"party_id": pid, "numerator": f.numerator,
                                "denominator": f.denominator}
                               for pid, f in normalized]}

        return write(operation)

    # ------------------------------------------------------------------
    # Fund accounts (spec 5; M-08..M-12, M-29)
    # ------------------------------------------------------------------
    def validate_bank_fields(values, *, required):
        bank_code = values.get("bank_code")
        branch_code = values.get("branch_code")
        number = values.get("bank_account_number")
        account_type = values.get("bank_account_type")
        holder = values.get("bank_account_holder")
        if not required and all(v is None for v in
                                (bank_code, branch_code, number, account_type, holder)):
            return
        if not (isinstance(bank_code, str) and BANK_CODE_RE.fullmatch(bank_code)):
            invalid("銀行コードは数字4桁で入力してください")
        if not (isinstance(branch_code, str) and BRANCH_CODE_RE.fullmatch(branch_code)):
            invalid("支店コードは数字3桁で入力してください")
        if not _in_set(account_type, BANK_ACCOUNT_TYPES):
            invalid("預金種別が正しくありません")
        if not (isinstance(number, str) and ACCOUNT_NUMBER_RE.fullmatch(number)):
            invalid("口座番号は数字7桁で入力してください")
        if not (isinstance(holder, str) and holder.strip() and len(holder) <= 200):
            invalid("口座名義を入力してください")

    def bank_identity(values):
        return "|".join(str(values.get(key) or "") for key in
                        ("bank_code", "branch_code", "bank_account_type",
                         "bank_account_number"))

    def parse_capabilities(raw):
        if raw is None:
            return []
        if isinstance(raw, (str, bytes)):
            try:
                raw = json.loads(raw)
            except (ValueError, TypeError):
                invalid("capabilities の形式が正しくありません")
        if not (isinstance(raw, list) and all(isinstance(c, str) for c in raw)):
            invalid("capabilities の形式が正しくありません")
        if len(set(raw)) != len(raw) or any(c not in CAPABILITIES for c in raw):
            invalid("capabilities の値が正しくありません")
        return list(raw)

    def parse_default_flag(values, key):
        value = values.get(key)
        if value is None:
            return False
        if type(value) is not bool:
            invalid(f"{key} は真偽値で指定してください")
        return value

    def validate_default_eligibility(merged, capabilities):
        """One shared default-qualification rule for CREATE and PATCH (M-09)."""
        if merged.get("status") not in (None, "ACTIVE"):
            if merged.get("is_default_collect") or merged.get("is_default_payout"):
                invalid("有効（ACTIVE）でない口座はデフォルトに指定できません")
        if merged.get("is_default_collect") and "CAN_COLLECT" not in capabilities:
            invalid("収納デフォルトには CAN_COLLECT 能力が必要です")
        if merged.get("is_default_payout") and "CAN_PAYOUT" not in capabilities:
            invalid("送金デフォルトには CAN_PAYOUT 能力が必要です")

    def check_identity_unique(db, values, *, exclude_id=None):
        """Service-level identity check shared by CREATE/PATCH (M-08); the
        generated-column UNIQUE in migration v5 is the concurrency proof."""
        rows = db.execute(
            """SELECT id, status FROM fund_accounts WHERE tenant_id=?
               AND bank_code=? AND branch_code=? AND bank_account_type=?
               AND bank_account_number=?""",
            (TENANT_ID, values["bank_code"], values["branch_code"],
             values["bank_account_type"], values["bank_account_number"]),
        ).fetchall()
        warning = None
        for row in rows:
            if exclude_id is not None and row["id"] == exclude_id:
                continue
            if row["status"] != "CLOSED":
                conflict("同じ銀行口座が既に登録されています")
            warning = "閉鎖済み口座と同一の銀行口座です"
        return warning

    def mask_account(row, *, name_only=False):
        row = dict(row)
        if name_only:
            return {key: row.get(key) for key in
                    ("id", "account_code", "account_name", "account_type", "status")}
        number = row.get("bank_account_number")
        if number:
            row["bank_account_number"] = "****" + number[-3:]
        row.pop("bank_identity_key", None)
        if isinstance(row.get("capabilities"), (str, bytes)):
            row["capabilities"] = json.loads(row["capabilities"])
        for key in ("is_simulated", "is_default_collect", "is_default_payout"):
            if key in row:
                row[key] = bool(row[key])
        return row

    @router.get("/fund-accounts")
    def list_fund_accounts(actor=Depends(require_actor)):
        role = role_of(actor)
        if role not in ("executive", "hq_finance", "manager"):
            raise HTTPException(403, "この操作を行う権限がありません")
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM fund_accounts WHERE tenant_id=? ORDER BY id", (TENANT_ID,),
            ).fetchall()
            return [mask_account(row, name_only=(role == "manager")) for row in rows]

    @router.post("/fund-accounts", status_code=201)
    def create_fund_account(payload: dict, actor=Depends(executive)):
        values = body_of(payload, (
            "account_code", "account_name", "account_type", "is_simulated",
            "capabilities", "is_default_collect", "is_default_payout",
            "bank_code", "branch_code", "bank_account_type",
            "bank_account_number", "bank_account_holder",
        ), required=("account_code", "account_name", "account_type", "is_simulated"))

        def operation(db):
            if not _in_set(values["account_type"], FUND_ACCOUNT_TYPES):
                invalid("口座種別が正しくありません")
            if type(values["is_simulated"]) is not bool:
                invalid("is_simulated は真偽値で指定してください")
            _check_str(values["account_code"], "account_code", 40)
            _check_str(values["account_name"], "account_name", 120)
            bank_keys = ("bank_code", "branch_code", "bank_account_type",
                         "bank_account_number", "bank_account_holder")
            warning = None
            if values["is_simulated"]:
                if any(values.get(key) is not None for key in bank_keys):
                    invalid("模擬口座に実銀行情報は登録できません")
                for key in bank_keys:
                    values[key] = None
            else:
                validate_bank_fields(values, required=True)
                warning = check_identity_unique(db, values)
            capabilities = parse_capabilities(values.get("capabilities"))
            values["capabilities"] = json.dumps(capabilities)
            values["is_default_collect"] = parse_default_flag(values, "is_default_collect")
            values["is_default_payout"] = parse_default_flag(values, "is_default_payout")
            validate_default_eligibility(
                dict(values, status="ACTIVE"), capabilities)
            row_id = insert(db, actor, "fund_accounts", dict(values, status="ACTIVE"))
            audit(db, actor.user_id, "g102.fund_accounts.create", "fund_accounts",
                  row_id, values["account_code"])
            result = mask_account(get(db, "fund_accounts", row_id))
            if not values["is_simulated"] and warning:
                result["warning"] = warning
            return result

        return write(operation)

    @router.patch("/fund-accounts/{row_id}")
    def update_fund_account(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            row = get(db, "fund_accounts", row_id, lock=True)
            check_version(payload, row)
            if row["status"] == "CLOSED":
                invalid("閉鎖済み口座は変更できません")
            values = body_of(payload, (
                "account_name", "capabilities", "is_default_collect",
                "is_default_payout", "bank_code", "branch_code",
                "bank_account_type", "bank_account_number", "bank_account_holder",
            ))
            identity_keys = ("bank_code", "branch_code", "bank_account_type",
                             "bank_account_number")
            changed_identity = {key: values[key] for key in identity_keys
                                if key in values and values[key] != row[key]}
            if changed_identity:
                entries = db.execute(
                    """SELECT COUNT(*) AS n FROM fund_ledger_entries
                       WHERE tenant_id=? AND fund_account_id=?""",
                    (TENANT_ID, row_id),
                ).fetchone()["n"]
                if entries:
                    invalid("台帳記帳のある口座の銀行情報は変更できません")
            # M-09-R1: the PATCH result is validated as a whole, under
            # exactly the CREATE rules -- a simulated account may not gain
            # ANY bank field (holder included) through a partial PATCH,
            # and a real account's merged bank fields must always satisfy
            # the full format/identity rules, not only when the identity
            # quartet itself changed.
            merged = dict(row) | values
            bank_keys = ("bank_code", "branch_code", "bank_account_type",
                         "bank_account_number", "bank_account_holder")
            if row["is_simulated"]:
                if any(merged.get(key) is not None for key in bank_keys):
                    invalid("模擬口座に実銀行情報は登録できません")
            else:
                validate_bank_fields(merged, required=True)
                if changed_identity:
                    check_identity_unique(db, merged, exclude_id=row_id)
            if "account_name" in values:
                _check_str(values["account_name"], "account_name", 120)
            capabilities = parse_capabilities(
                values["capabilities"] if "capabilities" in values else row["capabilities"])
            if "capabilities" in values:
                values["capabilities"] = json.dumps(capabilities)
            for key in ("is_default_collect", "is_default_payout"):
                if key in values:
                    values[key] = parse_default_flag(values, key)
            merged = dict(row) | values
            validate_default_eligibility(
                {"status": row["status"],
                 "is_default_collect": bool(merged.get("is_default_collect")),
                 "is_default_payout": bool(merged.get("is_default_payout"))},
                capabilities)
            update(db, actor, "fund_accounts", row, values)
            # M-12: the audit trail records field names and a masked number
            # only; a full bank account number never enters the audit log.
            safe = {key: ("****" + str(value)[-3:] if key == "bank_account_number"
                          else value)
                    for key, value in values.items() if key != "capabilities"}
            safe["changed_fields"] = sorted(values.keys())
            audit(db, actor.user_id, "g102.fund_accounts.update", "fund_accounts",
                  row_id, json.dumps(safe, ensure_ascii=False, default=str))
            return mask_account(get(db, "fund_accounts", row_id))

        return write(operation)

    @router.post("/fund-accounts/{row_id}/close")
    def close_fund_account(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            row = get(db, "fund_accounts", row_id, lock=True)
            check_version(payload, row)
            if row["status"] == "CLOSED":
                conflict("既に閉鎖されています")
            blockers = []
            groups = db.execute(
                """SELECT management_contract_id, fund_category,
                      COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
                       ELSE -amount END),0) AS balance
                   FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?
                   GROUP BY management_contract_id, fund_category
                   HAVING balance <> 0 ORDER BY management_contract_id, fund_category""",
                (TENANT_ID, row_id),
            ).fetchall()
            for g in groups:
                blockers.append(
                    f"契約・区分別の残高が0ではありません"
                    f"（契約 {g['management_contract_id']}／区分 {g['fund_category']}"
                    f"／{int(g['balance'])}円）")
            # Unreconciled difference facts (spec 5.3): ledger entries in
            # this account that carry no contract attribution at all are
            # an un-attributed pool that must be reconciled first.
            unattr = db.execute(
                """SELECT COUNT(*) AS n FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?
                     AND management_contract_id IS NULL""",
                (TENANT_ID, row_id),
            ).fetchone()["n"]
            if unattr:
                blockers.append(f"未照合（契約帰属なし）の台帳分録が {unattr} 件あります")
            unallocated = db.execute(
                """SELECT COUNT(*) AS n FROM payments WHERE tenant_id=?
                   AND fund_account_id=? AND status='UNALLOCATED'""",
                (TENANT_ID, row_id),
            ).fetchone()["n"]
            if unallocated:
                blockers.append(f"未消込の入金が {unallocated} 件あります")
            # M-11-R1: no factual source link from a remittance obligation
            # to a fund account exists yet (the obligation names a
            # destination, not the paying account), and account numbers
            # must never be used to guess attribution (different banks
            # reuse the same 7-digit numbers; the payee's account is not
            # the payer's). Until G1-03 establishes that link, ANY open
            # obligation conservatively blocks closing any fund account.
            open_obligations = db.execute(
                """SELECT COUNT(*) AS n FROM remittance_obligations
                   WHERE tenant_id=? AND status IN ('OPEN','INSTRUCTED','UNKNOWN')""",
                (TENANT_ID,),
            ).fetchone()["n"]
            if open_obligations:
                blockers.append(
                    f"未完の送金義務が {open_obligations} 件あります"
                    "（資金口座との帰属リンクが未確立のため保守的に閉鎖を阻断します）")
            if blockers:
                conflict("口座を閉鎖できません：" + "／".join(blockers))
            # Spec 5.2 (M-28): closing revokes default designations in the
            # same transaction.
            update(db, actor, "fund_accounts", row,
                   {"status": "CLOSED", "is_default_collect": 0,
                    "is_default_payout": 0})
            audit(db, actor.user_id, "g102.fund_accounts.close", "fund_accounts",
                  row_id, row["account_code"])
            return mask_account(get(db, "fund_accounts", row_id))

        return write(operation)

    @router.post("/fund-accounts/transfers", status_code=201)
    def manual_transfer(payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "from_account_id", "to_account_id", "amount", "posting_date",
            "reason", "business_ref", "idempotency_key", "management_contract_id",
            "fund_category",
        ), required=("from_account_id", "to_account_id", "amount", "posting_date",
                     "reason", "idempotency_key"))

        def operation(db):
            if not _is_int(values["from_account_id"]) or not _is_int(values["to_account_id"]):
                invalid("口座を指定してください")
            _check_str(values["idempotency_key"], "idempotency_key", 120)
            _check_str(values["reason"], "reason", 500)
            first, second = sorted((values["from_account_id"], values["to_account_id"]))
            rows = {row["id"]: row for row in (
                get(db, "fund_accounts", first, lock=True),
                get(db, "fund_accounts", second, lock=True))}
            source, target = rows[values["from_account_id"]], rows[values["to_account_id"]]
            amount = values["amount"]
            if type(amount) is not int or amount <= 0:
                invalid("金額は正の整数で指定してください")
            if source["id"] == target["id"]:
                invalid("振替元と振替先が同じです")
            if source["status"] != "ACTIVE" or target["status"] != "ACTIVE":
                invalid("有効な口座間でのみ振替できます")
            if bool(source["is_simulated"]) != bool(target["is_simulated"]):
                invalid("模擬口座と実口座の間の振替はできません")
            for account in (source, target):
                if "CAN_INTERNAL" not in parse_capabilities(account["capabilities"]):
                    invalid("内部振替には両口座の CAN_INTERNAL 能力が必要です")
            posting_date = _check_date(values["posting_date"], "posting_date")
            group_id = "TR-" + hashlib.sha256(
                values["idempotency_key"].encode()).hexdigest()[:32]
            cross_type = source["account_type"] != target["account_type"]
            if cross_type:
                # M-10-R1-R1-R1 (option 2): the cross-nature conversion
                # entry is CLOSED in this batch. The rejection happens
                # before fact resolution, before any registration audit
                # write and before any ledger write, for every role --
                # hq_finance registration and executive confirmation are
                # both unreachable. Existing stored conversion facts stay
                # read-only and untouched. The conversion machinery below
                # (fact_resolution / conversion_usage / check_cumulative)
                # is retained for G1-03 but is unreachable from this API.
                # G1-03 B1: cross-nature conversions are owned by the
                # G1-03 engine (single semantics; this endpoint keeps
                # refusing them and points at the owning endpoint).
                invalid("資金性質変換は本バッチでは無効です。"
                        "跨性质转换は G1-03 引擎で承接します"
                        "（POST /api/rental/g103/transfers で指示を起票し、"
                        "executive 確認後に発生登記してください）")
            ref = values.get("business_ref")
            ref_match = re.fullmatch(
                r"(SETTLEMENT|DEDUCTION|ACCRUAL):([0-9]+)",
                ref if isinstance(ref, str) else "")
            # M-10-R1-R1: the idempotency fingerprint binds the COMPLETE
            # payload -- amount, accounts, date, reason, business fact,
            # management_contract_id and fund_category. The same key with
            # any of these changed is a conflict, never a replay.
            fingerprint = hashlib.sha256(json.dumps({
                "from": values["from_account_id"], "to": values["to_account_id"],
                "amount": amount, "posting_date": str(posting_date),
                "reason": values["reason"], "business_ref": ref,
                "management_contract_id": values.get("management_contract_id"),
                "fund_category": values.get("fund_category"),
            }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

            def fact_resolution():
                """Resolve (and LOCK) the business fact for a cross-type
                conversion. Returns (contract_id, fact_amount). The
                economic identity of a management-fee fact is unified:
                SETTLEMENT / DEDUCTION draw on the same root-accrual
                pools (see conversion_usage), so the same fee can never
                be converted twice under two type names. ACCRUAL is a
                receivable-occurrence fact: it does not prove recovered
                funds and is NOT a legal conversion source."""
                if not ref_match:
                    invalid("業務事実の参照（business_ref）は SETTLEMENT:<id> / DEDUCTION:<id> 形式で指定してください")
                ftype, fid = ref_match.group(1), int(ref_match.group(2))
                if ftype == "ACCRUAL":
                    invalid("ACCRUAL（债权発生事実）は回收済み資金を証明しないため、"
                            "性質変換の来源にはできません")
                if ftype == "SETTLEMENT":
                    fact = get(db, "owner_settlements", fid, lock=True)
                    if fact["status"] != "FINALIZED":
                        invalid("確定済み（FINALIZED）精算のみ業務事実にできます")
                    return fact["management_contract_id"], int(fact["management_fee"])
                fact = get(db, "management_fee_deductions", fid, lock=True)
                if fact["effective_status"] != "EFFECTIVE":
                    invalid("有効（EFFECTIVE）な管理費控除のみ業務事実にできます")
                root = get(db, "management_fee_accruals",
                           fact["root_accrual_id"], lock=True)
                return root["management_contract_id"], int(fact["amount"])

            def conversion_usage():
                """Cumulative converted amounts per unified pool, from
                ALL stored conversion entries: root pools keyed by root
                accrual id, settlement pools keyed by settlement id. A
                stored SETTLEMENT conversion feeds both its settlement
                pool and (via its deductions) the root pools; a stored
                DEDUCTION conversion feeds its root pool and its
                settlement pool."""
                root_usage, settlement_usage = {}, {}
                entries = db.execute(
                    """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                       AND direction='OUT' AND source_type IN
                       ('business_fact:SETTLEMENT', 'business_fact:DEDUCTION')""",
                    (TENANT_ID,)).fetchall()
                for e in entries:
                    etype = e["source_type"].split(":", 1)[1]
                    eid = e["source_id"]
                    amt = int(e["amount"])
                    if etype == "SETTLEMENT":
                        settlement_usage[eid] = settlement_usage.get(eid, 0) + amt
                        deds = db.execute(
                            """SELECT root_accrual_id, amount FROM management_fee_deductions
                               WHERE tenant_id=? AND settlement_id=? AND effective_status='EFFECTIVE'""",
                            (TENANT_ID, eid)).fetchall()
                        total = sum(int(d["amount"]) for d in deds)
                        for d in deds:
                            if total:
                                share = Fraction(amt * int(d["amount"]), total)
                                root_usage[d["root_accrual_id"]] = \
                                    root_usage.get(d["root_accrual_id"], Fraction(0)) + share
                    elif etype == "DEDUCTION":
                        ded = db.execute(
                            """SELECT root_accrual_id, settlement_id FROM management_fee_deductions
                               WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, eid)).fetchone()
                        if ded is not None:
                            root_usage[ded["root_accrual_id"]] = \
                                root_usage.get(ded["root_accrual_id"], Fraction(0)) + amt
                            settlement_usage[ded["settlement_id"]] = \
                                settlement_usage.get(ded["settlement_id"], 0) + amt
                return root_usage, settlement_usage

            def check_cumulative():
                """Fact-level cumulative cap over the unified pools, run
                with the fact rows locked (fact_resolution locked them),
                so concurrent conversions against the same fact cannot
                both pass (M-10-R1-R1)."""
                ftype, fid = ref_match.group(1), int(ref_match.group(2))
                root_usage, settlement_usage = conversion_usage()
                if ftype == "SETTLEMENT":
                    fact = get(db, "owner_settlements", fid)
                    if settlement_usage.get(fid, 0) + amount > int(fact["management_fee"]):
                        invalid("業務事実の有効金額を超える振替はできません"
                                f"（事実金額 {int(fact['management_fee'])} 円・"
                                f"既変換 {settlement_usage.get(fid, 0)} 円）")
                    deds = db.execute(
                        """SELECT root_accrual_id, amount FROM management_fee_deductions
                           WHERE tenant_id=? AND settlement_id=? AND effective_status='EFFECTIVE'""",
                        (TENANT_ID, fid)).fetchall()
                    total = sum(int(d["amount"]) for d in deds)
                    for d in deds:
                        fam = db.execute(
                            """SELECT COALESCE(SUM(accrued_amount),0) AS a
                               FROM management_fee_accruals WHERE tenant_id=?
                                 AND (id=? OR original_accrual_id=?)""",
                            (TENANT_ID, d["root_accrual_id"],
                             d["root_accrual_id"])).fetchone()
                        share = (Fraction(amount * int(d["amount"]), total)
                                 if total else Fraction(0))
                        if root_usage.get(d["root_accrual_id"], Fraction(0)) + share \
                                > int(fam["a"]):
                            invalid("業務事実の有効金額を超える振替はできません"
                                    "（同一管理費の別種別変換と合算した累計が上限を超えます）")
                else:
                    ded = get(db, "management_fee_deductions", fid)
                    fam = db.execute(
                        """SELECT COALESCE(SUM(accrued_amount),0) AS a
                           FROM management_fee_accruals WHERE tenant_id=?
                             AND (id=? OR original_accrual_id=?)""",
                        (TENANT_ID, ded["root_accrual_id"],
                         ded["root_accrual_id"])).fetchone()
                    if root_usage.get(ded["root_accrual_id"], Fraction(0)) + amount \
                            > int(fam["a"]):
                        invalid("業務事実の有効金額を超える振替はできません"
                                "（同一管理費の別種別変換と合算した累計が上限を超えます）")
                    st = db.execute(
                        "SELECT management_fee FROM owner_settlements WHERE tenant_id=? AND id=?",
                        (TENANT_ID, ded["settlement_id"])).fetchone()
                    if st is not None and settlement_usage.get(
                            ded["settlement_id"], 0) + amount > int(st["management_fee"]):
                        invalid("業務事実の有効金額を超える振替はできません"
                                "（精算プールとの合算が上限を超えます）")

            existing = db.execute(
                """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                   AND transaction_group_id=? ORDER BY id""",
                (TENANT_ID, group_id)).fetchall()
            contract_id = values.get("management_contract_id")
            fact_amount = None
            if cross_type:
                contract_id, fact_amount = fact_resolution()
            category_out = values.get("fund_category") or \
                FUND_CATEGORY_BY_TYPE[source["account_type"]]
            _check_str(category_out, "fund_category", 32)
            if existing:
                stored_out = next((r for r in existing
                                   if r["direction"] == "OUT"), None)
                stored_in = next((r for r in existing
                                  if r["direction"] == "IN"), None)
                same_payload = (
                    stored_out is not None and stored_in is not None
                    and int(stored_out["amount"]) == amount
                    and stored_out["fund_account_id"] == source["id"]
                    and stored_in["fund_account_id"] == target["id"]
                    and stored_out["posting_date"] == posting_date
                    and stored_out["management_contract_id"] == contract_id
                    and stored_out["fund_category"] == category_out
                    and stored_out["reason"] == values["reason"])
                if same_payload and cross_type:
                    same_payload = (
                        ref_match is not None
                        and stored_out["source_type"] ==
                        f"business_fact:{ref_match.group(1)}"
                        and stored_out["source_id"] == int(ref_match.group(2)))
                if not same_payload:
                    conflict("冪等キーが異なる内容で再使用されました")
                return {"transaction_group_id": group_id,
                        "entry_ids": [row["id"] for row in existing],
                        "amount": int(stored_out["amount"]),
                        "idempotent_replay": True}
            if month_closed(db, posting_date):
                invalid("締め済み月には振替を記帳できません")
            if cross_type:
                if fact_amount is not None and fact_amount <= 0:
                    invalid("業務事実に変換可能な有効金額がありません")
                check_cumulative()
                # Dual control (spec 14): cross-nature conversions are
                # REGISTERED by hq_finance and CONFIRMED by an executive
                # (a different person). Registration writes only the
                # audit record of the request; the ledger pair is created
                # exclusively at confirmation.
                registrations = db.execute(
                    """SELECT * FROM audit_events
                       WHERE action='g102.fund_accounts.transfer_register'
                       AND object_type='fund_accounts' AND object_id=?
                       AND reason LIKE ?""",
                    (source["id"], group_id + ":%")).fetchall()
                role = role_of(actor)
                if role == "hq_finance":
                    for reg in registrations:
                        if reg["reason"] != f"{group_id}:{fingerprint}":
                            conflict("冪等キーが異なる内容で再使用されました")
                        return {"transaction_group_id": group_id,
                                "status": "PENDING_CONFIRMATION",
                                "amount": amount, "idempotent_replay": True}
                    audit(db, actor.user_id,
                          "g102.fund_accounts.transfer_register",
                          "fund_accounts", source["id"],
                          f"{group_id}:{fingerprint}")
                    return {"transaction_group_id": group_id,
                            "status": "PENDING_CONFIRMATION", "amount": amount}
                if role != "executive":
                    raise HTTPException(403, "性質変換は hq_finance の登記と executive の確認が必要です")
                mine = [r for r in registrations
                        if r["reason"] == f"{group_id}:{fingerprint}"]
                if not mine:
                    if registrations:
                        conflict("冪等キーが異なる内容で再使用されました")
                    raise HTTPException(
                        403, "性質変換には hq_finance による先行登記が必要です"
                             "（登記→役員確認の二名制御）")
                if any(r["actor_id"] == actor.user_id for r in mine):
                    invalid("登记者と同じユーザーは性質変換を確認できません")
                source_type = f"business_fact:{ref_match.group(1)}"
                source_id = int(ref_match.group(2))
            else:
                if not _is_int(contract_id):
                    invalid("同性質の振替では契約帰属（management_contract_id）が必要です")
                get(db, "management_contracts", contract_id)
                source_type, source_id = "fund_account", None
            category = category_out
            # Funds qualification: the source must actually hold the amount
            # in the same contract/category attribution (M-10).
            # Locking read (M-10-R1-R1-R1): the attribution rows are read
            # FOR UPDATE inside this transaction, so two concurrent
            # same-type transfers against one attribution serialize on
            # the row locks and the second sees the first's committed
            # pair -- the balance can never be spent twice or go negative.
            balance_rows = db.execute(
                """SELECT direction, amount FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?
                     AND management_contract_id <=> ? AND fund_category=?
                   FOR UPDATE""",
                (TENANT_ID, source["id"], contract_id, category),
            ).fetchall()
            balance = sum(int(r["amount"]) if r["direction"] == "IN"
                          else -int(r["amount"]) for r in balance_rows)
            if int(balance) < amount:
                invalid("振替元の資金（契約・区分帰属）が不足しています")
            month = posting_date.replace(day=1)
            entry_ids = []
            for account, direction in ((source, "OUT"), (target, "IN")):
                entry_id = insert(db, actor, "fund_ledger_entries", dict(
                    entry_code="LE-" + hashlib.sha256(
                        f"{group_id}:{direction}".encode()).hexdigest()[:24],
                    transaction_group_id=group_id,
                    fund_account_id=account["id"],
                    management_contract_id=contract_id,
                    fund_category=category if direction == "OUT"
                    else (values.get("fund_category")
                          or FUND_CATEGORY_BY_TYPE[target["account_type"]]),
                    entry_type="MANUAL_TRANSFER", direction=direction, amount=amount,
                    posting_date=posting_date, accounting_month=month,
                    source_type=source_type,
                    source_id=(source_id if source_type.startswith("business_fact")
                               else (target["id"] if direction == "OUT" else source["id"])),
                    reason=values["reason"] + (f" [{values['business_ref']}]"
                                               if cross_type else ""),
                ))
                entry_ids.append(entry_id)
            audit(db, actor.user_id, "g102.fund_accounts.transfer", "fund_accounts",
                  source["id"], f"{group_id}: {amount} -> {target['id']}")
            # M-16: a new fund fact can change disposition evidence.
            # M-16-R1-R1-R1-R1-R1: fact-side trigger for the contract
            # this transfer's ledger entries belong to (primary); the
            # batch sweep remains as a supplementary pass.
            revalidate_skipped_for_fact_contracts(db, actor, [contract_id])
            revalidate_all_confirmed_skipped(db, actor)
            return {"transaction_group_id": group_id, "entry_ids": entry_ids,
                    "amount": amount}

        return write(operation)

    # ------------------------------------------------------------------
    # Amendments + terms versions (spec 3; M-01..M-04, M-19, M-20)
    # ------------------------------------------------------------------
    def snapshot_of(db, kind, row):
        return (rental._g102_terms_snapshot_contract(db, row)
                if kind == "management" else rental._g102_terms_snapshot_lease(row))

    def validate_change_fields(db, kind, row, change_type, changes,
                               effective_date=None, base_snapshot=None):
        """Whitelist + reference/range validation for one amendment's delta.
        Runs at registration and again, inside the lock, at confirmation
        (M-03/M-04). Returns the normalized delta to apply to a snapshot."""
        if not _in_set(change_type, CHANGE_TYPES[kind]):
            invalid("change_type が正しくありません")
        if not isinstance(changes, dict) or not changes:
            invalid("変更内容を指定してください")
        identity_fields = ({"owner_party_id", "principal_party_id",
                            "contract_code"}
                           if kind == "management" else
                           {"tenant_party_id", "guarantor_party_id", "unit_id",
                            "lease_code"})
        if kind == "management" and "payee_party_id" in changes \
                and change_type != "DESTINATION":
            invalid("送金先関係者（payee）の変更は DESTINATION 変更でのみ指定できます")
        hit = identity_fields & changes.keys()
        if hit:
            invalid(f"変更で当事者・対象は変更できません（{', '.join(sorted(hit))}）。"
                    "新契約として締結してください")
        if "payee_destination_id" in changes and change_type != "DESTINATION":
            invalid("送金先の変更は DESTINATION 変更でのみ指定できます")
        # M-03-R1: kind x change_type x field matrix gate. Anything not
        # listed for this exact pair is rejected before value validation,
        # so e.g. a lease-only money field can never ride a management
        # FEE_TERMS amendment.
        allowed_fields = CHANGE_FIELD_MATRIX[kind][change_type]
        for key in changes:
            if key in ("fee_plan_version", "fee_plan_snapshot") \
                    and "fee_plan_id" in changes:
                continue  # derived from fee_plan_id below, never client-set
            if key not in allowed_fields:
                invalid(f"この変更種別（{change_type}）では変更できない項目です（{key}）")
        if kind == "management" and "payee_party_id" in changes:
            # M-03-R1-R1: a payee change is legal ONLY through DESTINATION
            # and only when bound to an already-confirmed (ACTIVE)
            # destination version OF THE NEW PAYEE (spec 3.3 / 9.5).
            new_payee = changes["payee_party_id"]
            dest_id = changes.get("payee_destination_id")
            if not _is_int(new_payee):
                invalid("payee_party_id が正しくありません")
            get(db, "parties", new_payee)
            if not _is_int(dest_id):
                invalid("payee 変更には確定済み送金先バージョン（payee_destination_id）が必要です")
            dest = get(db, "remittance_destinations", dest_id)
            if dest["status"] != "ACTIVE":
                invalid("確定済み（ACTIVE）の送金先バージョンのみ指定できます")
            if effective_date is not None \
                    and dest["effective_from"] > effective_date:
                # M-03-R1-R1-R1: ACTIVE is not enough -- the destination
                # version must already be IN EFFECT on the amendment's
                # effective_date.
                invalid("送金先バージョンは変更の効力発生日時点で有効でなければなりません"
                        f"（送金先の効力発生日 {dest['effective_from']} > 変更効力発生日 {effective_date}）")
            if dest["payee_party_id"] != new_payee:
                invalid("送金先バージョンは新しい payee のものを指定してください")
        delta = {}
        for key, value in changes.items():
            if key in ("fee_plan_version", "fee_plan_snapshot") and "fee_plan_id" in changes:
                continue  # derived from fee_plan_id below, never client-set
            if key == "fee_plan_id":
                if not _is_int(value):
                    invalid("fee_plan_id が正しくありません")
                plan = get(db, "fee_plans", value)
                delta["fee_plan_id"] = value
                delta["fee_plan_version"] = plan["plan_version"]
                delta["fee_plan_snapshot"] = {
                    "plan_code": plan["plan_code"], "plan_name": plan["plan_name"],
                    "plan_version": plan["plan_version"],
                    "rate": str(plan["rate"]),
                    "calculation_basis": plan["calculation_basis"],
                    "included_charge_types": plan["included_charge_types"]
                    if not isinstance(plan["included_charge_types"], str)
                    else json.loads(plan["included_charge_types"]),
                    "tax_inclusive": bool(plan["tax_inclusive"]),
                    "tax_rate": str(plan["tax_rate"]),
                    "vacancy_exempt": bool(plan["vacancy_exempt"]),
                    "rounding_rule": plan["rounding_rule"],
                    "minimum_fee": plan["minimum_fee"],
                }
            elif key in ("settlement_cutoff_day", "remittance_day", "payment_due_day"):
                delta[key] = _check_day(value, key)
            elif key in ("rent_amount", "common_fee_amount", "deposit_amount",
                         "key_money_amount"):
                delta[key] = _check_money(value, key)
            elif key == "branch_id":
                if not _is_int(value):
                    invalid("branch_id が正しくありません")
                branch = get(db, "branches", value)
                if branch["status"] != "ACTIVE":
                    invalid("有効（ACTIVE）な店舗のみ指定できます")
                delta[key] = value
            elif key == "payee_party_id":
                delta[key] = value  # pair-validated above (DESTINATION only)
            elif key == "payee_destination_id":
                if not _is_int(value):
                    invalid("変更先の送金先バージョンを指定してください")
                destination = get(db, "remittance_destinations", value)
                if destination["status"] != "ACTIVE":
                    invalid("確定済み（ACTIVE）の送金先バージョンのみ指定できます")
                if effective_date is not None \
                        and destination["effective_from"] > effective_date:
                    invalid("送金先バージョンは変更の効力発生日時点で有効でなければなりません"
                            f"（送金先の効力発生日 {destination['effective_from']} > 変更効力発生日 {effective_date}）")
                if kind == "management" and "payee_party_id" not in changes:
                    # M-03-R1-R1-R1-R1: the payee the destination must
                    # belong to is the one in effect on the amendment's
                    # effective_date -- the resolved BASE SNAPSHOT --
                    # never the current contract mirror `row`, whose
                    # payee may still be the pre-change one while a
                    # future confirmed version already moved it.
                    _base_payee = (base_snapshot.get("payee_party_id")
                                   if base_snapshot is not None
                                   else row["payee_party_id"])
                    if destination["payee_party_id"] != _base_payee:
                        invalid("送金先は契約の送金先関係者のものを指定してください")
                delta[key] = value
            elif key in ("start_date", "scheduled_end_date", "end_date"):
                # TERM dates may not be nulled: a contract period must
                # always have a concrete start (and the merged snapshot
                # check below enforces start < end).
                if value is None:
                    invalid("期間の日付を空にすることはできません")
                delta[key] = _check_date(value, key).isoformat()
            elif key == "deposit_custodian":
                if not _in_set(value, DEPOSIT_CUSTODIAN_VALUES):
                    invalid("deposit_custodian は COMPANY / OWNER / OTHER のいずれかです")
                delta[key] = value
            elif key == "proration_rule":
                if not _in_set(value, PRORATION_RULE_VALUES):
                    invalid("proration_rule の値が正しくありません")
                delta[key] = value
            elif key == "contact_note":
                delta[key] = _check_str(value, key, 200)
            elif key == "unit_ids":
                if not (isinstance(value, list) and value
                        and all(_is_int(v) for v in value)):
                    invalid("unit_ids が正しくありません")
                for unit_id in value:
                    get(db, "units", unit_id)
                delta[key] = list(value)
            else:
                invalid(f"変更できない項目です（{key}）")
        return delta

    def validate_terms_snapshot(kind, snapshot):
        """Business validation of a COMPLETE merged terms snapshot
        (M-03-R1): runs on the after-snapshot at registration and on the
        synthesized snapshot at confirmation, so a delta that is legal
        field-by-field cannot compose an illegal contract state."""
        def snap_date(key):
            value = snapshot.get(key)
            if value is None:
                return None
            try:
                return date.fromisoformat(str(value))
            except ValueError:
                invalid(f"条項スナップショットの {key} が日付ではありません")
        if kind == "management":
            for key in ("settlement_cutoff_day", "remittance_day"):
                if key in snapshot and snapshot[key] is not None:
                    _check_day(snapshot[key], key)
            if snapshot.get("deposit_custodian") is not None and \
                    not _in_set(snapshot["deposit_custodian"],
                                DEPOSIT_CUSTODIAN_VALUES):
                invalid("deposit_custodian の値が正しくありません")
            start, end = snap_date("start_date"), snap_date("end_date")
            if start is not None and end is not None and not start < end:
                invalid("契約期間の開始日は終了日より前でなければなりません")
        else:
            for key in ("rent_amount", "common_fee_amount", "deposit_amount",
                        "key_money_amount"):
                if key in snapshot and snapshot[key] is not None:
                    _check_money(snapshot[key], key)
            if snapshot.get("payment_due_day") is not None:
                _check_day(snapshot["payment_due_day"], "payment_due_day")
            if snapshot.get("proration_rule") is not None and \
                    not _in_set(snapshot["proration_rule"],
                                PRORATION_RULE_VALUES):
                invalid("proration_rule の値が正しくありません")
            start, end = snap_date("start_date"), snap_date("scheduled_end_date")
            if start is not None and end is not None and not start < end:
                invalid("賃貸期間の開始日は終了予定日より前でなければなりません")

    def resolve_terms_version(db, version_table, contract_id, on_date):
        """The one effective-version resolution (spec 3.2 / M-01-R1): the
        non-SUPERSEDED version whose [effective_from, effective_to) window
        contains the date. Used for mirrors and the as-of read endpoint,
        so a version takes effect on its date without any confirm-time
        action."""
        return db.execute(
            f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                AND version_status<>'SUPERSEDED' AND effective_from<=?
                AND (effective_to IS NULL OR effective_to>?)
                ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
            (TENANT_ID, contract_id, on_date, on_date)).fetchone()

    def amendment_status_gate(db, kind, row, change_type, effective_date):
        # M-01/M-04-R1: the effective date must lie inside the legal terms
        # period -- an insertion before the initial version (or past the
        # end of an ACTIVE contract) is not a legal ordinary change. The
        # period opens at the earliest existing terms version (the terms
        # chain is the legal record; a contract's administrative start
        # date can postdate its first terms version).
        period_start = row["start_date"]
        if period_start and effective_date < period_start:
            invalid("効力発生日が契約期間の開始前です（初期バージョンより前への変更はできません）")
        period_end = (row["end_date"] if kind == "management"
                      else row["scheduled_end_date"])
        if period_end and effective_date > period_end and not (
                row["status"] == "ENDED" and change_type == "OTHER"
                and effective_date >= period_end):
            invalid("効力発生日が契約期間の終了後です")
        status = row["status"]
        if kind == "management":
            if status == "ACTIVE":
                return
            if (status == "ENDED" and change_type == "OTHER"
                    and row["end_date"] and effective_date >= row["end_date"]):
                return
            invalid("有効（ACTIVE）な契約にのみ変更を登録できます")
        else:
            if status in ("SIGNED", "OCCUPIED"):
                return
            if (status == "ENDED" and change_type == "OTHER"
                    and row["scheduled_end_date"]
                    and effective_date >= row["scheduled_end_date"]):
                return
            invalid("署名済みの賃貸借にのみ変更を登録できます")

    def finalized_month_gate(db, kind, contract_id, effective_date):
        if kind != "management":
            return
        n = db.execute(
            """SELECT COUNT(*) AS n FROM owner_settlements WHERE tenant_id=?
               AND management_contract_id=? AND status='FINALIZED'
               AND settlement_month=?""",
            (TENANT_ID, contract_id, effective_date.replace(day=1)),
        ).fetchone()["n"]
        if n:
            invalid("効力発生日が確定済み（FINALIZED）精算月に含まれます。"
                    "翌月以降の効力発生とするか、期間の受控再開を行ってください")

    def create_amendment(kind, row_id, payload, actor):
        table = "management_contracts" if kind == "management" else "leases"
        amendment_table = ("management_contract_amendments" if kind == "management"
                           else "lease_amendments")
        values = body_of(payload, ("change_type", "changes", "reason", "effective_date"),
                         required=("change_type", "changes", "reason", "effective_date"))

        def operation(db):
            row = get(db, table, row_id, lock=True)
            _check_str(values["reason"], "reason", 2000)
            effective_date = _check_date(values["effective_date"], "effective_date")
            amendment_status_gate(db, kind, row, values["change_type"], effective_date)
            if month_closed(db, effective_date):
                invalid("締め済み月の効力発生日は指定できません")
            finalized_month_gate(db, kind, row["id"], effective_date)
            # M-03-R1-R1-R1-R1: resolve the effective baseline FIRST
            # (the terms version in effect on the amendment's
            # effective_date), then validate the state-dependent fields
            # against THAT baseline snapshot -- not the contract mirror.
            version_table = ("contract_terms_versions" if kind == "management"
                             else "lease_terms_versions")
            baseline = resolve_terms_version(db, version_table, row["id"],
                                             effective_date)
            snapshot = (_load_json(baseline["terms_snapshot"])
                        if baseline is not None
                        else snapshot_of(db, kind, row))
            delta = validate_change_fields(
                db, kind, row, values["change_type"], values["changes"],
                effective_date=effective_date, base_snapshot=snapshot)
            after = dict(snapshot) | delta
            validate_terms_snapshot(kind, after)
            seq = db.execute(
                f"""SELECT COALESCE(MAX(amendment_seq),0) AS s FROM {amendment_table}
                    WHERE tenant_id=? AND contract_id=?""",
                (TENANT_ID, row_id),
            ).fetchone()["s"]
            before_subset = {k: snapshot.get(k) for k in delta}
            after_subset = {k: after.get(k) for k in delta}
            amendment_id = insert(db, actor, amendment_table, dict(
                contract_id=row_id, amendment_seq=int(seq) + 1,
                change_type=values["change_type"],
                before_snapshot=json.dumps(before_subset, ensure_ascii=False),
                after_snapshot=json.dumps(after_subset, ensure_ascii=False),
                reason=values["reason"], effective_date=effective_date,
                approval_status="PENDING",
            ))
            audit(db, actor.user_id, f"g102.{amendment_table}.create",
                  amendment_table, amendment_id, values["change_type"])
            return get(db, amendment_table, amendment_id)

        return write(operation)

    def _load_json(value):
        return json.loads(value) if isinstance(value, (str, bytes)) else value

    def confirm_amendment(kind, amendment_id, actor):
        table = "management_contracts" if kind == "management" else "leases"
        amendment_table = ("management_contract_amendments" if kind == "management"
                           else "lease_amendments")
        version_table = ("contract_terms_versions" if kind == "management"
                         else "lease_terms_versions")

        def operation(db):
            # Lock order: contract row first (shared with activation, share
            # replacement and settlement paths), then the amendment rows.
            probe = db.execute(
                f"SELECT contract_id FROM {amendment_table} WHERE tenant_id=? AND id=?",
                (TENANT_ID, amendment_id)).fetchone()
            if probe is None:
                raise HTTPException(404, "指定されたデータが見つかりません")
            row = get(db, table, probe["contract_id"], lock=True)
            amendment = get(db, amendment_table, amendment_id, lock=True)
            if amendment["approval_status"] != "PENDING":
                conflict("承認待ちの変更のみ確定できます")
            if amendment["created_by"] == actor.user_id:
                invalid("作成者と同じユーザーは確定できません")
            effective_date = amendment["effective_date"]
            # M-04: every time-sensitive qualification is re-checked at
            # confirmation, inside the lock.
            amendment_status_gate(db, kind, row, amendment["change_type"], effective_date)
            if month_closed(db, effective_date):
                invalid("効力発生月が締め済みのため確定できません")
            finalized_month_gate(db, kind, row["id"], effective_date)
            siblings = db.execute(
                f"""SELECT * FROM {amendment_table} WHERE tenant_id=? AND contract_id=?
                    AND effective_date=? AND approval_status='PENDING'
                    ORDER BY amendment_seq FOR UPDATE""",
                (TENANT_ID, row["id"], effective_date),
            ).fetchall()
            versions = db.execute(
                f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                    AND version_status<>'SUPERSEDED' ORDER BY effective_from, terms_version""",
                (TENANT_ID, row["id"]),
            ).fetchall()
            if not versions:
                rental.g102_ensure_terms_v1(db, kind, row, actor_id=actor.user_id)
                versions = db.execute(
                    f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                        AND version_status<>'SUPERSEDED' ORDER BY effective_from, terms_version""",
                    (TENANT_ID, row["id"]),
                ).fetchall()
            if not versions:
                invalid("条項バージョンが存在しないため確定できません")
            same_day = next((v for v in versions
                             if v["effective_from"] == effective_date), None)
            # M-01-R1: no silent fallback to the first version -- an
            # insertion dated before every existing version has no legal
            # base and is rejected.
            base = same_day or next(
                (v for v in reversed(versions) if v["effective_from"] < effective_date),
                None)
            if base is None:
                invalid("効力発生日以前に有効な条項バージョンが存在しないため確定できません")
            base_snapshot = _load_json(base["terms_snapshot"])
            # R3-01: pending same-day amendments are synthesized into ONE
            # confirmation and ONE new terms version. M-02/M-04-R1: EVERY
            # sibling is re-qualified on its own -- its own maker/checker
            # separation, its own status gate, its own baseline. A single
            # unqualified sibling blocks the whole synthesis; nothing is
            # partially confirmed.
            combined = {}
            for sibling in siblings:
                if sibling["created_by"] == actor.user_id:
                    invalid("同日の変更に作成者本人のものが含まれています"
                            "（作成者≠確定者は変更ごとに必要です）")
                amendment_status_gate(db, kind, row, sibling["change_type"],
                                      effective_date)
                if month_closed(db, effective_date):
                    invalid("効力発生月が締め済みのため確定できません")
                finalized_month_gate(db, kind, row["id"], effective_date)
                before = _load_json(sibling["before_snapshot"])
                after = _load_json(sibling["after_snapshot"])
                delta = {k: v for k, v in after.items() if before.get(k) != v}
                delta = validate_change_fields(
                    db, kind, row, sibling["change_type"], delta,
                    effective_date=effective_date, base_snapshot=base_snapshot)
                for key, value in delta.items():
                    # Per-sibling baseline (M-02-R1): the field must not
                    # have moved away from THIS sibling's registered
                    # `before` value in the effective base, unless the
                    # base already holds the target value. When a version
                    # already exists AT the effective date this batch is a
                    # same-day replacement (R3-01) and supersedes it, so
                    # the stale-base check does not apply.
                    if (same_day is None
                            and base_snapshot.get(key) != before.get(key)
                            and base_snapshot.get(key) != value):
                        conflict(f"項目 {key} は他の確定済み変更と競合しています。再登録してください")
                    if key in combined and combined[key] != value:
                        conflict(f"同日の変更が競合しています（{key}）。内容を整理してから確定してください")
                    combined[key] = value
            merged = dict(base_snapshot) | combined
            validate_terms_snapshot(kind, merged)
            if same_day is not None:
                effective_to = same_day["effective_to"]
                supersedes_id = same_day["id"]
            else:
                later = [v["effective_from"] for v in versions
                         if v["effective_from"] > effective_date]
                effective_to = min(later) if later else None
                supersedes_id = base["id"]
            max_version = db.execute(
                f"""SELECT COALESCE(MAX(terms_version),0) AS v FROM {version_table}
                    WHERE tenant_id=? AND contract_id=?""",
                (TENANT_ID, row["id"])).fetchone()["v"]
            new_version_number = int(max_version) + 1
            new_version_id = insert(db, actor, version_table, dict(
                contract_id=row["id"], terms_version=new_version_number,
                terms_snapshot=json.dumps(merged, ensure_ascii=False),
                effective_from=effective_date, effective_to=effective_to,
                source_amendment_id=amendment_id,
                supersedes_version_id=supersedes_id, source="AMENDMENT",
            ))
            if same_day is not None:
                update(db, actor, version_table, same_day,
                       {"version_status": "SUPERSEDED"})
            elif base["effective_from"] < effective_date:
                update(db, actor, version_table, base,
                       {"effective_to": effective_date})
            for sibling in siblings:
                update(db, actor, amendment_table, sibling,
                       {"approval_status": "CONFIRMED", "confirmed_by": actor.user_id})
            # Mirror = the version effective TODAY only (spec 3.2: mirrors
            # never point at a not-yet-effective version).
            today = date.today()
            chain = resolve_terms_version(db, version_table, row["id"], today)
            if chain is not None:
                current_snapshot = _load_json(chain["terms_snapshot"])
                mirror = {"terms_version": chain["terms_version"]}
                keys = (("fee_plan_id", "fee_plan_version", "fee_plan_snapshot",
                         "charge_rule_snapshot", "settlement_cutoff_day",
                         "remittance_day", "deposit_custodian", "branch_id")
                        if kind == "management" else
                        ("rent_amount", "common_fee_amount", "deposit_amount",
                         "key_money_amount", "payment_due_day", "proration_rule"))
                for key in keys:
                    if key in current_snapshot:
                        value = current_snapshot[key]
                        mirror[key] = (json.dumps(value, ensure_ascii=False)
                                       if key.endswith("_snapshot")
                                       and not isinstance(value, str) else value)
                fresh = get(db, table, row["id"])
                update(db, actor, table, fresh, mirror)
            audit(db, actor.user_id, f"g102.{amendment_table}.confirm",
                  amendment_table, amendment_id,
                  f"terms V{new_version_number} (version row {new_version_id}, "
                  f"synthesized {len(siblings)} amendment(s))")
            return get(db, amendment_table, amendment_id)

        return write(operation)

    @router.post("/management-contracts/{row_id}/amendments", status_code=201)
    def create_contract_amendment(row_id: int, payload: dict, actor=Depends(manager)):
        return create_amendment("management", row_id, payload, actor)

    @router.post("/management-contract-amendments/{amendment_id}/confirm")
    def confirm_contract_amendment(amendment_id: int, payload: dict,
                                   actor=Depends(manager)):
        return confirm_amendment("management", amendment_id, actor)

    @router.post("/leases/{row_id}/amendments", status_code=201)
    def create_lease_amendment(row_id: int, payload: dict, actor=Depends(manager)):
        return create_amendment("lease", row_id, payload, actor)

    @router.post("/lease-amendments/{amendment_id}/confirm")
    def confirm_lease_amendment(amendment_id: int, payload: dict,
                                actor=Depends(manager)):
        return confirm_amendment("lease", amendment_id, actor)

    @router.get("/management-contracts/{row_id}/amendments",
                dependencies=[Depends(admin_read)])
    def list_contract_amendments(row_id: int):
        with connect() as db:
            get(db, "management_contracts", row_id)
            return db.execute(
                """SELECT * FROM management_contract_amendments WHERE tenant_id=?
                   AND contract_id=? ORDER BY amendment_seq""",
                (TENANT_ID, row_id)).fetchall()

    @router.get("/leases/{row_id}/amendments", dependencies=[Depends(admin_read)])
    def list_lease_amendments(row_id: int):
        with connect() as db:
            get(db, "leases", row_id)
            return db.execute(
                """SELECT * FROM lease_amendments WHERE tenant_id=?
                   AND contract_id=? ORDER BY amendment_seq""",
                (TENANT_ID, row_id)).fetchall()

    @router.get("/management-contracts/{row_id}/terms-versions/effective",
                dependencies=[Depends(admin_read)])
    def contract_terms_effective(row_id: int, on: str = Query(...)):
        on_date = _check_date(on, "date")
        with connect() as db:
            get(db, "management_contracts", row_id)
            row = resolve_terms_version(
                db, "contract_terms_versions", row_id, on_date)
            if row is None:
                invalid("指定日に有効な条項バージョンがありません")
            return row

    @router.get("/leases/{row_id}/terms-versions/effective",
                dependencies=[Depends(admin_read)])
    def lease_terms_effective(row_id: int, on: str = Query(...)):
        on_date = _check_date(on, "date")
        with connect() as db:
            get(db, "leases", row_id)
            row = resolve_terms_version(
                db, "lease_terms_versions", row_id, on_date)
            if row is None:
                invalid("指定日に有効な条項バージョンがありません")
            return row

    @router.get("/management-contracts/{row_id}/terms-versions",
                dependencies=[Depends(admin_read)])
    def contract_terms_versions(row_id: int):
        with connect() as db:
            get(db, "management_contracts", row_id)
            return db.execute(
                """SELECT * FROM contract_terms_versions WHERE tenant_id=?
                   AND contract_id=? ORDER BY terms_version""",
                (TENANT_ID, row_id),
            ).fetchall()

    @router.get("/leases/{row_id}/terms-versions",
                dependencies=[Depends(admin_read)])
    def lease_terms_versions(row_id: int):
        with connect() as db:
            get(db, "leases", row_id)
            return db.execute(
                """SELECT * FROM lease_terms_versions WHERE tenant_id=?
                   AND contract_id=? ORDER BY terms_version""",
                (TENANT_ID, row_id),
            ).fetchall()

    # ------------------------------------------------------------------
    # Remittance destinations (spec 9.5; M-30 single ACTIVE per payee/date)
    # ------------------------------------------------------------------
    def mask_destination(row):
        row = dict(row)
        number = row.get("bank_account_number")
        if number:
            row["bank_account_number"] = "****" + number[-3:]
        return row

    @router.get("/remittance-destinations", dependencies=[Depends(finance)])
    def list_destinations(payee_party_id: int = Query(None)):
        with connect() as db:
            if payee_party_id is not None:
                rows = db.execute(
                    """SELECT * FROM remittance_destinations WHERE tenant_id=?
                       AND payee_party_id=? ORDER BY destination_version""",
                    (TENANT_ID, payee_party_id),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM remittance_destinations WHERE tenant_id=? ORDER BY id",
                    (TENANT_ID,),
                ).fetchall()
            return [mask_destination(row) for row in rows]

    @router.post("/remittance-destinations", status_code=201)
    def create_destination(payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "payee_party_id", "bank_code", "branch_code",
            "bank_account_type", "bank_account_number", "bank_account_holder",
            "bank_name_kana", "branch_name_kana",
            "evidence_file_id", "effective_from", "external_ref",
        ), required=("payee_party_id", "bank_code", "branch_code",
                     "bank_account_type", "bank_account_number",
                     "bank_account_holder", "effective_from"))
        # FIX-K WS-5 A.1 (F-R5-06 layer 1, ruling K-9): the kana fields
        # are OPTIONAL create fields, validated with the same kana
        # convention the account-side identity-correction accepts
        # (string, at most 30 chars -- the column width). Omitting them
        # keeps the legacy behaviour (NULL). No PATCH is added:
        # destination changes remain versioned (new version + confirm).
        for _kana_field in ("bank_name_kana", "branch_name_kana"):
            _kv = values.get(_kana_field)
            if _kv is not None and not (isinstance(_kv, str)
                                        and _kv.strip()
                                        and len(_kv) <= 30):
                invalid(f"{_kana_field} must be a string of at most 30 chars")

        def operation(db):
            if not _is_int(values["payee_party_id"]):
                invalid("payee_party_id が正しくありません")
            get(db, "parties", values["payee_party_id"])
            validate_bank_fields(values, required=True)
            values["effective_from"] = _check_date(values["effective_from"], "effective_from")
            if values.get("evidence_file_id") is not None:
                get(db, "stored_files", values["evidence_file_id"])
            # Lock the payee row: version numbering and the confirm-time
            # ACTIVE selection share this lock (M-30).
            db.execute("SELECT id FROM parties WHERE tenant_id=? AND id=? FOR UPDATE",
                       (TENANT_ID, values["payee_party_id"]))
            latest = db.execute(
                """SELECT COALESCE(MAX(destination_version),0) AS v
                   FROM remittance_destinations WHERE tenant_id=? AND payee_party_id=?""",
                (TENANT_ID, values["payee_party_id"]),
            ).fetchone()["v"]
            row_id = insert(db, actor, "remittance_destinations", dict(
                values, destination_version=int(latest) + 1,
                status="PENDING_CONFIRMATION",
            ))
            audit(db, actor.user_id, "g102.destinations.create",
                  "remittance_destinations", row_id,
                  f"party {values['payee_party_id']} V{int(latest) + 1}")
            return mask_destination(get(db, "remittance_destinations", row_id))

        return write(operation)

    @router.post("/remittance-destinations/{row_id}/confirm")
    def confirm_destination(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            probe = get(db, "remittance_destinations", row_id)
            db.execute("SELECT id FROM parties WHERE tenant_id=? AND id=? FOR UPDATE",
                       (TENANT_ID, probe["payee_party_id"]))
            row = get(db, "remittance_destinations", row_id, lock=True)
            check_version(payload, row)
            if row["status"] != "PENDING_CONFIRMATION":
                conflict("確認待ちの送金先のみ確定できます")
            if row["created_by"] == actor.user_id:
                invalid("登録者と同じユーザーは確定できません")
            actives = db.execute(
                """SELECT * FROM remittance_destinations WHERE tenant_id=?
                   AND payee_party_id=? AND status='ACTIVE' AND id<>? FOR UPDATE""",
                (TENANT_ID, row["payee_party_id"], row_id),
            ).fetchall()
            # M-30-R1: destinations are date-effective versions. Confirming
            # a FUTURE version must not retire the version that is
            # effective today -- the current account stays resolvable
            # until the new version's effective_from arrives. Only an
            # already-effective confirmation supersedes its predecessors;
            # a duplicate effective date among ACTIVE versions conflicts.
            today = date.today()
            for other in actives:
                if other["effective_from"] == row["effective_from"]:
                    conflict("同じ発効日の有効な送金先が既にあります")
                if row["effective_from"] <= today and \
                        other["effective_from"] < row["effective_from"]:
                    update(db, actor, "remittance_destinations", other,
                           {"status": "RETIRED"})
            update(db, actor, "remittance_destinations", row,
                   {"status": "ACTIVE", "confirmed_by": actor.user_id})
            audit(db, actor.user_id, "g102.destinations.confirm",
                  "remittance_destinations", row_id, "ACTIVE")
            return mask_destination(get(db, "remittance_destinations", row_id))

        return write(operation)

    @router.get("/remittance-destinations/current",
                dependencies=[Depends(finance)])
    def current_destination(payee_party_id: int = Query(...),
                            on: str = Query(None)):
        on_date = _check_date(on, "date") if on else date.today()
        with connect() as db:
            row = db.execute(
                """SELECT * FROM remittance_destinations WHERE tenant_id=?
                   AND payee_party_id=? AND status IN ('ACTIVE','RETIRED')
                   AND effective_from<=?
                   ORDER BY effective_from DESC, destination_version DESC
                   LIMIT 1""",
                (TENANT_ID, payee_party_id, on_date)).fetchone()
            if row is None:
                invalid("指定日に有効な送金先がありません")
            return mask_destination(row)

    # ------------------------------------------------------------------
    # Migration batches (spec 11; M-13..M-15 evidence-bound transitions)
    # ------------------------------------------------------------------
    @router.get("/migration-batches", dependencies=[Depends(finance_read)])
    def list_batches():
        with connect() as db:
            return db.execute(
                "SELECT * FROM migration_batches WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,)).fetchall()

    @router.post("/migration-batches", status_code=201)
    def create_batch(payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "batch_code", "migration_kind", "source_description", "cutoff_date",
            "first_open_month", "control_totals",
        ), required=("batch_code", "migration_kind", "source_description",
                     "cutoff_date", "first_open_month", "control_totals"))

        def operation(db):
            if not _in_set(values["migration_kind"], MIGRATION_KINDS):
                invalid("migration_kind が正しくありません")
            _check_str(values["batch_code"], "batch_code", 60)
            cutoff = _check_date(values["cutoff_date"], "cutoff_date")
            first_open = _check_date(values["first_open_month"], "first_open_month").replace(day=1)
            if not isinstance(values["control_totals"], dict):
                invalid("control_totals はオブジェクトで指定してください")
            row_id = insert(db, actor, "migration_batches", dict(
                values, cutoff_date=cutoff, first_open_month=first_open,
                control_totals=json.dumps(values["control_totals"], ensure_ascii=False),
                status="DRAFT",
            ))
            audit(db, actor.user_id, "g102.migration.create", "migration_batches",
                  row_id, values["batch_code"])
            return get(db, "migration_batches", row_id)

        return write(operation)

    def canonical_item_hash(values):
        canonical = {key: values.get(key) for key in (
            "source_system", "source_namespace", "object_category",
            "source_record_key", "source_amount", "target_entity_type",
            "target_entity_id")}
        return hashlib.sha256(json.dumps(
            canonical, sort_keys=True, ensure_ascii=False, default=str
        ).encode()).hexdigest()

    @router.post("/migration-batches/{batch_id}/items", status_code=201)
    def add_batch_item(batch_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "source_system", "source_namespace", "source_record_key",
            "object_category", "source_amount", "target_entity_type",
            "target_entity_id", "source_payload_hash", "item_role",
            "root_item_id", "correction_seq", "follow_up_due", "follow_up_status",
        ), required=("source_system", "source_namespace", "source_record_key",
                     "object_category", "source_amount"))

        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] != "DRAFT":
                conflict("下書きのバッチにのみ明細を追加できます")
            for key, limit in (("source_system", 60), ("source_namespace", 120),
                               ("source_record_key", 160), ("object_category", 40)):
                _check_str(values[key], key, limit)
                if ":" in values[key]:
                    invalid(f"{key} に ':' は使用できません（来源識別の曖昧さを避けるため）")
            if not _is_int(values["source_amount"]):
                invalid("source_amount は整数で指定してください")
            role = values.get("item_role") or "ROOT"
            if not _in_set(role, {"ROOT", "CORRECTION"}):
                invalid("item_role が正しくありません")
            if role == "ROOT":
                if values.get("root_item_id") is not None or values.get("correction_seq") is not None:
                    invalid("ROOT 明細に更正フィールドは指定できません")
                if values["source_amount"] < 0:
                    invalid("ROOT 明細の金額は0以上です")
            else:
                if not _is_int(values.get("root_item_id")) or not _is_int(values.get("correction_seq")) \
                        or values["correction_seq"] <= 0:
                    invalid("訂正明細には root_item_id と正の correction_seq が必要です")
                root = get(db, "migration_batch_items", values["root_item_id"])
                if root["item_role"] != "ROOT":
                    invalid("訂正先は ROOT 明細でなければなりません")
                # M-15-R1: the correction must share the root's COMPLETE
                # four-segment source identity (system, namespace,
                # category AND source_record_key) -- a correction for
                # record A may never attach to record B's root just
                # because the first three segments match.
                for key in ("source_system", "source_namespace",
                            "object_category", "source_record_key"):
                    if root[key] != values[key]:
                        invalid("訂正明細の来源帰属（4節）は ROOT と完全一致しなければなりません")
                expected_identity = (
                    f"{values['source_system']}:{values['source_namespace']}:"
                    f"{values['object_category']}:{values['source_record_key']}")
                if root["source_identity_key"] != expected_identity:
                    invalid("訂正明細の来源識別キーが ROOT と一致しません")
            target_type = values.get("target_entity_type")
            target_id = values.get("target_entity_id")
            if (target_type is None) != (target_id is None):
                invalid("target_entity_type と target_entity_id は対で指定してください")
            if target_type is not None:
                if not _in_set(target_type, TARGET_TABLES):
                    invalid("target_entity_type が登録されていません")
                if not _is_int(target_id):
                    invalid("target_entity_id が正しくありません")
                get(db, TARGET_TABLES[target_type], target_id)
            if values["object_category"] == "UNRESOLVED":
                if not values.get("follow_up_due") or not values.get("follow_up_status"):
                    invalid("UNRESOLVED 明細には follow_up_due と follow_up_status が必要です")
            # Spec 11.2: the source identity key has four unambiguous
            # segments, independent of the batch.
            identity = (f"{values['source_system']}:{values['source_namespace']}:"
                        f"{values['object_category']}:{values['source_record_key']}")
            if len(identity) > 400:
                invalid("ソース識別キーが長すぎます")
            computed_hash = canonical_item_hash(values)
            supplied = values.get("source_payload_hash")
            if supplied is not None:
                if not (isinstance(supplied, str) and SHA256_RE.fullmatch(supplied)):
                    invalid("source_payload_hash は SHA-256（16進64桁）で指定してください")
                if supplied != computed_hash:
                    invalid("source_payload_hash が提交内容と一致しません")
            row_id = insert(db, actor, "migration_batch_items", dict(
                values, batch_id=batch_id, source_identity_key=identity,
                source_payload_hash=computed_hash, item_role=role, result="PENDING",
            ))
            audit(db, actor.user_id, "g102.migration.add_item",
                  "migration_batch_items", row_id, identity)
            return get(db, "migration_batch_items", row_id)

        return write(operation)

    @router.post("/migration-batches/{batch_id}/transition")
    def transition_batch(batch_id: int, payload: dict, actor=Depends(require_actor)):
        action = payload.get("action") if isinstance(payload, dict) else None
        role = role_of(actor)

        def target_exists(db, item):
            if item["target_entity_type"] is None:
                return False
            table = TARGET_TABLES.get(item["target_entity_type"])
            if table is None or not table_exists(db, table):
                return False
            return db.execute(
                f"SELECT 1 FROM {table} WHERE tenant_id=? AND id=?",
                (TENANT_ID, item["target_entity_id"])).fetchone() is not None

        def verified_posted_amount(db, batch_id, item, claimed=None,
                                   inflight_corrections=None):
            """M-13-R1: the amount a posting may claim, proven from the
            landed fact itself -- the target row must be linked to THIS
            batch (migration_batch_id) and its amount column must equal
            the item's source amount. Returns None when the landing
            cannot be proven (target type carries no amount fact, the
            linkage is missing, or the amounts disagree). CORRECTION
            items verify against their root: the root must be POSTED and
            the correction must negate (part of) it."""
            if item["item_role"] == "CORRECTION":
                root = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND id=?""",
                    (TENANT_ID, item["root_item_id"])).fetchone()
                if root is None or root["result"] != "POSTED":
                    return None
                if int(item["source_amount"]) >= 0:
                    return None
                # Cumulative cap (M-14-R1-R1): many corrections each below
                # the root amount must not sum past it.
                # Locking (current) read: under REPEATABLE READ a
                # plain aggregate could reuse a snapshot taken before
                # a competing batch committed its correction.
                other_rows = db.execute(
                    """SELECT source_amount FROM migration_batch_items
                       WHERE tenant_id=?
                         AND root_item_id=? AND item_role='CORRECTION'
                         AND result='POSTED' AND id<>? FOR UPDATE""",
                    (TENANT_ID, root["id"], item["id"])).fetchall()
                others = {"s": sum(-int(r["source_amount"])
                                   for r in other_rows)}
                # M-17 (RW-3): corrections already verified in THIS
                # posting run are not POSTED yet, but they consume the
                # same root cap -- count them too, or one batch could
                # over-correct its own root.
                inflight = 0
                if inflight_corrections:
                    inflight = int(inflight_corrections.get(
                        int(root["id"]), 0))
                if int(others["s"]) + inflight \
                        - int(item["source_amount"]) \
                        > int(root["posted_amount"] or 0):
                    return None
                # M-17 (RW-3): one real domain reversal fact may be
                # claimed by exactly ONE posted correction across all
                # batches, and by only one correction per posting run.
                if item["target_entity_id"] is not None:
                    claim = db.execute(
                        """SELECT id FROM migration_batch_items
                           WHERE tenant_id=? AND item_role='CORRECTION'
                             AND result='POSTED' AND id<>?
                             AND target_entity_type=?
                             AND target_entity_id=? FOR UPDATE""",
                        (TENANT_ID, item["id"],
                         item["target_entity_type"],
                         item["target_entity_id"])).fetchone()
                    if claim is not None:
                        return None
                    if claimed is not None:
                        key = (item["target_entity_type"],
                               item["target_entity_id"])
                        if key in claimed:
                            return None
                        claimed.add(key)
                # The correction must be backed by an ACTUAL domain
                # reversal fact (M-14-R1-R1): the item's target points at
                # the reversal fact itself, which must link back to the
                # root's landed fact with exactly this amount. Migration
                # metadata alone (a negative item amount) is NOT a
                # financial reversal.
                rt = root["target_entity_type"]
                if rt == "ACCRUAL" and item["target_entity_type"] == "ACCRUAL" \
                        and item["target_entity_id"] is not None:
                    fact = db.execute(
                        """SELECT id FROM management_fee_accruals
                           WHERE tenant_id=? AND id=? AND accrual_kind='REVERSAL'
                             AND original_accrual_id=?
                             AND accrued_amount=?""",
                        (TENANT_ID, item["target_entity_id"],
                         root["target_entity_id"],
                         int(item["source_amount"]))).fetchone()
                    return int(item["source_amount"]) if fact else None
                if rt == "FUND_ENTRY" and item["target_entity_type"] == "FUND_ENTRY" \
                        and item["target_entity_id"] is not None:
                    fact = db.execute(
                        """SELECT id FROM fund_ledger_entries
                           WHERE tenant_id=? AND id=? AND reversal_of_id=?
                             AND amount=?""",
                        (TENANT_ID, item["target_entity_id"],
                         root["target_entity_id"],
                         -int(item["source_amount"]))).fetchone()
                    return int(item["source_amount"]) if fact else None
                return None
            spec = TARGET_AMOUNT_COLUMNS.get(item["target_entity_type"] or "")
            if spec is None or item["target_entity_id"] is None:
                return None
            table, amount_column = spec
            if not table_exists(db, table):
                return None
            row = db.execute(
                f"""SELECT {amount_column} AS amount, migration_batch_id
                    FROM {table} WHERE tenant_id=? AND id=?""",
                (TENANT_ID, item["target_entity_id"])).fetchone()
            if row is None:
                return None
            if row["migration_batch_id"] != batch_id:
                return None
            if int(row["amount"]) != int(item["source_amount"]):
                return None
            # M-13-R1-R1: target-fact claim uniqueness -- another POSTED
            # ROOT item (any batch) already claiming this same landed
            # fact makes this posting a double count of one real fact.
            claim = db.execute(
                """SELECT id FROM migration_batch_items WHERE tenant_id=?
                   AND item_role='ROOT' AND result='POSTED' AND id<>?
                   AND target_entity_type=? AND target_entity_id=?""",
                (TENANT_ID, item["id"], item["target_entity_type"],
                 item["target_entity_id"])).fetchone()
            if claim is not None:
                return None
            if claimed is not None:
                # In-flight claims within THIS posting run: two ROOTs of
                # the same batch verification pass must not both claim
                # one landed fact (neither is POSTED yet at verify time).
                key = (item["target_entity_type"], item["target_entity_id"])
                if key in claimed:
                    return None
                claimed.add(key)
            return int(row["amount"])

        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            status = batch["status"]
            if action == "validate":
                if role not in ("manager", "executive"):
                    raise HTTPException(403, "検証は manager が行います")
                if status != "DRAFT":
                    conflict(f"現在の状態（{status}）では validate はできません")
                items = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=?""", (TENANT_ID, batch_id)).fetchall()
                if not items:
                    invalid("明細のないバッチは検証できません")
                bad = [item["id"] for item in items
                       if item["object_category"] != "UNRESOLVED"
                       and not target_exists(db, item)]
                if bad:
                    invalid(f"落位先が確認できない明細があります（id: {bad}）。"
                            "実在する対象を指定するか UNRESOLVED として登録してください")
                update(db, actor, "migration_batches", batch,
                       {"status": "VALIDATED", "validated_by": actor.user_id})
            elif action == "post":
                if role != "executive":
                    raise HTTPException(403, "計上は executive が行います")
                if status != "VALIDATED":
                    conflict(f"現在の状態（{status}）では post はできません")
                if batch["created_by"] == actor.user_id:
                    invalid("登録者と同じユーザーは計上できません")
                items = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=? AND result='PENDING'""",
                    (TENANT_ID, batch_id)).fetchall()
                if not items:
                    invalid("計上する明細がありません")
                # M-17 (RW-3): CORRECTION posting is implemented for
                # real (the G1-02 deferral closure is removed). Before
                # any verification, lock every referenced ROOT item in
                # ascending id order: two batches correcting the same
                # root serialise on the common root lock, so the
                # cumulative cap and the single-claim rule for the
                # domain reversal fact are evaluated atomically.
                # Batch atomicity is unchanged: any unverifiable item
                # fails the whole posting below with zero partial
                # writes (the FAILED marking path aside).
                for root_id in sorted({
                        item["root_item_id"] for item in items
                        if item["item_role"] == "CORRECTION"
                        and item["root_item_id"] is not None}):
                    db.execute(
                        """SELECT id FROM migration_batch_items
                           WHERE tenant_id=? AND id=? FOR UPDATE""",
                        (TENANT_ID, root_id)).fetchone()
                # M-13-R1: every posting is verified against the landed
                # fact. Unverifiable items are marked FAILED -- and that
                # FAILED record must survive, so the failure path commits
                # through the sentinel return instead of raising inside
                # the transaction (raising would roll the FAILED rows
                # back with everything else).
                failures = []
                verified = {}
                claimed = set()
                inflight_corrections = {}
                for item in items:
                    if item["object_category"] == "UNRESOLVED":
                        continue
                    amount = verified_posted_amount(
                        db, batch_id, item, claimed, inflight_corrections)
                    if amount is None:
                        failures.append(item)
                    else:
                        verified[item["id"]] = amount
                        if item["item_role"] == "CORRECTION":
                            rid = int(item["root_item_id"])
                            inflight_corrections[rid] = \
                                inflight_corrections.get(rid, 0) \
                                - int(amount)
                if failures:
                    for item in failures:
                        update(db, actor, "migration_batch_items", item,
                               {"result": "FAILED",
                                "failure_reason": "落位事実（対象行の金額・バッチ帰属）を検証できません"})
                    audit(db, actor.user_id, "g102.migration.post_failed",
                          "migration_batches", batch_id,
                          f"FAILED items: {[i['id'] for i in failures]}")
                    return {"__post_failed__": [i["id"] for i in failures]}
                if not verified:
                    invalid("計上する明細がありません（全て UNRESOLVED です）")
                for item in items:
                    if item["id"] in verified:
                        update(db, actor, "migration_batch_items", item,
                               {"result": "POSTED",
                                "posted_amount": verified[item["id"]]})
                update(db, actor, "migration_batches", batch,
                       {"status": "POSTED", "posted_by": actor.user_id})
                # M-16: landed migration facts can change disposition
                # evidence -- stale SKIPPED dispositions auto-invalidate
                # inside this same transaction.
                # M-16-R1-R1-R1-R1-R1: the PRIMARY trigger is fact-side:
                # the contracts of the facts this posting just landed.
                # M-16-R1-R1-R1-R1-R1-R1 (GPT round 7): resolution is by
                # the item's ACTUAL target type, not ACCRUAL only --
                # every postable target type whose table
                # disposition_evidence() reads (payments, rent_charges,
                # owner_settlements, management_fee_accruals,
                # expense_items, fund_ledger_entries via its contract
                # attribution, deposits, remittance_obligations via
                # their settlement) names its contract the same way.
                # CONTRACT names itself; LEASE resolves through the
                # contract-unit assignments of its unit. Types with no
                # amount column (CONTRACT / LEASE) can never be in
                # `verified`, so those branches are defensive only.
                _fact_contracts = set()
                for _item in items:
                    if _item["id"] not in verified:
                        continue
                    _ttype = _item["target_entity_type"]
                    _tid = _item["target_entity_id"]
                    if _ttype is None or _tid is None:
                        continue
                    _crow = None
                    if _ttype == "CONTRACT":
                        _crow = {"cid": _tid}
                    elif _ttype == "OBLIGATION":
                        _crow = db.execute(
                            """SELECT s.management_contract_id AS cid
                               FROM remittance_obligations o
                               JOIN owner_settlements s
                                 ON s.tenant_id=o.tenant_id
                                AND s.id=o.settlement_id
                               WHERE o.tenant_id=? AND o.id=?""",
                            (TENANT_ID, _tid)).fetchone()
                    elif _ttype == "LEASE":
                        _lease = db.execute(
                            """SELECT unit_id FROM leases
                               WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, _tid)).fetchone()
                        if _lease is not None:
                            for _cu in db.execute(
                                    """SELECT DISTINCT management_contract_id
                                         AS cid FROM management_contract_units
                                       WHERE tenant_id=? AND unit_id=?""",
                                    (TENANT_ID, _lease["unit_id"])).fetchall():
                                _fact_contracts.add(_cu["cid"])
                        continue
                    elif _ttype in TARGET_TABLES:
                        _crow = db.execute(
                            f"""SELECT management_contract_id AS cid
                                FROM {TARGET_TABLES[_ttype]}
                                WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, _tid)).fetchone()
                    if _crow is not None and _crow["cid"] is not None:
                        _fact_contracts.add(_crow["cid"])
                revalidate_skipped_for_fact_contracts(
                    db, actor, sorted(_fact_contracts))
                revalidate_all_confirmed_skipped(db, actor)
            elif action == "reconcile":
                if role != "executive":
                    raise HTTPException(403, "照合は executive が行います")
                if status != "POSTED":
                    conflict(f"現在の状態（{status}）では reconcile はできません")
                if batch["posted_by"] == actor.user_id or batch["created_by"] == actor.user_id:
                    invalid("計上者・登録者と同じユーザーは照合できません")
                items = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=? AND result='POSTED'""",
                    (TENANT_ID, batch_id)).fetchall()
                totals = _load_json(batch["control_totals"])
                source_sum = sum(int(i["source_amount"]) for i in items)
                posted_sum = sum(int(i["posted_amount"] or 0) for i in items)
                if source_sum != posted_sum:
                    invalid("来源合計と計上合計が一致しません")
                if isinstance(totals, dict) and "amount" in totals:
                    if not _is_int(totals["amount"]):
                        invalid("control_totals.amount は整数で指定してください")
                    if int(totals["amount"]) != source_sum:
                        invalid("control_totals.amount と明細合計が一致しません")
                # M-13-R1: reconciliation re-verifies the landed facts
                # themselves (batch linkage + amount), not merely that a
                # target row still exists.
                unverified = [i["id"] for i in items
                              if verified_posted_amount(db, batch_id, i)
                              != int(i["posted_amount"] or 0)]
                if unverified:
                    invalid(f"照合時点で落位事実を再検証できない明細があります（id: {unverified}）")
                update(db, actor, "migration_batches", batch,
                       {"status": "RECONCILED", "reconciled_by": actor.user_id})
            elif action == "reverse":
                if role != "executive":
                    raise HTTPException(403, "取消は executive の承認が必要です")
                if status != "POSTED":
                    conflict(f"現在の状態（{status}）では reverse はできません")
                if batch["posted_by"] == actor.user_id:
                    invalid("計上者と同じユーザーは取消承認できません")
                approval_ref = payload.get("reversal_approval_ref")
                if not (isinstance(approval_ref, str) and approval_ref.strip()):
                    invalid("取消には承認参照（reversal_approval_ref）が必要です")
                items = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=? AND result='POSTED'""",
                    (TENANT_ID, batch_id)).fetchall()
                # M-14-R1: a formal batch reversal must bind REAL
                # correction facts -- one already-POSTED CORRECTION item
                # per posted item, pointing at the item as its root, with
                # the complete four-segment source identity and the exact
                # negated amount. An attachment file is not a financial
                # fact and can never substitute for the correction.
                facts = payload.get("correction_facts")
                if not isinstance(facts, dict):
                    invalid("正式な整批取消には明細ごとの更正事実（correction_facts）が必要です")
                corrections = {}
                for item in items:
                    correction_id = facts.get(str(item["id"])) or facts.get(item["id"])
                    if not _is_int(correction_id):
                        invalid(f"明細 {item['id']} の更正事実が不足しています")
                    correction = get(db, "migration_batch_items", correction_id)
                    correction_batch = get(db, "migration_batches",
                                           correction["batch_id"])
                    if (correction["item_role"] != "CORRECTION"
                            or correction["root_item_id"] != item["id"]
                            or correction["result"] != "POSTED"
                            or correction_batch["status"] not in ("POSTED", "RECONCILED")
                            or int(correction["source_amount"])
                            != -int(item["source_amount"])
                            or any(correction[key] != item[key] for key in
                                   ("source_system", "source_namespace",
                                    "object_category", "source_record_key"))):
                        invalid(f"明細 {item['id']} の更正事実が原事実と対応しません")
                    corrections[item["id"]] = correction_id
                for item in items:
                    update(db, actor, "migration_batch_items", item,
                           {"result": "REVERSED",
                            "correction_item_id": corrections[item["id"]]})
                update(db, actor, "migration_batches", batch,
                       {"status": "REVERSED", "reversed_by": actor.user_id,
                        "reversal_approval_ref": approval_ref})
            else:
                conflict(f"現在の状態（{status}）では {action} はできません")
            audit(db, actor.user_id, "g102.migration.transition",
                  "migration_batches", batch_id, f"{status} -> {action}")
            return get(db, "migration_batches", batch_id)

        result = write(operation)
        if isinstance(result, dict) and result.get("__post_failed__"):
            invalid("落位を検証できない明細があるため計上を中止しました"
                    f"（FAILED 明細: {result['__post_failed__']}）")
        return result

    @router.get("/migration-batches/{batch_id}", dependencies=[Depends(finance_read)])
    def read_batch(batch_id: int):
        with connect() as db:
            batch = get(db, "migration_batches", batch_id)
            items = db.execute(
                """SELECT * FROM migration_batch_items WHERE tenant_id=?
                   AND batch_id=? ORDER BY id""",
                (TENANT_ID, batch_id),
            ).fetchall()
            return {"batch": batch, "items": items}

    # ------------------------------------------------------------------
    # Stored files + links (spec 12; M-31 verified registration, M-32
    # fact-based link protection)
    # ------------------------------------------------------------------
    def resolve_stored_file(storage_key):
        if not isinstance(storage_key, str) or not storage_key or len(storage_key) > 200:
            invalid("storage_key が正しくありません")
        if storage_key.startswith("/") or ".." in Path(storage_key).parts:
            invalid("storage_key が正しくありません")
        roots = [os.environ.get("ATTACHMENT_STORAGE_DIR") or "/app/attachments",
                 os.environ.get("REFERRAL_STORAGE_DIR") or "/app/private_storage/referral-documents"]
        for root in roots:
            # M-31-R1: containment is judged on the RESOLVED real path --
            # a symlink inside the root that points outside it (or a
            # symlinked root component) must not register foreign files.
            root_real = Path(root).resolve()
            candidate = (root_real / storage_key).resolve()
            try:
                candidate.relative_to(root_real)
            except ValueError:
                continue
            if candidate.is_file():
                return candidate
        return None

    @router.post("/files", status_code=201)
    def register_file(payload: dict, actor=Depends(finance_read)):
        values = body_of(payload, (
            "storage_key", "original_name", "mime_type", "size_bytes", "sha256",
        ), required=("storage_key", "original_name", "mime_type", "size_bytes",
                     "sha256"))

        def operation(db):
            _check_str(values["original_name"], "original_name", 255)
            _check_str(values["mime_type"], "mime_type", 120)
            path = resolve_stored_file(values["storage_key"])
            if path is None:
                invalid("実物ファイルが確認できないため登録できません")
            data_hash = hashlib.sha256()
            size = 0
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    data_hash.update(chunk)
                    size += len(chunk)
            if values["sha256"] != data_hash.hexdigest():
                invalid("sha256 が実物ファイルと一致しません")
            if values["size_bytes"] != size:
                invalid("size_bytes が実物ファイルと一致しません")
            row_id = insert(db, actor, "stored_files", dict(
                values, uploaded_by=actor.user_id, status="ACTIVE",
            ))
            audit(db, actor.user_id, "g102.files.register", "stored_files",
                  row_id, values["storage_key"])
            return get(db, "stored_files", row_id)

        return write(operation)

    def link_target_is_confirmed(db, entity_type, entity_id, *, lock=False):
        """A link is locked when its target is a confirmed business fact,
        judged from the fact itself, never from a client label (M-32).
        All ten registered entity types have a judgement; DOCUMENT_INSTANCE
        has no table in this batch (G1-04) and link creation already
        rejects it as unimplemented, so it can never hold a link.
        With lock=True the target row is read FOR UPDATE first, so the
        judgement cannot race a concurrent confirmation (M-32-R1)."""
        table = FILE_ENTITY_TABLES.get(entity_type)
        if table is None or not table_exists(db, table):
            return False
        row = get(db, table, entity_id, lock=lock)
        locked_settlements = None
        locked_dispositions = None
        if lock and entity_type in ("MANAGEMENT_CONTRACT", "UNIT", "BUILDING"):
            # M-32-R1-R1-R1: the judgement is computed FROM the locked
            # rows themselves (statuses read under FOR UPDATE), never
            # from a later ordinary COUNT that could see a stale
            # snapshot in REPEATABLE READ.
            if entity_type == "MANAGEMENT_CONTRACT":
                locked_settlements = db.execute(
                    """SELECT id, status FROM owner_settlements WHERE tenant_id=?
                       AND management_contract_id=? ORDER BY id FOR UPDATE""",
                    (TENANT_ID, entity_id)).fetchall()
                locked_dispositions = db.execute(
                    """SELECT id, status FROM contract_month_dispositions
                       WHERE tenant_id=? AND management_contract_id=?
                       ORDER BY id FOR UPDATE""",
                    (TENANT_ID, entity_id)).fetchall()
            elif entity_type == "UNIT":
                locked_settlements = db.execute(
                    """SELECT s.id, s.status FROM owner_settlements s
                       JOIN management_contract_units cu
                         ON cu.tenant_id=s.tenant_id
                        AND cu.management_contract_id=s.management_contract_id
                       WHERE s.tenant_id=? AND cu.unit_id=?
                       ORDER BY s.id FOR UPDATE""",
                    (TENANT_ID, entity_id)).fetchall()
            else:
                locked_settlements = db.execute(
                    """SELECT s.id, s.status FROM owner_settlements s
                       JOIN management_contract_units cu
                         ON cu.tenant_id=s.tenant_id
                        AND cu.management_contract_id=s.management_contract_id
                       JOIN units u ON u.tenant_id=cu.tenant_id AND u.id=cu.unit_id
                       WHERE s.tenant_id=? AND u.building_id=?
                       ORDER BY s.id FOR UPDATE""",
                    (TENANT_ID, entity_id)).fetchall()
        if entity_type == "MIGRATION_BATCH":
            # M-32-R1-R1-R1 (round 5): VALIDATED seals the batch -- the
            # validation was performed against the evidence set linked at
            # that moment, so its file links are frozen from VALIDATED
            # onward, not only once POSTED makes it a confirmed fact.
            # Without the seal, a post/unlink race had TWO valid serial
            # outcomes and an unlink could detach the very evidence a
            # concurrent posting was being validated on; with the seal
            # the race outcome is unique: posting wins, unlink is 422.
            # The row above is read FOR UPDATE when lock=True, and the
            # posting path locks this same batch row first, so the two
            # operations serialize on it (compatible lock order).
            return row["status"] in ("VALIDATED", "POSTED",
                                     "RECONCILED", "REVERSED")
        if entity_type == "MANAGEMENT_CONTRACT":
            if locked_settlements is not None:
                settled = any(r["status"] == "FINALIZED"
                              for r in locked_settlements)
                confirmed_disp = any(r["status"] == "CONFIRMED"
                                     for r in locked_dispositions)
                return bool(settled or confirmed_disp)
            settled = db.execute(
                """SELECT COUNT(*) AS n FROM owner_settlements WHERE tenant_id=?
                   AND management_contract_id=? AND status='FINALIZED'""",
                (TENANT_ID, entity_id)).fetchone()["n"]
            confirmed_disp = db.execute(
                """SELECT COUNT(*) AS n FROM contract_month_dispositions
                   WHERE tenant_id=? AND management_contract_id=? AND status='CONFIRMED'""",
                (TENANT_ID, entity_id)).fetchone()["n"]
            return bool(settled or confirmed_disp)
        if entity_type == "BANK_EVIDENCE":
            # A registered bank evidence row IS a confirmed external fact.
            return True
        if entity_type == "WORK_ORDER":
            return row.get("cost_confirmed_at") is not None
        if entity_type == "LEASE":
            # A signed lease is a confirmed contract fact.
            return row["status"] in ("SIGNED", "OCCUPIED",
                                     "TERMINATION_PENDING", "ENDED")
        if entity_type == "UNIT":
            if locked_settlements is not None:
                return any(r["status"] == "FINALIZED"
                           for r in locked_settlements)
            settled = db.execute(
                """SELECT COUNT(*) AS n FROM owner_settlements s
                   JOIN management_contract_units cu
                     ON cu.tenant_id=s.tenant_id
                    AND cu.management_contract_id=s.management_contract_id
                   WHERE s.tenant_id=? AND cu.unit_id=? AND s.status='FINALIZED'""",
                (TENANT_ID, entity_id)).fetchone()["n"]
            return bool(settled)
        if entity_type == "BUILDING":
            if locked_settlements is not None:
                return any(r["status"] == "FINALIZED"
                           for r in locked_settlements)
            settled = db.execute(
                """SELECT COUNT(*) AS n FROM owner_settlements s
                   JOIN management_contract_units cu
                     ON cu.tenant_id=s.tenant_id
                    AND cu.management_contract_id=s.management_contract_id
                   JOIN units u ON u.tenant_id=cu.tenant_id AND u.id=cu.unit_id
                   WHERE s.tenant_id=? AND u.building_id=? AND s.status='FINALIZED'""",
                (TENANT_ID, entity_id)).fetchone()["n"]
            return bool(settled)
        if entity_type == "INSPECTION":
            # A completed inspection with a recorded result is a fact.
            return row.get("result") is not None and row["result"] != ""
        if entity_type == "COMPLAINT":
            return row.get("resolved_at") is not None
        return False

    LINK_EDIT_ROLES = {
        # object-editable roles per spec 14 (registration side)
        "BUILDING": ("manager", "executive"),
        "UNIT": ("manager", "executive"),
        "MANAGEMENT_CONTRACT": ("manager", "executive"),
        "LEASE": ("manager", "executive"),
        "WORK_ORDER": ("manager", "executive"),
        "INSPECTION": ("manager", "executive"),
        "COMPLAINT": ("manager", "executive"),
        "BANK_EVIDENCE": ("hq_finance", "executive"),
        "MIGRATION_BATCH": ("hq_finance", "executive"),
        "DOCUMENT_INSTANCE": ("manager", "executive"),
    }

    def require_link_edit_role(actor, entity_type):
        allowed = LINK_EDIT_ROLES.get(entity_type, ())
        if role_of(actor) not in allowed:
            raise HTTPException(
                403, f"この対象（{entity_type}）へのファイル紐付けは"
                     f"{'/'.join(allowed)} のみ可能です")

    @router.post("/files/{file_id}/links", status_code=201)
    def link_file(file_id: int, payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("entity_type", "entity_id", "link_role",
                                   "visibility_class"),
                         required=("entity_type", "entity_id", "link_role"))

        def operation(db):
            if isinstance(values.get("entity_type"), str):
                require_link_edit_role(actor, values["entity_type"])
            stored = get(db, "stored_files", file_id)
            if stored["status"] != "ACTIVE":
                invalid("有効なファイルのみ紐付けできます")
            table = (FILE_ENTITY_TABLES.get(values["entity_type"])
                     if isinstance(values["entity_type"], str) else None)
            if table is None:
                invalid("entity_type が登録されていません")
            if not _in_set(values["link_role"], LINK_ROLES):
                invalid("link_role が正しくありません")
            visibility = values.get("visibility_class") or "INTERNAL"
            if not _in_set(visibility, VISIBILITY_CLASSES):
                invalid("visibility_class が正しくありません")
            if not _is_int(values["entity_id"]):
                invalid("entity_id が正しくありません")
            if not table_exists(db, table):
                invalid("対象エンティティのテーブルが未実装です")
            get(db, table, values["entity_id"])
            if values["entity_type"] == "MIGRATION_BATCH" \
                    and link_target_is_confirmed(
                        db, "MIGRATION_BATCH", values["entity_id"],
                        lock=True):
                # M-32-R1-R1-R1-R1: the VALIDATED seal covers ADDING
                # links too, judged under the same target-row lock the
                # unlink path uses -- the evidence set a batch was
                # validated against is frozen from VALIDATED onward.
                invalid("検証済み（VALIDATED）以降の移行批次には証跡リンクを"
                        "追加できません（証跡集合は封印されています）")
            row_id = insert(db, actor, "file_links", dict(
                values, file_id=file_id, linked_by=actor.user_id,
                visibility_class=visibility,
            ))
            audit(db, actor.user_id, "g102.files.link", "file_links", row_id,
                  f"{values['entity_type']}:{values['entity_id']}")
            return get(db, "file_links", row_id)

        return write(operation)

    @router.delete("/file-links/{link_id}")
    def unlink_file(link_id: int, actor=Depends(require_actor)):
        def operation(db):
            # M-32-R1-R1-R1 (round 5): lock order is TARGET ROW FIRST,
            # link row second -- the same order the confirming paths
            # use (migration posting locks the batch row, then its
            # item rows). The previous order (link row, then target)
            # let unlink seize the link before the target judgement
            # was serialized against a concurrent confirmation.
            row = get(db, "file_links", link_id)
            require_link_edit_role(actor, row["entity_type"])
            if link_target_is_confirmed(db, row["entity_type"],
                                         row["entity_id"], lock=True):
                invalid("確定事実に紐づくリンクは解除できません")
            row = get(db, "file_links", link_id, lock=True)
            db.execute("DELETE FROM file_links WHERE tenant_id=? AND id=?",
                       (TENANT_ID, link_id))
            audit(db, actor.user_id, "g102.files.unlink", "file_links", link_id,
                  row["link_role"])
            return {"deleted": link_id}

        return write(operation)

    @router.get("/files/links")
    def list_links(entity_type: str = Query(...), entity_id: int = Query(...),
                   actor=Depends(require_actor)):
        role = role_of(actor)
        if role not in ("executive", "hq_finance", "manager", "owner"):
            raise HTTPException(403, "この操作を行う権限がありません")
        with connect() as db:
            if not _in_set(entity_type, FILE_ENTITY_TABLES):
                invalid("entity_type が登録されていません")
            if role == "owner":
                # M-27-R1: visibility_class filtering alone is not
                # authorization -- an owner may only ever see links on
                # entities that belong to THEIR party (owner_accounts),
                # verified against the entity itself.
                account = db.execute(
                    """SELECT party_id FROM owner_accounts
                       WHERE tenant_id=? AND user_id=?""",
                    (TENANT_ID, actor.user_id)).fetchone()
                if account is None:
                    raise HTTPException(403, "オーナー帰属が確認できません")
                if not entity_belongs_to_owner(db, entity_type, entity_id,
                                               account["party_id"]):
                    raise HTTPException(403, "この対象はご自身の所有ではありません")
            rows = db.execute(
                """SELECT l.*, f.original_name, f.mime_type, f.sha256
                   FROM file_links l JOIN stored_files f
                     ON f.tenant_id=l.tenant_id AND f.id=l.file_id
                   WHERE l.tenant_id=? AND l.entity_type=? AND l.entity_id=?
                   ORDER BY l.id""",
                (TENANT_ID, entity_type, entity_id),
            ).fetchall()
            if role == "owner":
                rows = [r for r in rows if r["visibility_class"] == "OWNER_VISIBLE"]
            return rows

    def entity_belongs_to_owner(db, entity_type, entity_id, party_id):
        """Object-level ownership for the owner portal: which party owns
        the linked entity, per entity type. Types with no owner attribution
        (bank evidence, migration batches, document instances) are never
        owner-visible."""
        if entity_type == "UNIT":
            row = get(db, "units", entity_id)
            return row["owner_party_id"] == party_id
        if entity_type == "BUILDING":
            counts = db.execute(
                """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN owner_party_id=? THEN 1 ELSE 0 END) AS mine
                   FROM units WHERE tenant_id=? AND building_id=?""",
                (party_id, TENANT_ID, entity_id)).fetchone()
            return bool(counts["total"]) and \
                int(counts["mine"] or 0) == int(counts["total"])
        if entity_type == "MANAGEMENT_CONTRACT":
            row = get(db, "management_contracts", entity_id)
            return row["owner_party_id"] == party_id
        if entity_type == "LEASE":
            row = get(db, "leases", entity_id)
            unit = get(db, "units", row["unit_id"])
            return unit["owner_party_id"] == party_id
        if entity_type == "WORK_ORDER":
            row = get(db, "work_orders", entity_id)
            if row["unit_id"] is not None:
                unit = get(db, "units", row["unit_id"])
                return unit["owner_party_id"] == party_id
            if row["management_contract_id"] is not None:
                contract = get(db, "management_contracts",
                               row["management_contract_id"])
                return contract["owner_party_id"] == party_id
            return False
        if entity_type in ("INSPECTION", "COMPLAINT"):
            table = FILE_ENTITY_TABLES[entity_type]
            row = get(db, table, entity_id)
            if row.get("unit_id") is not None:
                unit = get(db, "units", row["unit_id"])
                return unit["owner_party_id"] == party_id
            return db.execute(
                """SELECT COUNT(*) AS n FROM units WHERE tenant_id=?
                   AND building_id=? AND owner_party_id=?""",
                (TENANT_ID, row["building_id"], party_id)).fetchone()["n"] > 0
        return False

    # ------------------------------------------------------------------
    # Contract-month dispositions (spec 10.3; M-16 shared evidence,
    # recomputed inside the confirmation transaction)
    # ------------------------------------------------------------------
    def obligation_settled_fact(db, obligation, as_of=None):
        """Settled amount of an advance-refund obligation, recomputed from
        the settling facts that point at it -- never from the
        settled_amount cache column. Settling facts (spec 7.4 (1)) are:
        (a) fund entries whose source is the obligation (actual refunds),
        and (b) settlement_lines ADJUSTMENT rows whose source is the
        obligation (settlement deductions)."""
        bound = " AND accounting_month<=?" if as_of else ""
        params = [TENANT_ID, obligation["id"]]
        if as_of:
            params.append(as_of)
        row = db.execute(
            f"""SELECT COALESCE(SUM(amount),0) AS s FROM fund_ledger_entries
                WHERE tenant_id=? AND source_type='ADVANCE_REFUND_OBLIGATION'
                  AND source_id=?{bound}""",
            tuple(params)).fetchone()
        settled = int(row["s"])
        # M-18-R1-R1-R1: an ADJUSTMENT line settles the obligation ONLY
        # when its settlement is FINALIZED -- a draft settlement must
        # never reduce the obligation early (both as_of branches).
        if as_of:
            lines = db.execute(
                """SELECT COALESCE(SUM(l.amount),0) AS s FROM settlement_lines l
                   JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                     AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.line_type='ADJUSTMENT'
                     AND l.source_type='ADVANCE_REFUND_OBLIGATION'
                     AND l.source_id=? AND s.settlement_month<=?
                     AND s.status='FINALIZED'""",
                (TENANT_ID, obligation["id"], as_of)).fetchone()
        else:
            lines = db.execute(
                """SELECT COALESCE(SUM(l.amount),0) AS s FROM settlement_lines l
                   JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                     AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.line_type='ADJUSTMENT'
                     AND l.source_type='ADVANCE_REFUND_OBLIGATION'
                     AND l.source_id=? AND s.status='FINALIZED'""",
                (TENANT_ID, obligation["id"])).fetchone()
        return settled + int(lines["s"])

    def obligation_reduction_fact(db, obligation, as_of=None):
        """G1-03 carryover 3 (M-18 closed): the reduction of an obligation
        ITSELF towards L_target is carried by the INDEPENDENT non-cash
        fact chain advance_obligation_reductions (migration v7) -- never
        by fund_ledger_entries. An OUT fund entry still cannot masquerade
        as a non-cash obligation adjustment: fund entries settle an
        obligation only through obligation_settled_fact. The obligation
        amount column stays immutable; reductions are signed facts
        (amount > 0 = reduction magnitude) bounded by accounting month."""
        bound = " AND accounting_month<=?" if as_of else ""
        params = [TENANT_ID, obligation["id"]]
        if as_of:
            params.append(as_of)
        row = db.execute(
            f"""SELECT COALESCE(SUM(amount),0) AS s
                FROM advance_obligation_reductions
                WHERE tenant_id=? AND obligation_id=?{bound}""",
            tuple(params)).fetchone()
        return int(row["s"])

    def expense_quantities(db, liability, as_of=None):  # noqa: F811
        """Spec 7.4 quantities for one liability, recomputed from facts.

        as_of (a month-start date) bounds every fact family by its own
        accounting month (M-17-R1): roots, corrections, dispositions,
        credits, movements, payments, fulfillments, reservations and
        obligations each carry their own period, and a fact from a later
        month never flows into an earlier as-of view. W_t and T are
        computed from their OWN fact chains (M-18-R1): W_t only from
        allocation pending amounts minus recorded transfers-in, T only
        from withdrawal rows' t_quota minus their t_consumed -- the two
        are never netted against each other."""
        def bounded(table_rows, key="accounting_month"):
            if as_of is None:
                return table_rows
            return [r for r in table_rows
                    if r[key] is None or r[key] <= as_of]

        from fractions import Fraction as _Fr
        Fraction = _Fr
        confirmed = int(liability["amount"])
        payments = bounded(db.execute(
            """SELECT * FROM expense_payments WHERE tenant_id=?
               AND liability_id=?""",
            (TENANT_ID, liability["id"])).fetchall())

        def payment_net(row):
            if row["entry_kind"] == "OPENING_TAKEN_OVER":
                base = int(row["historical_paid_amount"] or 0)
            else:
                base = int(row["paid_amount"])
            return -base if row["reversal_of_id"] is not None else base

        # M-18-R1-R1-R1: the SINGLE-payment effective amount -- what one
        # payment row can still carry (e.g. as W_t transfer room) -- is
        # its own amount minus the reversal rows that point AT it
        # (reversal_of_id = this payment). Chain totals keep using
        # payment_net, where each reversal row already counts exactly
        # once as a negative, so nothing is deducted twice.
        reversal_amount_by_original = {}
        for r in payments:
            if r["reversal_of_id"] is not None:
                reversal_amount_by_original[r["reversal_of_id"]] = \
                    reversal_amount_by_original.get(r["reversal_of_id"], 0) \
                    + abs(payment_net(r))

        def payment_effective(row):
            if row["reversal_of_id"] is not None:
                return payment_net(row)
            return payment_net(row) - reversal_amount_by_original.get(
                row["id"], 0)

        fulfilled = sum(payment_net(r) for r in payments)
        principal = sum(
            payment_net(r) for r in payments
            if r["payer_fund_source"] == "COMPANY_FUNDS"
            and r["entry_kind"] == "ACTUAL")
        principal += sum(
            int(r["opening_receivable_amount"] or 0) for r in payments
            if r["entry_kind"] == "OPENING_TAKEN_OVER")
        fulfillments = bounded(db.execute(
            """SELECT * FROM liability_fulfillments WHERE tenant_id=?
               AND liability_id=?""",
            (TENANT_ID, liability["id"])).fetchall())
        # M-18-R1-R1 netting: a REVERSAL row deducts BY AMOUNT from its
        # original (its amount is negative); the original stays live for
        # the remainder. Whole-row exclusion turned a 2,000 partial
        # reversal of a 10,000 recovery into R=0 -- that was wrong.
        reversal_by_original = {}
        for f in fulfillments:
            if f["fulfillment_type"] == "REVERSAL" \
                    and f["reversal_of_id"] is not None:
                reversal_by_original.setdefault(f["reversal_of_id"], []).append(f)

        def net_amount(f):
            return int(f["amount"]) + sum(
                int(r["amount"]) for r in reversal_by_original.get(f["id"], ()))

        split_anomaly = False

        def net_split(f, key):
            # M-18-R1-R1-R1: NO proportional derivation. When a reversal
            # row does not carry this key's split amount, the quantity
            # is NOT attributable: flag an explicit anomaly and leave
            # the base untouched -- consumers must treat the whole
            # result as not consumable (see the anomaly keys below).
            nonlocal split_anomaly
            base = int(f[key] or 0)
            out = Fraction(base)
            for r in reversal_by_original.get(f["id"], ()):
                if r[key] is not None:
                    out += Fraction(int(r[key]))
                else:
                    split_anomaly = True
            return out

        live = [f for f in fulfillments if f["fulfillment_type"] != "REVERSAL"]
        recovered = sum(net_amount(f) for f in live
                        if f["fulfillment_type"] == "ADVANCE_RECOVERY"
                        and f["source_kind"] != "ALLOCATION")
        recovered += sum(int(net_split(f, "matched_amount")) for f in live
                         if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED")
        # W_t fact chain (M-18-R1-R1): a transfer-in is an
        # ADVANCE_RECOVERY row sourced on the allocation AND carrying the
        # actual payment's id (payment_id): the payment row is the
        # transfer carrier (spec 7.4 R6-01(2)). Per allocation the
        # transfer is capped at the allocation's pending remainder; per
        # PAYMENT the cumulative transfer is capped at the payment's own
        # effective amount -- one 4,000 payment cannot transfer 4,000
        # into two allocations.
        payment_by_id = {p["id"]: p for p in payments}
        payment_transfer_used = {}
        transfers_in = 0
        wt_anomaly = False
        for alloc in live:
            if alloc["fulfillment_type"] != "TENANT_PAYMENT_ALLOCATED":
                continue
            moved = 0
            for f in live:
                if not (f["fulfillment_type"] == "ADVANCE_RECOVERY"
                        and f["source_kind"] == "ALLOCATION"
                        and f["source_id"] == alloc["id"]):
                    continue
                pay = payment_by_id.get(f.get("payment_id") or 0)
                if pay is None:
                    wt_anomaly = True  # transfer without a payment carrier
                    continue
                want = net_amount(f)
                room = payment_effective(pay) - payment_transfer_used.get(pay["id"], 0)
                take = max(0, min(want, room))
                if take < want:
                    wt_anomaly = True
                payment_transfer_used[pay["id"]] = \
                    payment_transfer_used.get(pay["id"], 0) + take
                moved += take
            pending_eff = int(net_split(alloc, "pending_amount"))
            if moved > pending_eff:
                wt_anomaly = True
                moved = pending_eff
            transfers_in += moved
        recovered += transfers_in
        wt = sum(int(net_split(f, "pending_amount")) for f in live
                 if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED")
        wt -= transfers_in
        reservations = db.execute(
            """SELECT * FROM expense_reservations WHERE tenant_id=?
               AND liability_id=?""",
            (TENANT_ID, liability["id"])).fetchall()
        reserved_q = 0
        for reservation in reservations:
            movements = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS m
                   FROM expense_reservation_movements WHERE tenant_id=?
                     AND reservation_id=?"""
                + (" AND accounting_month<=?" if as_of else ""),
                (TENANT_ID, reservation["id"]) + ((as_of,) if as_of else ()),
            ).fetchone()
            reserved_q += int(reservation["reserved_amount"]) - int(movements["m"])
        # T fact chain: per withdrawal row, quota minus what re-payments
        # consumed FROM THAT ROW (withdrawal_refund_id linkage only).
        t_balance = 0
        t_anomaly = False
        for row in payments:
            if row["t_quota_amount"] is not None:
                consumed = sum(int(r["t_consumed_amount"] or 0) for r in payments
                               if r["withdrawal_refund_id"] == row["id"])
                if consumed > int(row["t_quota_amount"]):
                    t_anomaly = True
                    consumed = int(row["t_quota_amount"])
                t_balance += int(row["t_quota_amount"]) - consumed
        obligations = db.execute(
            """SELECT * FROM advance_refund_obligations WHERE tenant_id=?
               AND liability_id=?""",
            (TENANT_ID, liability["id"])).fetchall()
        if as_of is not None:
            obligations = [o for o in obligations
                           if o["occurred_accounting_month"] <= as_of]
        advance_open = 0
        settled_total = 0
        for obligation in obligations:
            settled = obligation_settled_fact(db, obligation, as_of)
            reduction = obligation_reduction_fact(db, obligation, as_of)
            settled_total += settled
            advance_open += int(obligation["amount"]) - settled - reduction
        recovered -= settled_total
        # G1-03 carryover 3: L_target is now computed FORMALLY from the
        # fact chains (frozen section 7.4 (1): L_target = max(0, R-P-T)).
        # The recorded reduction facts are consumed above; whatever part
        # of the open obligation still exceeds L_target is a PENDING
        # reduction -- only that remainder keeps the DEFERRED status.
        l_target = max(0, recovered - principal - t_balance)
        pending_reduction = max(0, advance_open - l_target)
        unfulfilled = confirmed - fulfilled
        n_value = unfulfilled - reserved_q
        n_new_raw = n_value - wt - t_balance
        return {
            "C_confirmed": confirmed, "F_fulfilled": fulfilled,
            "U_unfulfilled": unfulfilled, "Q_reserved": reserved_q,
            "N_remaining": n_value, "Wt_pending": wt, "T_balance": t_balance,
            "N_new": max(0, n_new_raw), "N_new_raw": n_new_raw,
            "N_new_anomaly": n_new_raw < 0,
            "Split_anomaly": split_anomaly,
            "Wt_anomaly": wt_anomaly, "T_anomaly": t_anomaly,
            # M-18-R1-R1-R1: explicit consumability + the deferred
            # L_target reduction component (M-18 (4)).
            # M-18-R1-R1-R1-R1: when principal has over-covered the
            # recovered amount while an advance obligation is still
            # open (D_advance > 0 with L_advance_open > 0), the excess
            # can only be resolved by reducing the obligation towards
            # L_target -- a mechanism deferred to G1-03. (The R2D10
            # shape's negative N_new_raw is itself a symptom of that
            # missing adjustment -- the supplementary payment over-
            # fulfils precisely because it could not reduce L -- so
            # DEFERRED takes precedence over the N_new negativity flag;
            # hard fact-chain anomalies (split / W_t / T) still win.)
            # The computed
            # D/L amounts are then NOT finished business truth and must
            # not be labelled OK: consumers may read the eligibility
            # status only, never the unfinished amounts.
            "quantities_status": (
                "NOT_CONSUMABLE_ANOMALY"
                if (wt_anomaly or t_anomaly or split_anomaly)
                else "NOT_CONSUMABLE_DEFERRED"
                if pending_reduction > 0
                else "NOT_CONSUMABLE_ANOMALY"
                if n_new_raw < 0
                else "OK"),
            # A reversal without split amounts (Split_anomaly) leaves
            # the R / W_t attribution of the reversal indeterminate, so
            # the recovered-amount reduction feeding L_target cannot be
            # formally fixed either: that component stays DEFERRED
            # until the split is resolved by facts (M-18 R5-18e).
            "L_reduction_status": (
                "DEFERRED_G1_03"
                if pending_reduction > 0 or split_anomaly
                else "FACT_CHAIN_G1_03"),
            "L_target": l_target,
            "L_pending_reduction": pending_reduction,
            "P_principal": principal, "R_recovered_advance": recovered,
            "L_advance_open": advance_open,
            "D_advance": principal - recovered + advance_open + t_balance,
        }

    def disposition_evidence(db, contract_id, period):
        """SKIPPED evidence (spec 10.3, frozen categories), recomputed from
        CURRENT effective facts (M-16-R1): this month's charges, the
        month roots' as-of residual B, open credit obligations L, active
        reservations, open remittance obligations, unallocated payments,
        unfulfilled confirmed expenses, unsettled advance D, open
        advance-refund obligations, and pending corrections. Historical
        original amounts (e.g. a CONFIRMED expense's face value) are never
        used as a stand-in for a current unsettled balance."""
        import calendar as _calendar
        _last = _calendar.monthrange(period.year, period.month)[1]
        month_end = period.replace(day=_last)
        charges = db.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(rc.amount),0) AS amount
               FROM rent_charges rc
               JOIN leases l ON l.tenant_id=rc.tenant_id AND l.id=rc.lease_id
               JOIN management_contract_units cu
                 ON cu.tenant_id=l.tenant_id AND cu.unit_id=l.unit_id
               WHERE rc.tenant_id=? AND cu.management_contract_id=?
                 AND rc.service_month=?
                 AND cu.valid_from < ? AND (cu.valid_to IS NULL OR cu.valid_to >= ?)""",
            (TENANT_ID, contract_id, period, month_end, period),
        ).fetchone()
        settlements = db.execute(
            """SELECT COUNT(*) AS n FROM owner_settlements WHERE tenant_id=?
               AND management_contract_id=? AND settlement_month=?""",
            (TENANT_ID, contract_id, period),
        ).fetchone()
        accruals_origin = db.execute(
            """SELECT COUNT(*) AS n FROM management_fee_accruals
               WHERE tenant_id=? AND management_contract_id=? AND period_month=?""",
            (TENANT_ID, contract_id, period),
        ).fetchone()
        accruals_posted = db.execute(
            """SELECT COUNT(*) AS n FROM management_fee_accruals
               WHERE tenant_id=? AND management_contract_id=? AND posted_month=?""",
            (TENANT_ID, contract_id, period),
        ).fetchone()
        # Root residual B for THIS month's roots, as-of the month end,
        # via the same per-root computation as the recalc endpoint.
        roots = db.execute(
            """SELECT * FROM management_fee_accruals WHERE tenant_id=?
               AND management_contract_id=? AND period_month<=?
               AND posted_month<=? AND accrual_kind='ORIGINAL'""",
            (TENANT_ID, contract_id, period, period),
        ).fetchall()
        accrual_open_count = 0
        accrual_open_amount = 0
        credits_open_amount = 0
        for root in roots:
            view = fee_root_view(db, root, period)
            if view["B_balance"] > 0:
                accrual_open_count += 1
                accrual_open_amount += view["B_balance"]
            credits_open_amount += view["L_credits"]
        reservations = db.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(r.reserved_amount),0) AS amount
               FROM expense_reservations r
               JOIN expense_liabilities li ON li.tenant_id=r.tenant_id AND li.id=r.liability_id
               JOIN expense_items ei ON ei.tenant_id=li.tenant_id AND ei.id=li.expense_item_id
               WHERE r.tenant_id=? AND ei.management_contract_id=? AND r.status='ACTIVE'""",
            (TENANT_ID, contract_id),
        ).fetchone()
        obligations = db.execute(
            """SELECT COUNT(*) AS n FROM remittance_obligations o
               JOIN owner_settlements s ON s.tenant_id=o.tenant_id AND s.id=o.settlement_id
               WHERE o.tenant_id=? AND s.management_contract_id=?
                 AND o.status IN ('OPEN','INSTRUCTED','UNKNOWN')""",
            (TENANT_ID, contract_id),
        ).fetchone()
        unallocated = db.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(amount),0) AS amount FROM payments
               WHERE tenant_id=? AND management_contract_id=? AND status='UNALLOCATED'""",
            (TENANT_ID, contract_id),
        ).fetchone()
        # Per-liability current unsettled quantities (as-of the month).
        liabilities = db.execute(
            """SELECT li.* FROM expense_liabilities li
               JOIN expense_items ei ON ei.tenant_id=li.tenant_id
                 AND ei.id=li.expense_item_id
               WHERE li.tenant_id=? AND ei.management_contract_id=?
                 AND ei.status='CONFIRMED'""",
            (TENANT_ID, contract_id),
        ).fetchall()
        expense_unfulfilled = 0
        advance_d = 0
        refund_open = 0
        quantities_anomaly = 0
        for liability in liabilities:
            quantities = expense_quantities(db, liability, as_of=period)
            if quantities["quantities_status"] != "OK":
                # An anomalous liability's truncated numbers (N_new and
                # friends) are NOT consumable evidence: flag explicitly
                # instead of presenting them as usable amounts.
                quantities_anomaly = 1
                continue
            expense_unfulfilled += max(0, quantities["U_unfulfilled"])
            advance_d += max(0, quantities["D_advance"])
            refund_open += quantities["L_advance_open"]
        corrections = db.execute(
            """SELECT COUNT(*) AS n FROM management_fee_accruals
               WHERE tenant_id=? AND management_contract_id=?
                 AND accrual_kind IN ('REVERSAL','DIFFERENCE') AND approved_by IS NULL
                 AND (period_month=? OR posted_month=?)""",
            (TENANT_ID, contract_id, period, period),
        ).fetchone()
        return {
            "rent_charges_count": int(charges["n"]),
            "rent_charges_amount": int(charges["amount"]),
            "settlements_count": int(settlements["n"]),
            "fee_accruals_origin_count": int(accruals_origin["n"]),
            "fee_accruals_posted_count": int(accruals_posted["n"]),
            "accrual_open_count": accrual_open_count,
            "accrual_open_amount": accrual_open_amount,
            "credits_open_amount": credits_open_amount,
            "active_reservations_count": int(reservations["n"]),
            "active_reservations_amount": int(reservations["amount"]),
            "open_obligations_count": int(obligations["n"]),
            "unallocated_payments_count": int(unallocated["n"]),
            "unallocated_payments_amount": int(unallocated["amount"]),
            "expense_quantities_anomaly": quantities_anomaly,
            "expense_unfulfilled_amount": expense_unfulfilled,
            "advance_D_amount": advance_d,
            "refund_obligations_open_amount": refund_open,
            "pending_corrections_count": int(corrections["n"]),
        }

    @router.post("/contract-month-dispositions", status_code=201)
    def register_disposition(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("management_contract_id", "period_month",
                                   "result", "reason"),
                         required=("management_contract_id", "period_month",
                                   "result", "reason"))

        def operation(db):
            if not _is_int(values["management_contract_id"]):
                invalid("management_contract_id が正しくありません")
            contract = get(db, "management_contracts",
                           values["management_contract_id"], lock=True)
            revalidate_confirmed_skipped(db, contract["id"], actor)
            period = _check_date(values["period_month"], "period_month").replace(day=1)
            _check_str(values["reason"], "reason", 2000)
            if values["result"] != "SKIPPED":
                invalid("G1-02 で登録できるのは SKIPPED のみです")
            evidence = disposition_evidence(db, contract["id"], period)
            if any(evidence.values()):
                invalid("対象月に事実が存在するため SKIPPED を登録できません")
            revision = db.execute(
                """SELECT COALESCE(MAX(revision),0) AS r
                   FROM contract_month_dispositions WHERE tenant_id=?
                   AND management_contract_id=? AND period_month=?""",
                (TENANT_ID, contract["id"], period),
            ).fetchone()["r"]
            row_id = insert(db, actor, "contract_month_dispositions", dict(
                management_contract_id=contract["id"], period_month=period,
                revision=int(revision) + 1, result="SKIPPED",
                reason=values["reason"],
                evidence_snapshot=json.dumps(evidence),
                registered_by=actor.user_id, status="REGISTERED",
            ))
            audit(db, actor.user_id, "g102.dispositions.register",
                  "contract_month_dispositions", row_id,
                  f"contract {contract['id']} {period}")
            return get(db, "contract_month_dispositions", row_id)

        return write(operation)

    @router.post("/contract-month-dispositions/{row_id}/confirm")
    def confirm_disposition(row_id: int, payload: dict, actor=Depends(manager)):
        payload = dict(payload)

        def operation(db):
            # M-16-R1-R1-R1-R1-R1: the pre-lock probe is used ONLY to
            # locate the contract id whose row lock serializes this
            # confirmation against fact writes. No decision data is
            # taken from it: the disposition row is re-read FOR UPDATE
            # below (after the contract lock) and the evidence is
            # recomputed from latest reads inside the critical section.
            probe = get(db, "contract_month_dispositions", row_id)
            contract = get(db, "management_contracts",
                           probe["management_contract_id"], lock=True)
            row = get(db, "contract_month_dispositions", row_id, lock=True)
            check_version(payload, row)
            if row["status"] != "REGISTERED":
                conflict("登録済みのもののみ確定できます")
            if row["registered_by"] == actor.user_id:
                invalid("登録者と同じユーザーは確定できません")
            # M-16: evidence is recomputed inside this transaction; a
            # disposition whose month gained facts is invalidated, never
            # confirmed on stale evidence.
            evidence = disposition_evidence(db, contract["id"], row["period_month"])
            if any(evidence.values()):
                # The invalidation must COMMIT even though the request is
                # rejected: return a sentinel instead of raising inside the
                # transaction (raising would roll the invalidation back).
                update(db, actor, "contract_month_dispositions", row,
                       {"status": "INVALIDATED",
                        "evidence_snapshot": json.dumps(evidence)})
                audit(db, actor.user_id, "g102.dispositions.invalidate_stale",
                      "contract_month_dispositions", row_id, "INVALIDATED")
                return {"__invalidated__": True}
            update(db, actor, "contract_month_dispositions", row,
                   {"status": "CONFIRMED", "confirmed_by": actor.user_id,
                    "evidence_snapshot": json.dumps(evidence)})
            audit(db, actor.user_id, "g102.dispositions.confirm",
                  "contract_month_dispositions", row_id, "CONFIRMED")
            return get(db, "contract_month_dispositions", row_id)

        result = write(operation)
        if isinstance(result, dict) and result.get("__invalidated__"):
            invalid("確定時点の再計算で対象月に事実が検出されたため、この disposition は無効化されました")
        return result

    def revalidate_confirmed_skipped(db, contract_id, actor):
        """Spec 10.3: a CONFIRMED SKIPPED disposition whose evidence no
        longer holds (a fact appeared afterwards -- including an unpaid
        root carried over from an earlier month) is INVALIDATED, keeping
        its history row; re-registration uses a new revision.

        M-16-R1-R1-R1-R1: this path takes the SAME contract-level lock
        confirm_disposition takes (the management_contracts row,
        FOR UPDATE) and re-reads the CONFIRMED set FOR UPDATE inside it
        (latest read). Fact writes (which call this via
        revalidate_all_confirmed_skipped) and confirmations therefore
        serialize on one common guard: in any interleaving, a SKIPPED
        confirmed against facts that have since appeared is invalidated
        by the fact write itself, and a confirmation re-verifies its
        evidence inside the same lock before committing."""
        get(db, "management_contracts", contract_id, lock=True)
        rows = db.execute(
            """SELECT * FROM contract_month_dispositions WHERE tenant_id=?
               AND management_contract_id=? AND status='CONFIRMED'
               AND result='SKIPPED' ORDER BY period_month, revision
               FOR UPDATE""",
            (TENANT_ID, contract_id)).fetchall()
        invalidated = []
        for row in rows:
            evidence = disposition_evidence(db, contract_id, row["period_month"])
            if any(evidence.values()):
                update(db, actor, "contract_month_dispositions", row,
                       {"status": "INVALIDATED",
                        "evidence_snapshot": json.dumps(evidence)})
                audit(db, actor.user_id, "g102.dispositions.revalidate",
                      "contract_month_dispositions", row["id"],
                      "INVALIDATED: facts appeared after confirmation")
                invalidated.append(row["id"])
        return invalidated

    def revalidate_skipped_for_fact_contracts(db, actor, contract_ids):
        """M-16-R1-R1-R1-R1-R1 (GPT round 6): the FACT-WRITING side
        determines the locking set. A fact write knows exactly which
        contracts its facts belong to; for each of those contracts the
        SKIPPED revalidation runs inside the SAME transaction /
        serialization boundary (revalidate_confirmed_skipped takes the
        common contract row lock and re-reads the CONFIRMED set
        FOR UPDATE there, so every decision read is a latest read taken
        after the lock). A confirmation that committed first is
        invalidated by the fact write itself; a confirmation that comes
        afterwards re-verifies its evidence under the same lock. The
        batch entry revalidate_all_confirmed_skipped below -- which
        screens candidates from already-CONFIRMED dispositions -- is
        retained ONLY as a supplementary sweep and is never the sole
        trigger path: a contract missed by that screen cannot be
        missed here, because the fact itself names the contract."""
        invalidated = []
        for cid in contract_ids:
            if cid is not None:
                invalidated += revalidate_confirmed_skipped(db, cid, actor)
        return invalidated

    def revalidate_all_confirmed_skipped(db, actor):
        """M-16-R1-R1-R1: automatic SKIPPED invalidation (batch sweep,
        supplementary since M-16-R1-R1-R1-R1-R1: the primary trigger is
        revalidate_skipped_for_fact_contracts, driven by the contracts
        the fact write itself affects). Called from the existing
        fact-writing entries of this batch (migration posting, manual
        transfer) so a CONFIRMED SKIPPED whose evidence no longer
        holds is invalidated by the fact write itself -- never left
        consumable until an operator happens to call revalidate."""
        contract_ids = db.execute(
            """SELECT DISTINCT management_contract_id AS cid
               FROM contract_month_dispositions WHERE tenant_id=?
                 AND status='CONFIRMED' AND result='SKIPPED'""",
            (TENANT_ID,)).fetchall()
        invalidated = []
        for row in contract_ids:
            invalidated += revalidate_confirmed_skipped(
                db, row["cid"], actor)
        return invalidated

    @router.post("/contract-month-dispositions/revalidate")
    def revalidate_dispositions(
            payload: dict,
            actor=Depends(require_roles("hq_finance", "manager",
                                        "executive"))):
        contract_id = payload.get("management_contract_id") \
            if isinstance(payload, dict) else None
        if not _is_int(contract_id):
            invalid("management_contract_id が正しくありません")

        def operation(db):
            contract = get(db, "management_contracts", contract_id, lock=True)
            return {"invalidated_ids": revalidate_confirmed_skipped(
                db, contract["id"], actor)}

        return write(operation)

    @router.post("/contract-month-dispositions/{row_id}/invalidate")
    def invalidate_disposition(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            row = get(db, "contract_month_dispositions", row_id, lock=True)
            check_version(payload, row)
            if row["status"] not in {"REGISTERED", "CONFIRMED"}:
                conflict("現在の状態では無効化できません")
            update(db, actor, "contract_month_dispositions", row,
                   {"status": "INVALIDATED"})
            audit(db, actor.user_id, "g102.dispositions.invalidate",
                  "contract_month_dispositions", row_id, "INVALIDATED")
            return get(db, "contract_month_dispositions", row_id)

        return write(operation)

    @router.get("/contract-month-dispositions", dependencies=[Depends(finance_read)])
    def list_dispositions(management_contract_id: int = Query(...)):
        with connect() as db:
            return db.execute(
                """SELECT * FROM contract_month_dispositions WHERE tenant_id=?
                   AND management_contract_id=? ORDER BY period_month, revision""",
                (TENANT_ID, management_contract_id)).fetchall()

    # ------------------------------------------------------------------
    # Read-only recalculation (spec 6.2 / 7.4; M-17 / M-18). Posting
    # engines are G1-03; these endpoints only recompute from facts.
    # ------------------------------------------------------------------
    def credit_open_amount(db, credit, as_of=None):
        """L_credit for one credit row, recomputed from MOVEMENTS only
        (R3-03): effective obligation = amount - reductions; settled_net
        from OFFSET/REPAYMENT movements net of their reversals. The
        settled_amount column is a derived cache and is never read as
        truth (M-17-R1). as_of bounds movements by accounting_month."""
        movements = db.execute(
            """SELECT * FROM management_fee_credit_movements
               WHERE tenant_id=? AND credit_id=?"""
            + (" AND accounting_month<=?" if as_of else ""),
            (TENANT_ID, credit["id"]) + ((as_of,) if as_of else ())).fetchall()
        settled = sum(int(m["amount"]) for m in movements
                      if m["movement_type"] in ("OFFSET", "REPAYMENT"))
        settled += sum(int(m["amount"]) for m in movements
                       if m["movement_type"] == "REVERSAL"
                       and m["source_kind"] == "MOVEMENT")
        reduction = -sum(int(m["amount"]) for m in movements
                         if m["movement_type"] == "REVERSAL"
                         and m["source_kind"] == "ACCRUAL_CORRECTION")
        return max(0, int(credit["amount"]) - reduction - settled)

    def fee_root_view(db, root, period):
        """Per-root as-of view (spec 6.2): the accrual family, deductions,
        dispositions and credits are EACH bounded by the requested month
        (M-17-R1) -- a correction or movement posted in a later month
        never flows into this month's view."""
        family = db.execute(
            """SELECT COALESCE(SUM(accrued_amount),0) AS a
               FROM management_fee_accruals WHERE tenant_id=?
                 AND (id=? OR (original_accrual_id=? AND posted_month<=?))""",
            (TENANT_ID, root["id"], root["id"], period)).fetchone()
        deductions = db.execute(
            """SELECT COALESCE(SUM(d.amount),0) AS r
               FROM management_fee_deductions d
               JOIN owner_settlements s ON s.tenant_id=d.tenant_id
                 AND s.id=d.settlement_id
               WHERE d.tenant_id=? AND d.root_accrual_id=?
                 AND d.effective_status='EFFECTIVE'
                 AND s.settlement_month<=?""",
            (TENANT_ID, root["id"], period)).fetchone()
        dispositions = db.execute(
            """SELECT disposition_type, COALESCE(SUM(amount),0) AS total
               FROM management_fee_dispositions WHERE tenant_id=?
                 AND root_accrual_id=? AND accounting_month<=?
               GROUP BY disposition_type""",
            (TENANT_ID, root["id"], period)).fetchall()
        ext = sum(int(r["total"]) for r in dispositions
                  if r["disposition_type"] == "EXTERNAL_RECOVERY")
        write_off = sum(int(r["total"]) for r in dispositions
                        if r["disposition_type"] == "WRITE_OFF")
        credits = db.execute(
            """SELECT * FROM management_fee_credits WHERE tenant_id=?
               AND root_accrual_id=? AND occurred_accounting_month<=?""",
            (TENANT_ID, root["id"], period)).fetchall()
        settled_net = 0
        open_l = 0
        for credit in credits:
            movements = db.execute(
                """SELECT * FROM management_fee_credit_movements
                   WHERE tenant_id=? AND credit_id=? AND accounting_month<=?""",
                (TENANT_ID, credit["id"], period)).fetchall()
            settled_net += sum(
                int(m["amount"]) for m in movements
                if m["movement_type"] in ("OFFSET", "REPAYMENT"))
            settled_net += sum(
                int(m["amount"]) for m in movements
                if m["movement_type"] == "REVERSAL"
                and m["source_kind"] == "MOVEMENT")
            open_l += credit_open_amount(db, credit, as_of=period)
        r_net = int(deductions["r"]) + ext - settled_net
        a = int(family["a"])
        return {
            "root_accrual_id": root["id"], "A_accrued": a,
            "R_recovered": r_net, "W_write_off": write_off,
            "L_credits": open_l, "B_balance": a - r_net - write_off + open_l,
        }

    def source_usage_anomalies(db, management_contract_id, period):
        """Cross-credit source cap (spec 6.4 (4) / section 22.2a), as a
        read-only recalculation: for every settlement fact used to settle
        credits of this contract, the net settled amount across ALL
        credits (ALL contracts -- a source fact is one economic fact) may
        not exceed the source fact's own amount. REVERSAL movements carry
        source_kind='MOVEMENT' and point at the original movement via
        reversal_of_id: their (negative) amount is attributed to the
        ORIGINAL movement's source, so a legal reversal releases quota
        (M-17-R1-R1)."""
        movements = db.execute(
            """SELECT m.* FROM management_fee_credit_movements m
               WHERE m.tenant_id=? AND m.accounting_month<=?""",
            (TENANT_ID, period)).fetchall()
        by_id = {m["id"]: m for m in movements}
        touched = db.execute(
            """SELECT DISTINCT m.source_kind, m.source_id
               FROM management_fee_credit_movements m
               JOIN management_fee_credits c
                 ON c.tenant_id=m.tenant_id AND c.id=m.credit_id
               JOIN management_fee_accruals a
                 ON a.tenant_id=c.tenant_id AND a.id=c.root_accrual_id
               WHERE m.tenant_id=? AND a.management_contract_id=?
                 AND m.accounting_month<=?
                 AND m.source_kind IN ('SETTLEMENT_LINE','FUND_ENTRY')""",
            (TENANT_ID, management_contract_id, period)).fetchall()
        net_by_source = {}
        for m in movements:
            if m["movement_type"] in ("OFFSET", "REPAYMENT") \
                    and m["source_kind"] in ("SETTLEMENT_LINE", "FUND_ENTRY"):
                key = (m["source_kind"], m["source_id"])
                net_by_source[key] = net_by_source.get(key, 0) + int(m["amount"])
            elif m["movement_type"] == "REVERSAL" \
                    and m["source_kind"] == "MOVEMENT" \
                    and m["reversal_of_id"] in by_id:
                orig = by_id[m["reversal_of_id"]]
                if orig["source_kind"] in ("SETTLEMENT_LINE", "FUND_ENTRY"):
                    key = (orig["source_kind"], orig["source_id"])
                    net_by_source[key] = net_by_source.get(key, 0) + int(m["amount"])
        rows = [{"source_kind": k[0], "source_id": k[1],
                 "settled": net_by_source[k], "reversed": 0}
                for k in {(t["source_kind"], t["source_id"]) for t in touched}]
        anomalies = []
        for row in rows:
            net = int(row["settled"]) + int(row["reversed"])
            if row["source_kind"] == "SETTLEMENT_LINE":
                fact = db.execute(
                    "SELECT amount FROM settlement_lines WHERE tenant_id=? AND id=?",
                    (TENANT_ID, row["source_id"])).fetchone()
            else:
                fact = db.execute(
                    "SELECT amount FROM fund_ledger_entries WHERE tenant_id=? AND id=?",
                    (TENANT_ID, row["source_id"])).fetchone()
            if fact is None:
                anomalies.append({
                    "source_kind": row["source_kind"],
                    "source_id": row["source_id"], "used": net,
                    "source_amount": None, "reason": "source fact not found"})
            elif net > int(fact["amount"]):
                anomalies.append({
                    "source_kind": row["source_kind"],
                    "source_id": row["source_id"], "used": net,
                    "source_amount": int(fact["amount"]),
                    "reason": "cross-credit source usage exceeds source amount"})
        return anomalies

    @router.get("/recalc/management-fee", dependencies=[Depends(finance_read)])
    def recalc_management_fee(management_contract_id: int = Query(...),
                              month: str = Query(...)):
        period = _check_date(month, "month").replace(day=1)
        with connect() as db:
            get(db, "management_contracts", management_contract_id)
            # As-of semantics (spec 6.2): roots are facts posted by the
            # requested month end; every related family is bounded by the
            # same month inside fee_root_view (M-17-R1).
            roots = db.execute(
                """SELECT * FROM management_fee_accruals WHERE tenant_id=?
                   AND management_contract_id=? AND period_month<=?
                   AND posted_month<=? AND accrual_kind='ORIGINAL'""",
                (TENANT_ID, management_contract_id, period, period),
            ).fetchall()
            root_views = []
            tot_a = tot_r = tot_w = tot_l = 0
            for root in roots:
                view = fee_root_view(db, root, period)
                root_views.append(view)
                tot_a += view["A_accrued"]
                tot_r += view["R_recovered"]
                tot_w += view["W_write_off"]
                tot_l += view["L_credits"]
            posted = db.execute(
                """SELECT COALESCE(SUM(accrued_amount),0) AS a
                   FROM management_fee_accruals WHERE tenant_id=?
                     AND management_contract_id=? AND posted_month=?""",
                (TENANT_ID, management_contract_id, period)).fetchone()
            ded_in_month = db.execute(
                """SELECT COALESCE(SUM(d.amount),0) AS r
                   FROM management_fee_deductions d
                   JOIN owner_settlements s ON s.tenant_id=d.tenant_id
                     AND s.id=d.settlement_id
                   WHERE d.tenant_id=? AND s.management_contract_id=?
                     AND s.settlement_month=? AND d.effective_status='EFFECTIVE'""",
                (TENANT_ID, management_contract_id, period)).fetchone()
            disp_in_month = db.execute(
                """SELECT COALESCE(SUM(x.amount),0) AS t
                   FROM management_fee_dispositions x
                   JOIN management_fee_accruals a ON a.tenant_id=x.tenant_id
                     AND a.id=x.root_accrual_id
                   WHERE x.tenant_id=? AND a.management_contract_id=?
                     AND x.accounting_month=?""",
                (TENANT_ID, management_contract_id, period)).fetchone()
            return {
                "management_contract_id": management_contract_id, "month": period,
                "A_accrued": tot_a, "R_recovered": tot_r, "W_write_off": tot_w,
                "L_credits": tot_l, "B_balance": tot_a - tot_r - tot_w + tot_l,
                "credits_open": tot_l,
                "roots": root_views,
                "source_usage_anomalies": source_usage_anomalies(
                    db, management_contract_id, period),
                "accounting_view": {
                    "accruals_posted_amount": int(posted["a"]),
                    "deductions_effective_amount": int(ded_in_month["r"]),
                    "dispositions_amount": int(disp_in_month["t"]),
                },
            }

    @router.get("/recalc/expense-liability", dependencies=[Depends(finance_read)])
    def recalc_expense_liability(liability_id: int = Query(...),
                                 as_of: str = Query(None)):
        as_of_date = (_check_date(as_of, "as_of").replace(day=1)
                      if as_of else None)
        with connect() as db:
            liability = get(db, "expense_liabilities", liability_id)
            quantities = expense_quantities(db, liability, as_of=as_of_date)
            return {"liability_id": liability_id, **quantities}

    app.include_router(router)
    return {
        "get": get, "insert": insert, "update": update, "write": write,
        "month_closed": month_closed,
    }
