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
                if values["status"] not in ("ACTIVE", "CLOSED"):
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
            if values["acquisition_reason"] not in ACQUISITION_REASONS:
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
            existing = db.execute(
                """SELECT * FROM ownership_shares WHERE tenant_id=? AND unit_id=?
                   AND valid_from < COALESCE(?, DATE '9999-12-31')
                   AND (valid_to IS NULL OR valid_to > ?)""",
                (TENANT_ID, unit_id, valid_to, valid_from),
            ).fetchall()
            for row in existing:
                contained = (row["valid_from"] >= valid_from
                             and (valid_to is None or
                                  (row["valid_to"] is not None and row["valid_to"] <= valid_to)))
                if not contained:
                    invalid("既存の持分期間と部分的に重なっています。期間境界を揃えてください")
            # M-07: historical share facts are never bare-deleted. A covered
            # row may only be (a) deleted when its whole period is still in
            # the future, or (b) truncated at the new start when it began
            # earlier and has no settled/closed facts; anything else must go
            # through a correction, not this PUT.
            today = date.today()
            for row in existing:
                if row["valid_from"] >= today:
                    db.execute("DELETE FROM ownership_shares WHERE tenant_id=? AND id=?",
                               (TENANT_ID, row["id"]))
                    continue
                settled = db.execute(
                    """SELECT COUNT(*) AS n FROM owner_settlements s
                       JOIN management_contract_units cu
                         ON cu.tenant_id=s.tenant_id AND cu.management_contract_id=s.management_contract_id
                       WHERE s.tenant_id=? AND cu.unit_id=? AND s.status='FINALIZED'
                         AND s.settlement_month >= ?
                         AND s.settlement_month < COALESCE(?, DATE '9999-12-31')""",
                    (TENANT_ID, unit_id, row["valid_from"].replace(day=1),
                     row["valid_to"]),
                ).fetchone()["n"]
                closed = db.execute(
                    """SELECT COUNT(*) AS n FROM month_closes WHERE status='CLOSED'
                       AND period >= ? AND period < COALESCE(?, DATE '9999-12-31')""",
                    (row["valid_from"].replace(day=1), row["valid_to"]),
                ).fetchone()["n"]
                if settled or closed:
                    invalid("確定済み精算または締め済み期間を含む持分は置換できません（更正手続きが必要です）")
                if row["valid_from"] < valid_from and (row["valid_to"] is None or row["valid_to"] > valid_from):
                    db.execute(
                        """UPDATE ownership_shares SET valid_to=?, updated_by=?,
                           updated_at=UTC_TIMESTAMP(6), version=version+1
                           WHERE tenant_id=? AND id=?""",
                        (valid_from, actor.user_id, TENANT_ID, row["id"]))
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
            # by registration order.
            representative = max(normalized, key=lambda item: item[1])[0]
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
        if account_type not in BANK_ACCOUNT_TYPES:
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
            raw = json.loads(raw)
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
            if values["account_type"] not in FUND_ACCOUNT_TYPES:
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
                if row["is_simulated"]:
                    invalid("模擬口座に実銀行情報は登録できません")
                merged = dict(row) | values
                validate_bank_fields(merged, required=True)
                check_identity_unique(db, merged, exclude_id=row_id)
            elif "bank_account_holder" in values:
                _check_str(values["bank_account_holder"], "bank_account_holder", 200)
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
            balance = db.execute(
                """SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
                       ELSE -amount END),0) AS balance FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?""",
                (TENANT_ID, row_id),
            ).fetchone()["balance"]
            if int(balance) != 0:
                blockers.append(f"残高が0ではありません（{int(balance)}円）")
            unallocated = db.execute(
                """SELECT COUNT(*) AS n FROM payments WHERE tenant_id=?
                   AND fund_account_id=? AND status='UNALLOCATED'""",
                (TENANT_ID, row_id),
            ).fetchone()["n"]
            if unallocated:
                blockers.append(f"未消込の入金が {unallocated} 件あります")
            open_obligations = db.execute(
                """SELECT COUNT(*) AS n FROM remittance_obligations o
                   JOIN remittance_destinations d
                     ON d.tenant_id=o.tenant_id AND d.id=o.payee_destination_id
                   WHERE o.tenant_id=? AND o.status IN ('OPEN','INSTRUCTED','UNKNOWN')
                     AND d.bank_account_number <=> ?""",
                (TENANT_ID, row["bank_account_number"]),
            ).fetchone()["n"] if row["bank_account_number"] else 0
            if open_obligations:
                blockers.append(f"未完の送金義務が {open_obligations} 件あります")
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
            if month_closed(db, posting_date):
                invalid("締め済み月には振替を記帳できません")
            group_id = "TR-" + hashlib.sha256(
                values["idempotency_key"].encode()).hexdigest()[:32]
            existing = db.execute(
                """SELECT id FROM fund_ledger_entries WHERE tenant_id=?
                   AND transaction_group_id=? ORDER BY id""",
                (TENANT_ID, group_id)).fetchall()
            if existing:
                return {"transaction_group_id": group_id,
                        "entry_ids": [row["id"] for row in existing],
                        "amount": amount, "idempotent_replay": True}
            contract_id = values.get("management_contract_id")
            fact_type, fact_id = None, None
            if source["account_type"] != target["account_type"]:
                # Cross-nature (M-10): executive + a verifiable business fact.
                if role_of(actor) != "executive":
                    raise HTTPException(403, "性質の異なる口座間の振替は役員の承認が必要です")
                ref = values.get("business_ref")
                match = re.fullmatch(r"(SETTLEMENT|DEDUCTION|ACCRUAL):([0-9]+)",
                                     ref if isinstance(ref, str) else "")
                if not match:
                    invalid("業務事実の参照（business_ref）は SETTLEMENT:<id> / DEDUCTION:<id> / ACCRUAL:<id> 形式で指定してください")
                fact_type, fact_id = match.group(1), int(match.group(2))
                if fact_type == "SETTLEMENT":
                    fact = get(db, "owner_settlements", fact_id)
                    if fact["status"] != "FINALIZED":
                        invalid("確定済み（FINALIZED）精算のみ業務事実にできます")
                    contract_id = fact["management_contract_id"]
                elif fact_type == "DEDUCTION":
                    fact = get(db, "management_fee_deductions", fact_id)
                    if fact["effective_status"] != "EFFECTIVE":
                        invalid("有効（EFFECTIVE）な管理費控除のみ業務事実にできます")
                    root = get(db, "management_fee_accruals", fact["root_accrual_id"])
                    contract_id = root["management_contract_id"]
                else:
                    fact = get(db, "management_fee_accruals", fact_id)
                    contract_id = fact["management_contract_id"]
                source_type, source_id = "business_fact", fact_id
            else:
                if not _is_int(contract_id):
                    invalid("同性質の振替では契約帰属（management_contract_id）が必要です")
                get(db, "management_contracts", contract_id)
                source_type, source_id = "fund_account", None
            category = values.get("fund_category") or FUND_CATEGORY_BY_TYPE[source["account_type"]]
            _check_str(category, "fund_category", 32)
            # Funds qualification: the source must actually hold the amount
            # in the same contract/category attribution (M-10).
            balance = db.execute(
                """SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
                       ELSE -amount END),0) AS balance FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?
                     AND management_contract_id <=> ? AND fund_category=?""",
                (TENANT_ID, source["id"], contract_id, category),
            ).fetchone()["balance"]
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
                    source_id=(fact_id if source_type == "business_fact"
                               else (target["id"] if direction == "OUT" else source["id"])),
                    reason=values["reason"] + (f" [{values['business_ref']}]"
                                               if fact_type else ""),
                ))
                entry_ids.append(entry_id)
            audit(db, actor.user_id, "g102.fund_accounts.transfer", "fund_accounts",
                  source["id"], f"{group_id}: {amount} -> {target['id']}")
            return {"transaction_group_id": group_id, "entry_ids": entry_ids,
                    "amount": amount}

        return write(operation)

    # ------------------------------------------------------------------
    # Amendments + terms versions (spec 3; M-01..M-04, M-19, M-20)
    # ------------------------------------------------------------------
    def snapshot_of(db, kind, row):
        return (rental._g102_terms_snapshot_contract(db, row)
                if kind == "management" else rental._g102_terms_snapshot_lease(row))

    def validate_change_fields(db, kind, row, change_type, changes):
        """Whitelist + reference/range validation for one amendment's delta.
        Runs at registration and again, inside the lock, at confirmation
        (M-03/M-04). Returns the normalized delta to apply to a snapshot."""
        if change_type not in CHANGE_TYPES[kind]:
            invalid("change_type が正しくありません")
        if not isinstance(changes, dict) or not changes:
            invalid("変更内容を指定してください")
        identity_fields = ({"owner_party_id", "principal_party_id", "payee_party_id",
                            "contract_code"}
                           if kind == "management" else
                           {"tenant_party_id", "guarantor_party_id", "unit_id",
                            "lease_code"})
        hit = identity_fields & changes.keys()
        if hit:
            invalid(f"変更で当事者・対象は変更できません（{', '.join(sorted(hit))}）。"
                    "新契約として締結してください")
        if "payee_destination_id" in changes and change_type != "DESTINATION":
            invalid("送金先の変更は DESTINATION 変更でのみ指定できます")
        delta = {}
        for key, value in changes.items():
            if key in ("fee_plan_version", "fee_plan_snapshot") and "fee_plan_id" in changes:
                continue  # derived from fee_plan_id below, never client-set
            if key == "fee_plan_id":
                if change_type != "FEE_TERMS":
                    invalid("プラン変更は FEE_TERMS 変更でのみ指定できます")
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
                if change_type not in ("SCHEDULE_TERMS", "RENT_TERMS", "OTHER"):
                    invalid("日付条件の変更は SCHEDULE_TERMS 変更で指定してください")
                delta[key] = _check_day(value, key)
            elif key in ("rent_amount", "common_fee_amount", "deposit_amount",
                         "key_money_amount"):
                if change_type not in ("RENT_TERMS", "FEE_TERMS"):
                    invalid("金額の変更は RENT_TERMS / FEE_TERMS 変更で指定してください")
                delta[key] = _check_money(value, key)
            elif key == "branch_id":
                if kind != "management" or change_type != "BRANCH":
                    invalid("営業所の変更は管理契約の BRANCH 変更で指定してください")
                if not _is_int(value):
                    invalid("branch_id が正しくありません")
                branch = get(db, "branches", value)
                if branch["status"] != "ACTIVE":
                    invalid("有効（ACTIVE）な店舗のみ指定できます")
                delta[key] = value
            elif key == "payee_destination_id":
                if not _is_int(value):
                    invalid("変更先の送金先バージョンを指定してください")
                destination = get(db, "remittance_destinations", value)
                if destination["status"] != "ACTIVE":
                    invalid("確定済み（ACTIVE）の送金先バージョンのみ指定できます")
                if kind == "management" and destination["payee_party_id"] != row["payee_party_id"]:
                    invalid("送金先は契約の送金先関係者のものを指定してください")
                delta[key] = value
            elif key in ("start_date", "scheduled_end_date", "end_date"):
                if change_type != "TERM":
                    invalid("期間の変更は TERM 変更で指定してください")
                delta[key] = _check_date(value, key).isoformat() if value else None
            elif key == "deposit_custodian":
                if change_type not in ("OTHER", "CONTACT_TERMS"):
                    invalid("deposit_custodian の変更種別が正しくありません")
                delta[key] = _check_str(value, key, 32)
            elif key == "proration_rule":
                if change_type not in ("RENT_TERMS", "OTHER"):
                    invalid("proration_rule の変更種別が正しくありません")
                delta[key] = _check_str(value, key, 32)
            elif key == "contact_note":
                if change_type != "CONTACT_TERMS":
                    invalid("連絡先メモは CONTACT_TERMS 変更で指定してください")
                delta[key] = _check_str(value, key, 200)
            elif key == "unit_ids":
                if kind != "management" or change_type != "UNITS":
                    invalid("対象部屋の変更は管理契約の UNITS 変更で指定してください")
                if not (isinstance(value, list) and value
                        and all(_is_int(v) for v in value)):
                    invalid("unit_ids が正しくありません")
                for unit_id in value:
                    get(db, "units", unit_id)
                delta[key] = list(value)
            else:
                invalid(f"変更できない項目です（{key}）")
        return delta

    def amendment_status_gate(kind, row, change_type, effective_date):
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
            amendment_status_gate(kind, row, values["change_type"], effective_date)
            if month_closed(db, effective_date):
                invalid("締め済み月の効力発生日は指定できません")
            delta = validate_change_fields(
                db, kind, row, values["change_type"], values["changes"])
            snapshot = snapshot_of(db, kind, row)
            after = dict(snapshot) | delta
            seq = db.execute(
                f"""SELECT COALESCE(MAX(amendment_seq),0) AS s FROM {amendment_table}
                    WHERE tenant_id=? AND contract_id=?""",
                (TENANT_ID, row_id),
            ).fetchone()["s"]
            amendment_id = insert(db, actor, amendment_table, dict(
                contract_id=row_id, amendment_seq=int(seq) + 1,
                change_type=values["change_type"],
                before_snapshot=json.dumps(snapshot, ensure_ascii=False),
                after_snapshot=json.dumps(after, ensure_ascii=False),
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
            amendment_status_gate(kind, row, amendment["change_type"], effective_date)
            if month_closed(db, effective_date):
                invalid("効力発生月が締め済みのため確定できません")
            siblings = db.execute(
                f"""SELECT * FROM {amendment_table} WHERE tenant_id=? AND contract_id=?
                    AND effective_date=? AND approval_status='PENDING'
                    ORDER BY amendment_seq FOR UPDATE""",
                (TENANT_ID, row["id"], effective_date),
            ).fetchall()
            # R3-01: pending same-day amendments are synthesized into ONE
            # confirmation and ONE new terms version.
            combined = {}
            for sibling in siblings:
                before = _load_json(sibling["before_snapshot"])
                after = _load_json(sibling["after_snapshot"])
                delta = {k: v for k, v in after.items() if before.get(k) != v}
                delta = validate_change_fields(
                    db, kind, row, sibling["change_type"], delta)
                for key, value in delta.items():
                    if key in combined and combined[key] != value:
                        conflict(f"同日の変更が競合しています（{key}）。内容を整理してから確定してください")
                    combined[key] = value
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
            base = same_day or next(
                (v for v in reversed(versions) if v["effective_from"] < effective_date),
                versions[0])
            base_snapshot = _load_json(base["terms_snapshot"])
            # Conflict vs the effective base: a field another confirmed
            # amendment already moved away from this amendment's `before`
            # value cannot be silently overwritten (M-02).
            own_before = _load_json(amendment["before_snapshot"])
            # When a version already exists AT the effective date, this
            # confirmation is a same-day replacement (R3-01): the new
            # version supersedes it, so the M-02 stale-base conflict check
            # does not apply. It applies only when the base is an earlier
            # version whose fields moved after this amendment registered.
            if same_day is None:
                for key, value in combined.items():
                    if (base_snapshot.get(key) != own_before.get(key)
                            and base_snapshot.get(key) != value):
                        conflict(f"項目 {key} は他の確定済み変更と競合しています。再登録してください")
            merged = dict(base_snapshot) | combined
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
            chain = db.execute(
                f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                    AND version_status<>'SUPERSEDED' AND effective_from<=?
                    ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
                (TENANT_ID, row["id"], today)).fetchone()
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
            "evidence_file_id", "effective_from", "external_ref",
        ), required=("payee_party_id", "bank_code", "branch_code",
                     "bank_account_type", "bank_account_number",
                     "bank_account_holder", "effective_from"))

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
            for other in actives:
                if other["effective_from"] > row["effective_from"]:
                    conflict("より新しい有効な送金先が既にあります。発効日を確認してください")
                update(db, actor, "remittance_destinations", other,
                       {"status": "RETIRED"})
            update(db, actor, "remittance_destinations", row,
                   {"status": "ACTIVE", "confirmed_by": actor.user_id})
            audit(db, actor.user_id, "g102.destinations.confirm",
                  "remittance_destinations", row_id, "ACTIVE")
            return mask_destination(get(db, "remittance_destinations", row_id))

        return write(operation)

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
            if values["migration_kind"] not in MIGRATION_KINDS:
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
            if role not in {"ROOT", "CORRECTION"}:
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
                for key in ("source_system", "source_namespace", "object_category"):
                    if root[key] != values[key]:
                        invalid("訂正明細の来源帰属は ROOT と一致しなければなりません")
            target_type = values.get("target_entity_type")
            target_id = values.get("target_entity_id")
            if (target_type is None) != (target_id is None):
                invalid("target_entity_type と target_entity_id は対で指定してください")
            if target_type is not None:
                if target_type not in TARGET_TABLES:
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
                for item in items:
                    if item["object_category"] == "UNRESOLVED":
                        continue
                    if not target_exists(db, item):
                        update(db, actor, "migration_batch_items", item,
                               {"result": "FAILED",
                                "failure_reason": "落位先が計上時に確認できません"})
                        invalid(f"明細 {item['id']} の落位先が確認できないため計上を中止しました")
                for item in items:
                    if item["object_category"] == "UNRESOLVED":
                        continue
                    update(db, actor, "migration_batch_items", item,
                           {"result": "POSTED", "posted_amount": item["source_amount"]})
                update(db, actor, "migration_batches", batch,
                       {"status": "POSTED", "posted_by": actor.user_id})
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
                    if int(totals["amount"]) != source_sum:
                        invalid("control_totals.amount と明細合計が一致しません")
                missing = [i["id"] for i in items if not target_exists(db, i)]
                if missing:
                    invalid(f"照合時点で落位先が確認できない明細があります（id: {missing}）")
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
                # M-14: a batch reversal is only real when every posted
                # item's target fact carries correction evidence. Without
                # per-item evidence files the formal reversal stays closed.
                evidence = payload.get("correction_evidence")
                if not isinstance(evidence, dict):
                    invalid("正式な整批取消には明細ごとの更正証拠（correction_evidence）が必要です")
                for item in items:
                    file_id = evidence.get(str(item["id"])) or evidence.get(item["id"])
                    if not _is_int(file_id):
                        invalid(f"明細 {item['id']} の更正証拠が不足しています")
                    evidence_file = get(db, "stored_files", file_id)
                    if evidence_file["status"] != "ACTIVE":
                        invalid("更正証拠ファイルが有効ではありません")
                for item in items:
                    seq = db.execute(
                        """SELECT COALESCE(MAX(correction_seq),0) AS s
                           FROM migration_batch_items WHERE tenant_id=?
                           AND root_item_id=?""",
                        (TENANT_ID, item["id"])).fetchone()["s"]
                    correction_id = insert(db, actor, "migration_batch_items", dict(
                        batch_id=batch_id, source_system=item["source_system"],
                        source_namespace=item["source_namespace"],
                        source_record_key=item["source_record_key"],
                        source_identity_key=item["source_identity_key"],
                        object_category=item["object_category"],
                        source_payload_hash=item["source_payload_hash"],
                        target_entity_type=item["target_entity_type"],
                        target_entity_id=item["target_entity_id"],
                        source_amount=-int(item["source_amount"]),
                        posted_amount=-int(item["posted_amount"] or 0),
                        result="POSTED", item_role="CORRECTION",
                        root_item_id=item["id"], correction_seq=int(seq) + 1,
                    ))
                    update(db, actor, "migration_batch_items", item,
                           {"result": "REVERSED", "correction_item_id": correction_id})
                update(db, actor, "migration_batches", batch,
                       {"status": "REVERSED", "reversed_by": actor.user_id,
                        "reversal_approval_ref": approval_ref})
            else:
                conflict(f"現在の状態（{status}）では {action} はできません")
            audit(db, actor.user_id, "g102.migration.transition",
                  "migration_batches", batch_id, f"{status} -> {action}")
            return get(db, "migration_batches", batch_id)

        return write(operation)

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
            candidate = Path(root) / storage_key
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

    def link_target_is_confirmed(db, entity_type, entity_id):
        """A link is locked when its target is a confirmed business fact,
        judged from the fact itself, never from a client label (M-32)."""
        if entity_type == "MIGRATION_BATCH":
            row = get(db, "migration_batches", entity_id)
            return row["status"] in ("POSTED", "RECONCILED", "REVERSED")
        if entity_type == "MANAGEMENT_CONTRACT":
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
            return True
        if entity_type == "WORK_ORDER":
            row = get(db, "work_orders", entity_id)
            return row.get("cost_confirmed_at") is not None
        return False

    @router.post("/files/{file_id}/links", status_code=201)
    def link_file(file_id: int, payload: dict, actor=Depends(finance_read)):
        values = body_of(payload, ("entity_type", "entity_id", "link_role",
                                   "visibility_class"),
                         required=("entity_type", "entity_id", "link_role"))

        def operation(db):
            stored = get(db, "stored_files", file_id)
            if stored["status"] != "ACTIVE":
                invalid("有効なファイルのみ紐付けできます")
            table = FILE_ENTITY_TABLES.get(values["entity_type"])
            if table is None:
                invalid("entity_type が登録されていません")
            if values["link_role"] not in LINK_ROLES:
                invalid("link_role が正しくありません")
            visibility = values.get("visibility_class") or "INTERNAL"
            if visibility not in VISIBILITY_CLASSES:
                invalid("visibility_class が正しくありません")
            if not _is_int(values["entity_id"]):
                invalid("entity_id が正しくありません")
            if not table_exists(db, table):
                invalid("対象エンティティのテーブルが未実装です")
            get(db, table, values["entity_id"])
            row_id = insert(db, actor, "file_links", dict(
                values, file_id=file_id, linked_by=actor.user_id,
                visibility_class=visibility,
            ))
            audit(db, actor.user_id, "g102.files.link", "file_links", row_id,
                  f"{values['entity_type']}:{values['entity_id']}")
            return get(db, "file_links", row_id)

        return write(operation)

    @router.delete("/file-links/{link_id}")
    def unlink_file(link_id: int, actor=Depends(finance_read)):
        def operation(db):
            row = get(db, "file_links", link_id, lock=True)
            if link_target_is_confirmed(db, row["entity_type"], row["entity_id"]):
                invalid("確定事実に紐づくリンクは解除できません")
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
            if entity_type not in FILE_ENTITY_TABLES:
                invalid("entity_type が登録されていません")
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

    # ------------------------------------------------------------------
    # Contract-month dispositions (spec 10.3; M-16 shared evidence,
    # recomputed inside the confirmation transaction)
    # ------------------------------------------------------------------
    def disposition_evidence(db, contract_id, period):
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
        expense = db.execute(
            """SELECT COALESCE(SUM(li.amount),0) AS total FROM expense_liabilities li
               JOIN expense_items ei ON ei.tenant_id=li.tenant_id AND ei.id=li.expense_item_id
               WHERE li.tenant_id=? AND ei.management_contract_id=? AND ei.status='CONFIRMED'""",
            (TENANT_ID, contract_id),
        ).fetchone()
        corrections = db.execute(
            """SELECT COUNT(*) AS n FROM management_fee_accruals
               WHERE tenant_id=? AND management_contract_id=?
                 AND accrual_kind IN ('REVERSAL','DIFFERENCE') AND approved_by IS NULL""",
            (TENANT_ID, contract_id),
        ).fetchone()
        return {
            "rent_charges_count": int(charges["n"]),
            "rent_charges_amount": int(charges["amount"]),
            "settlements_count": int(settlements["n"]),
            "fee_accruals_origin_count": int(accruals_origin["n"]),
            "fee_accruals_posted_count": int(accruals_posted["n"]),
            "active_reservations_count": int(reservations["n"]),
            "active_reservations_amount": int(reservations["amount"]),
            "open_obligations_count": int(obligations["n"]),
            "unallocated_payments_count": int(unallocated["n"]),
            "unallocated_payments_amount": int(unallocated["amount"]),
            "confirmed_expense_liabilities_amount": int(expense["total"]),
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
    def credit_open_amount(db, credit):
        """L_credit for one credit row, recomputed from movements (R3-03):
        effective obligation = amount - reductions; settled_net from
        OFFSET/REPAYMENT movements net of their reversals."""
        movements = db.execute(
            """SELECT * FROM management_fee_credit_movements
               WHERE tenant_id=? AND credit_id=?""",
            (TENANT_ID, credit["id"])).fetchall()
        if not movements:
            return max(0, int(credit["amount"]) - int(credit["settled_amount"]))
        settled = sum(int(m["amount"]) for m in movements
                      if m["movement_type"] in ("OFFSET", "REPAYMENT"))
        settled += sum(int(m["amount"]) for m in movements
                       if m["movement_type"] == "REVERSAL"
                       and m["source_kind"] == "MOVEMENT")
        reduction = -sum(int(m["amount"]) for m in movements
                         if m["movement_type"] == "REVERSAL"
                         and m["source_kind"] == "ACCRUAL_CORRECTION")
        return max(0, int(credit["amount"]) - reduction - settled)

    @router.get("/recalc/management-fee", dependencies=[Depends(finance_read)])
    def recalc_management_fee(management_contract_id: int = Query(...),
                              month: str = Query(...)):
        period = _check_date(month, "month").replace(day=1)
        with connect() as db:
            get(db, "management_contracts", management_contract_id)
            # As-of semantics (spec 6.2): the roots view is the cumulative
            # per-root balance at the requested month end, so roots and
            # their recovery facts are bounded by the requested month.
            roots = db.execute(
                """SELECT * FROM management_fee_accruals WHERE tenant_id=?
                   AND management_contract_id=? AND period_month<=?
                   AND accrual_kind='ORIGINAL'""",
                (TENANT_ID, management_contract_id, period),
            ).fetchall()
            root_views = []
            tot_a = tot_r = tot_w = tot_l = 0
            for root in roots:
                family = db.execute(
                    """SELECT COALESCE(SUM(accrued_amount),0) AS a
                       FROM management_fee_accruals WHERE tenant_id=?
                         AND (id=? OR original_accrual_id=?)""",
                    (TENANT_ID, root["id"], root["id"])).fetchone()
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
                       AND root_accrual_id=?""",
                    (TENANT_ID, root["id"])).fetchall()
                settled_net = 0
                open_l = 0
                for credit in credits:
                    movements = db.execute(
                        """SELECT * FROM management_fee_credit_movements
                           WHERE tenant_id=? AND credit_id=?""",
                        (TENANT_ID, credit["id"])).fetchall()
                    if movements:
                        settled_net += sum(
                            int(m["amount"]) for m in movements
                            if m["movement_type"] in ("OFFSET", "REPAYMENT"))
                        settled_net += sum(
                            int(m["amount"]) for m in movements
                            if m["movement_type"] == "REVERSAL"
                            and m["source_kind"] == "MOVEMENT")
                    else:
                        settled_net += int(credit["settled_amount"])
                    open_l += credit_open_amount(db, credit)
                # Spec 6.2: R = effective deductions + external recoveries
                # - settlements of over-recovery credits (signed net).
                r_net = int(deductions["r"]) + ext - settled_net
                a = int(family["a"])
                b = a - r_net - write_off + open_l
                root_views.append({
                    "root_accrual_id": root["id"], "A_accrued": a,
                    "R_recovered": r_net, "W_write_off": write_off,
                    "L_credits": open_l, "B_balance": b,
                })
                tot_a += a
                tot_r += r_net
                tot_w += write_off
                tot_l += open_l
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
                "accounting_view": {
                    "accruals_posted_amount": int(posted["a"]),
                    "deductions_effective_amount": int(ded_in_month["r"]),
                    "dispositions_amount": int(disp_in_month["t"]),
                },
            }

    @router.get("/recalc/expense-liability", dependencies=[Depends(finance_read)])
    def recalc_expense_liability(liability_id: int = Query(...)):
        with connect() as db:
            liability = get(db, "expense_liabilities", liability_id)
            confirmed = int(liability["amount"])
            payments = db.execute(
                """SELECT * FROM expense_payments WHERE tenant_id=?
                   AND liability_id=?""",
                (TENANT_ID, liability_id)).fetchall()

            def payment_net(row):
                if row["entry_kind"] == "OPENING_TAKEN_OVER":
                    base = int(row["historical_paid_amount"] or 0)
                else:
                    base = int(row["paid_amount"])
                return -base if row["reversal_of_id"] is not None else base

            # F: effective fulfilment = ACTUAL payment facts net of their
            # reversals; OPENING rows count at historical_paid_amount.
            fulfilled = sum(payment_net(r) for r in payments)
            # P: advance principal = COMPANY_FUNDS ACTUAL net + OPENING
            # opening_receivable_amount (the taken-over balance itself).
            principal = sum(
                payment_net(r) for r in payments
                if r["payer_fund_source"] == "COMPANY_FUNDS"
                and r["entry_kind"] == "ACTUAL")
            principal += sum(
                int(r["opening_receivable_amount"] or 0) for r in payments
                if r["entry_kind"] == "OPENING_TAKEN_OVER")
            fulfillments = db.execute(
                """SELECT * FROM liability_fulfillments WHERE tenant_id=?
                   AND liability_id=?""",
                (TENANT_ID, liability_id)).fetchall()
            recovered = sum(int(f["amount"]) for f in fulfillments
                            if f["fulfillment_type"] == "ADVANCE_RECOVERY")
            recovered += sum(int(f["matched_amount"] or 0) for f in fulfillments
                             if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED")
            recovered += sum(int(f["amount"]) for f in fulfillments
                             if f["fulfillment_type"] == "REVERSAL")
            wt = sum(int(f["pending_amount"] or 0) for f in fulfillments
                     if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED")
            reservations = db.execute(
                """SELECT * FROM expense_reservations WHERE tenant_id=?
                   AND liability_id=?""",
                (TENANT_ID, liability_id)).fetchall()
            reserved_q = 0
            for reservation in reservations:
                movements = db.execute(
                    """SELECT COALESCE(SUM(amount),0) AS m
                       FROM expense_reservation_movements WHERE tenant_id=?
                         AND reservation_id=?""",
                    (TENANT_ID, reservation["id"])).fetchone()
                reserved_q += int(reservation["reserved_amount"]) - int(movements["m"])
            # T: per refund-withdrawal row, quota minus what re-payments
            # consumed from that row.
            t_balance = 0
            for row in payments:
                if row["t_quota_amount"] is not None:
                    consumed = sum(int(r["t_consumed_amount"] or 0) for r in payments
                                   if r["withdrawal_refund_id"] == row["id"])
                    t_balance += int(row["t_quota_amount"]) - consumed
            wt -= sum(int(r["t_consumed_amount"] or 0) for r in payments
                      if r["withdrawal_refund_id"] is not None)
            advances = db.execute(
                """SELECT * FROM advance_refund_obligations WHERE tenant_id=?
                   AND liability_id=? AND status IN ('OPEN','PARTIALLY_SETTLED')""",
                (TENANT_ID, liability_id)).fetchall()
            advance_open = sum(int(r["amount"]) - int(r["settled_amount"])
                               for r in advances)
            unfulfilled = confirmed - fulfilled
            n_value = unfulfilled - reserved_q
            n_new = n_value - wt - t_balance
            return {
                "liability_id": liability_id,
                "C_confirmed": confirmed, "F_fulfilled": fulfilled,
                "U_unfulfilled": unfulfilled, "Q_reserved": reserved_q,
                "N_remaining": n_value, "Wt_pending": wt, "T_balance": t_balance,
                "N_new": n_new, "N_new_anomaly": n_new < 0,
                "P_principal": principal, "R_recovered_advance": recovered,
                "L_advance_open": advance_open,
                "D_advance": principal - recovered + advance_open + t_balance,
            }

    app.include_router(router)
    return {
        "get": get, "insert": insert, "update": update, "write": write,
        "month_closed": month_closed,
    }
