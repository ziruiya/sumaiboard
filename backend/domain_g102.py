"""G1-02 frozen domain model services (spec sumaiboard-g1-02 V1.0).

Service layer for the G1-02 tables: branches, ownership shares, fund
accounts, contract/lease amendments + terms versions, remittance
destinations, migration batches, stored files/links, contract-month
dispositions, and the read-only recalculation endpoints for the
management-fee and expense families. Fund posting engines (settlement
fee deduction, expense payment execution, remittance execution) are
G1-03 scope; this module never posts settlement/expense/remittance
facts beyond manual fund-account transfers.
"""

import hashlib
import json
import re
import uuid
from datetime import date, datetime
from fractions import Fraction

from fastapi import APIRouter, Depends, HTTPException, Query
from pymysql.err import IntegrityError, OperationalError

from backend import rental
from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g102")

# Normalized role map (identical to main.ACCOUNT_ROLES).
NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}
STAFF_ROLES = {"executive", "hq_finance", "manager", "advisor", "hr"}

BANK_CODE_RE = re.compile(r"^\d{4}$")
BRANCH_CODE_RE = re.compile(r"^\d{3}$")
ACCOUNT_NUMBER_RE = re.compile(r"^\d{7}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BANK_ACCOUNT_TYPES = {"ORDINARY", "CURRENT", "SAVINGS"}
FUND_ACCOUNT_TYPES = {"OWNER_FUNDS", "COMPANY_FUNDS"}
FUND_CATEGORY_BY_TYPE = {"OWNER_FUNDS": "UNALLOCATED", "COMPANY_FUNDS": "COMPANY_FUNDS"}

# Spec 12.1 file-link entity registry (exactly ten values).
FILE_ENTITY_TABLES = {
    "management_contract": "management_contracts",
    "lease": "leases",
    "settlement": "owner_settlements",
    "expense_item": "expense_items",
    "deposit": "deposits",
    "guarantee_contract": "guarantee_contracts",
    "subrogation_claim": "subrogation_claims",
    "remittance_attempt": "remittance_attempts",
    "bank_evidence": "bank_evidences",
    "migration_batch": "migration_batches",
}


def invalid(message):
    raise HTTPException(422, message)


def conflict(message):
    raise HTTPException(409, message)


def register_g102_routes(app, connect, require_actor, audit):
    def role_of(actor):
        return NORMALIZED_ROLES.get(actor.account_role, actor.account_role)

    def require_roles(*roles):
        def dependency(actor=Depends(require_actor)):
            if role_of(actor) not in roles:
                raise HTTPException(403, "この操作を行う権限がありません")
            return actor

        return dependency

    staff = require_roles(*STAFF_ROLES)
    executive = require_roles("executive")
    finance = require_roles("hq_finance", "executive")
    manager = require_roles("manager", "executive")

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
        unknown = payload.keys() - set(allowed)
        if unknown:
            invalid(f"指定・変更できない項目です（{', '.join(sorted(unknown))}）")
        missing = [key for key in required if payload.get(key) is None]
        if missing:
            invalid(f"必須項目を入力してください（{', '.join(missing)}）")
        return {key: payload[key] for key in allowed if key in payload}

    def month_closed(db, day):
        rows = db.execute(
            "SELECT status FROM month_closes WHERE period=?", (day.replace(day=1),),
        ).fetchall()
        return any(row["status"] == "CLOSED" for row in rows)

    # ------------------------------------------------------------------
    # Branches (spec 2.1)
    # ------------------------------------------------------------------
    @router.get("/branches", dependencies=[Depends(staff)])
    def list_branches():
        with connect() as db:
            return db.execute(
                "SELECT * FROM branches WHERE tenant_id=? ORDER BY id", (TENANT_ID,),
            ).fetchall()

    @router.post("/branches", status_code=201)
    def create_branch(payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("branch_code", "branch_name", "address", "phone"),
                         required=("branch_code", "branch_name"))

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
            if values.get("status") == "INACTIVE" and row["branch_code"] == "MAIN":
                invalid("本店（MAIN）は無効化できません")
            update(db, actor, "branches", row, values)
            audit(db, actor.user_id, "g102.branches.update", "branches", row_id,
                  json.dumps(values, ensure_ascii=False, default=str))
            return get(db, "branches", row_id)

        return write(operation)

    # ------------------------------------------------------------------
    # Ownership shares (spec 4.1/4.2)
    # ------------------------------------------------------------------
    @router.get("/units/{unit_id}/shares", dependencies=[Depends(staff)])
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
            if not (isinstance(values["acquisition_reason"], str)
                    and 0 < len(values["acquisition_reason"]) <= 32):
                invalid("取得事由（acquisition_reason）が正しくありません")
            try:
                valid_from = date.fromisoformat(values["valid_from"])
                valid_to = (date.fromisoformat(values["valid_to"])
                            if values.get("valid_to") else None)
            except (TypeError, ValueError):
                invalid("有効期間の日付が正しくありません")
            if valid_to is not None and valid_to <= valid_from:
                invalid("終了日は開始日より後にしてください")
            shares = values["shares"]
            if not isinstance(shares, list) or not shares:
                invalid("持分を1件以上指定してください")
            total = Fraction(0)
            seen = set()
            for share in shares:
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
                total += Fraction(numerator, denominator)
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
            for row in existing:
                db.execute("DELETE FROM ownership_shares WHERE tenant_id=? AND id=?",
                           (TENANT_ID, row["id"]))
            for share in shares:
                insert(db, actor, "ownership_shares", dict(
                    unit_id=unit_id, party_id=share["party_id"],
                    share_numerator=share["numerator"],
                    share_denominator=share["denominator"],
                    valid_from=valid_from, valid_to=valid_to,
                    acquisition_reason=values["acquisition_reason"],
                ))
            if unit["share_mode"] != "EXPLICIT":
                update(db, actor, "units", unit, {"share_mode": "EXPLICIT"})
            # Spec 4.3 gate: the new set must not create a shared period
            # overlapping an ACTIVE management contract in G1.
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
                  f"{valid_from}..{valid_to}: {len(shares)} holders")
            return {"unit_id": unit_id, "valid_from": valid_from, "valid_to": valid_to,
                    "shares": shares}

        return write(operation)

    # ------------------------------------------------------------------
    # Fund accounts (spec 5)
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
        if not (isinstance(bank_code, str) and BANK_CODE_RE.match(bank_code)):
            invalid("銀行コードは数字4桁で入力してください")
        if not (isinstance(branch_code, str) and BRANCH_CODE_RE.match(branch_code)):
            invalid("支店コードは数字3桁で入力してください")
        if account_type not in BANK_ACCOUNT_TYPES:
            invalid("預金種別が正しくありません")
        if not (isinstance(number, str) and ACCOUNT_NUMBER_RE.match(number)):
            invalid("口座番号は数字7桁で入力してください")
        if not (isinstance(holder, str) and holder.strip()):
            invalid("口座名義を入力してください")

    def bank_identity(values):
        return "|".join(str(values.get(key) or "") for key in
                        ("bank_code", "branch_code", "bank_account_type",
                         "bank_account_number"))

    def mask_account(row):
        row = dict(row)
        number = row.get("bank_account_number")
        if number:
            row["bank_account_number"] = "****" + number[-3:]
        if isinstance(row.get("capabilities"), (str, bytes)):
            row["capabilities"] = json.loads(row["capabilities"])
        for key in ("is_simulated", "is_default_collect", "is_default_payout"):
            if key in row:
                row[key] = bool(row[key])
        return row

    @router.get("/fund-accounts", dependencies=[Depends(staff)])
    def list_fund_accounts():
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM fund_accounts WHERE tenant_id=? ORDER BY id", (TENANT_ID,),
            ).fetchall()
            return [mask_account(row) for row in rows]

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
            bank_keys = ("bank_code", "branch_code", "bank_account_type",
                         "bank_account_number", "bank_account_holder")
            if values["is_simulated"]:
                # Spec 5.2: simulated accounts never carry real bank fields.
                if any(values.get(key) is not None for key in bank_keys):
                    invalid("模擬口座に実銀行情報は登録できません")
                for key in bank_keys:
                    values[key] = None
            else:
                validate_bank_fields(values, required=True)
                identity = bank_identity(values)
                duplicates = db.execute(
                    """SELECT id, status FROM fund_accounts WHERE tenant_id=?
                       AND bank_code=? AND branch_code=? AND bank_account_type=?
                       AND bank_account_number=?""",
                    (TENANT_ID, values["bank_code"], values["branch_code"],
                     values["bank_account_type"], values["bank_account_number"]),
                ).fetchall()
                warning = None
                for duplicate in duplicates:
                    if duplicate["status"] != "CLOSED":
                        conflict("同じ銀行口座が既に登録されています")
                    warning = "閉鎖済み口座と同一の銀行口座です"
            capabilities = values.get("capabilities") or []
            if not (isinstance(capabilities, list)
                    and all(isinstance(code, str) for code in capabilities)):
                invalid("capabilities の形式が正しくありません")
            values["capabilities"] = json.dumps(capabilities)
            values["is_default_collect"] = bool(values.get("is_default_collect"))
            values["is_default_payout"] = bool(values.get("is_default_payout"))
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
            values = body_of(payload, (
                "account_name", "capabilities", "is_default_collect",
                "is_default_payout", "bank_code", "branch_code",
                "bank_account_type", "bank_account_number", "bank_account_holder",
            ))
            identity_keys = ("bank_code", "branch_code", "bank_account_type",
                             "bank_account_number", "bank_account_holder")
            changed_identity = {key: values[key] for key in identity_keys
                                if key in values and values[key] != row[key]}
            if changed_identity:
                # Spec 5.2: identity fields freeze once ledger entries exist.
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
            if "capabilities" in values:
                capabilities = values["capabilities"]
                if not (isinstance(capabilities, list)
                        and all(isinstance(code, str) for code in capabilities)):
                    invalid("capabilities の形式が正しくありません")
                values["capabilities"] = json.dumps(capabilities)
            for key in ("is_default_collect", "is_default_payout"):
                if key in values:
                    values[key] = bool(values[key])
            update(db, actor, "fund_accounts", row, values)
            audit(db, actor.user_id, "g102.fund_accounts.update", "fund_accounts",
                  row_id, json.dumps(values, ensure_ascii=False, default=str))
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
            if row["is_default_collect"] or row["is_default_payout"]:
                invalid("デフォルト口座は先にデフォルト指定を解除してください")
            balance = db.execute(
                """SELECT COALESCE(SUM(CASE direction WHEN 'IN' THEN amount
                       ELSE -amount END),0) AS balance FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?""",
                (TENANT_ID, row_id),
            ).fetchone()["balance"]
            if int(balance) != 0:
                conflict("残高のある口座は閉鎖できません")
            update(db, actor, "fund_accounts", row, {"status": "CLOSED"})
            audit(db, actor.user_id, "g102.fund_accounts.close", "fund_accounts",
                  row_id, row["account_code"])
            return mask_account(get(db, "fund_accounts", row_id))

        return write(operation)

    @router.post("/fund-accounts/transfers", status_code=201)
    def manual_transfer(payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "from_account_id", "to_account_id", "amount", "posting_date",
            "reason", "business_ref",
        ), required=("from_account_id", "to_account_id", "amount", "posting_date",
                     "reason"))

        def operation(db):
            source = get(db, "fund_accounts", values["from_account_id"], lock=True)
            target = get(db, "fund_accounts", values["to_account_id"], lock=True)
            amount = values["amount"]
            if type(amount) is not int or amount <= 0:
                invalid("金額は正の整数で指定してください")
            if source["id"] == target["id"]:
                invalid("振替元と振替先が同じです")
            if source["status"] != "ACTIVE" or target["status"] != "ACTIVE":
                invalid("有効な口座間でのみ振替できます")
            try:
                posting_date = date.fromisoformat(values["posting_date"])
            except (TypeError, ValueError):
                invalid("計上日が正しくありません")
            if source["account_type"] != target["account_type"]:
                # Spec 5: cross-nature transfers need executive approval
                # evidence and a business-fact reference.
                if role_of(actor) != "executive":
                    raise HTTPException(403, "性質の異なる口座間の振替は役員の承認が必要です")
                if not (isinstance(values.get("business_ref"), str)
                        and values["business_ref"].strip()):
                    invalid("業務事実の参照（business_ref）が必要です")
            group_id = f"TR-{uuid.uuid4().hex}"
            month = posting_date.replace(day=1)
            entry_ids = []
            for account, direction in ((source, "OUT"), (target, "IN")):
                entry_id = insert(db, actor, "fund_ledger_entries", dict(
                    entry_code=f"LE-{uuid.uuid4().hex}", transaction_group_id=group_id,
                    fund_account_id=account["id"], management_contract_id=None,
                    fund_category=FUND_CATEGORY_BY_TYPE[account["account_type"]],
                    entry_type="MANUAL_TRANSFER", direction=direction, amount=amount,
                    posting_date=posting_date, accounting_month=month,
                    source_type="fund_account",
                    source_id=target["id"] if direction == "OUT" else source["id"],
                    reason=values["reason"],
                ))
                entry_ids.append(entry_id)
            audit(db, actor.user_id, "g102.fund_accounts.transfer", "fund_accounts",
                  source["id"], f"{group_id}: {amount} -> {target['id']}")
            return {"transaction_group_id": group_id, "entry_ids": entry_ids,
                    "amount": amount}

        return write(operation)

    # ------------------------------------------------------------------
    # Amendments + terms versions (spec 3)
    # ------------------------------------------------------------------
    def create_amendment(kind, row_id, payload, actor):
        table = "management_contracts" if kind == "management" else "leases"
        amendment_table = ("management_contract_amendments" if kind == "management"
                           else "lease_amendments")
        values = body_of(payload, ("change_type", "changes", "reason", "effective_date"),
                         required=("change_type", "changes", "reason", "effective_date"))

        def operation(db):
            row = get(db, table, row_id, lock=True)
            changes = values["changes"]
            if not isinstance(changes, dict) or not changes:
                invalid("変更内容を指定してください")
            # M-03 hard rule: an amendment never changes the owner/principal
            # (management) or the lessee (lease); that is a new contract.
            forbidden = ({"owner_party_id", "principal_party_id"}
                         if kind == "management" else {"tenant_party_id"})
            hit = forbidden & changes.keys()
            if hit:
                invalid(f"変更で所有者・本人・借主は変更できません（{', '.join(sorted(hit))}）。"
                        "新契約として締結してください")
            try:
                effective_date = date.fromisoformat(values["effective_date"])
            except (TypeError, ValueError):
                invalid("効力発生日が正しくありません")
            if month_closed(db, effective_date):
                invalid("締め済み月の効力発生日は指定できません")
            if values["change_type"] == "DESTINATION":
                destination_id = changes.get("payee_destination_id")
                if type(destination_id) is not int:
                    invalid("変更先の送金先バージョンを指定してください")
                destination = get(db, "remittance_destinations", destination_id)
                if destination["status"] != "ACTIVE":
                    invalid("確定済み（ACTIVE）の送金先バージョンのみ指定できます")
                if kind == "management" and destination["payee_party_id"] != row["payee_party_id"]:
                    invalid("送金先は契約の送金先関係者のものを指定してください")
            snapshot = (rental._g102_terms_snapshot_contract(db, row)
                        if kind == "management" else rental._g102_terms_snapshot_lease(row))
            after = dict(snapshot)
            for key, value in changes.items():
                after[key] = value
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

    def confirm_amendment(kind, amendment_id, actor):
        table = "management_contracts" if kind == "management" else "leases"
        amendment_table = ("management_contract_amendments" if kind == "management"
                           else "lease_amendments")
        version_table = ("contract_terms_versions" if kind == "management"
                         else "lease_terms_versions")

        def operation(db):
            amendment = get(db, amendment_table, amendment_id, lock=True)
            if amendment["approval_status"] != "PENDING":
                conflict("承認待ちの変更のみ確定できます")
            if amendment["created_by"] == actor.user_id:
                invalid("作成者と同じユーザーは確定できません")
            row = get(db, table, amendment["contract_id"], lock=True)
            after_snapshot = amendment["after_snapshot"]
            if isinstance(after_snapshot, (str, bytes)):
                after_snapshot = json.loads(after_snapshot)
            before_snapshot = amendment["before_snapshot"]
            if isinstance(before_snapshot, (str, bytes)):
                before_snapshot = json.loads(before_snapshot)
            changes = {key: value for key, value in after_snapshot.items()
                       if before_snapshot.get(key) != value}
            current_version = db.execute(
                f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                    ORDER BY terms_version DESC LIMIT 1""",
                (TENANT_ID, row["id"]),
            ).fetchone()
            if current_version is None:
                rental.g102_ensure_terms_v1(
                    db, kind, row, actor_id=actor.user_id)
                current_version = db.execute(
                    f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                        ORDER BY terms_version DESC LIMIT 1""",
                    (TENANT_ID, row["id"]),
                ).fetchone()
            snapshot = current_version["terms_snapshot"]
            if isinstance(snapshot, (str, bytes)):
                snapshot = json.loads(snapshot)
            # R3-01: an amendment whose effective date equals an existing
            # version's synthesizes into that date (superseding it); an
            # earlier effective date inserts a new version in the chain.
            same_day = db.execute(
                f"""SELECT * FROM {version_table} WHERE tenant_id=? AND contract_id=?
                    AND effective_from=? AND id<>? ORDER BY terms_version DESC LIMIT 1""",
                (TENANT_ID, row["id"], amendment["effective_date"], current_version["id"]),
            ).fetchone()
            merged = dict(after_snapshot)
            new_version_number = current_version["terms_version"] + 1
            supersedes_id = (same_day or current_version)["id"]
            new_version_id = insert(db, actor, version_table, dict(
                contract_id=row["id"], terms_version=new_version_number,
                terms_snapshot=json.dumps(merged, ensure_ascii=False),
                effective_from=amendment["effective_date"],
                source_amendment_id=amendment_id,
                supersedes_version_id=supersedes_id, source="AMENDMENT",
            ))
            if same_day:
                update(db, actor, version_table, same_day,
                       {"version_status": "SUPERSEDED"})
            update(db, actor, amendment_table, amendment,
                   {"approval_status": "APPROVED", "confirmed_by": actor.user_id})
            mirror = {}
            if kind == "management":
                for key in ("fee_plan_id", "settlement_cutoff_day", "remittance_day",
                            "deposit_custodian", "branch_id"):
                    if key in changes:
                        mirror[key] = changes[key]
            else:
                for key in ("rent_amount", "common_fee_amount", "deposit_amount",
                            "key_money_amount", "payment_due_day", "proration_rule"):
                    if key in changes:
                        mirror[key] = changes[key]
            mirror["terms_version"] = new_version_number
            update(db, actor, table, row, mirror)
            audit(db, actor.user_id, f"g102.{amendment_table}.confirm",
                  amendment_table, amendment_id,
                  f"terms V{new_version_number} (version row {new_version_id})")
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

    @router.get("/management-contracts/{row_id}/terms-versions",
                dependencies=[Depends(staff)])
    def contract_terms_versions(row_id: int):
        with connect() as db:
            get(db, "management_contracts", row_id)
            return db.execute(
                """SELECT * FROM contract_terms_versions WHERE tenant_id=?
                   AND contract_id=? ORDER BY terms_version""",
                (TENANT_ID, row_id),
            ).fetchall()

    @router.get("/leases/{row_id}/terms-versions", dependencies=[Depends(staff)])
    def lease_terms_versions(row_id: int):
        with connect() as db:
            get(db, "leases", row_id)
            return db.execute(
                """SELECT * FROM lease_terms_versions WHERE tenant_id=?
                   AND contract_id=? ORDER BY terms_version""",
                (TENANT_ID, row_id),
            ).fetchall()

    # ------------------------------------------------------------------
    # Remittance destinations (spec 10)
    # ------------------------------------------------------------------
    def mask_destination(row):
        row = dict(row)
        number = row.get("bank_account_number")
        if number:
            row["bank_account_number"] = "****" + number[-3:]
        return row

    @router.get("/remittance-destinations", dependencies=[Depends(staff)])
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
            get(db, "parties", values["payee_party_id"])
            validate_bank_fields(values, required=True)
            try:
                values["effective_from"] = date.fromisoformat(values["effective_from"])
            except (TypeError, ValueError):
                invalid("効力発生日が正しくありません")
            if values.get("evidence_file_id") is not None:
                get(db, "stored_files", values["evidence_file_id"])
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
            row = get(db, "remittance_destinations", row_id, lock=True)
            check_version(payload, row)
            if row["status"] != "PENDING_CONFIRMATION":
                conflict("確認待ちの送金先のみ確定できます")
            if row["created_by"] == actor.user_id:
                invalid("登録者と同じユーザーは確定できません")
            update(db, actor, "remittance_destinations", row,
                   {"status": "ACTIVE", "confirmed_by": actor.user_id})
            audit(db, actor.user_id, "g102.destinations.confirm",
                  "remittance_destinations", row_id, "ACTIVE")
            return mask_destination(get(db, "remittance_destinations", row_id))

        return write(operation)

    # ------------------------------------------------------------------
    # Migration batches (spec 13)
    # ------------------------------------------------------------------
    @router.post("/migration-batches", status_code=201)
    def create_batch(payload: dict, actor=Depends(executive)):
        values = body_of(payload, (
            "batch_code", "migration_kind", "source_description", "cutoff_date",
            "first_open_month", "control_totals",
        ), required=("batch_code", "migration_kind", "source_description",
                     "cutoff_date", "first_open_month", "control_totals"))

        def operation(db):
            try:
                cutoff = date.fromisoformat(values["cutoff_date"])
                first_open = date.fromisoformat(values["first_open_month"]).replace(day=1)
            except (TypeError, ValueError):
                invalid("日付が正しくありません")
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

    @router.post("/migration-batches/{batch_id}/items", status_code=201)
    def add_batch_item(batch_id: int, payload: dict, actor=Depends(executive)):
        values = body_of(payload, (
            "source_system", "source_namespace", "source_record_key",
            "object_category", "source_amount", "target_entity_type",
            "target_entity_id", "source_payload_hash", "item_role",
            "root_item_id", "correction_seq",
        ), required=("source_system", "source_namespace", "source_record_key",
                     "object_category", "source_amount"))

        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] != "DRAFT":
                conflict("下書きのバッチにのみ明細を追加できます")
            role = values.get("item_role") or "ROOT"
            if role not in {"ROOT", "CORRECTION"}:
                invalid("item_role が正しくありません")
            if role == "CORRECTION":
                if type(values.get("root_item_id")) is not int \
                        or type(values.get("correction_seq")) is not int:
                    invalid("訂正明細には root_item_id と correction_seq が必要です")
                root = get(db, "migration_batch_items", values["root_item_id"])
                if root["item_role"] != "ROOT":
                    invalid("訂正先は ROOT 明細でなければなりません")
            identity = (f"{values['source_system']}:{values['source_namespace']}:"
                        f"{values['source_record_key']}")
            if len(identity) > 400:
                invalid("ソース識別キーが長すぎます")
            payload_hash = values.get("source_payload_hash")
            if payload_hash is None:
                payload_hash = hashlib.sha256(
                    json.dumps(values, sort_keys=True, ensure_ascii=False,
                               default=str).encode()).hexdigest()
            if not SHA256_RE.match(payload_hash):
                invalid("source_payload_hash は SHA-256（16進64桁）で指定してください")
            row_id = insert(db, actor, "migration_batch_items", dict(
                values, batch_id=batch_id, source_identity_key=identity,
                source_payload_hash=payload_hash, item_role=role, result="PENDING",
            ))
            audit(db, actor.user_id, "g102.migration.add_item",
                  "migration_batch_items", row_id, identity)
            return get(db, "migration_batch_items", row_id)

        return write(operation)

    @router.post("/migration-batches/{batch_id}/transition")
    def transition_batch(batch_id: int, payload: dict, actor=Depends(executive)):
        action = payload.get("action")

        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            status = batch["status"]
            if action == "validate" and status == "DRAFT":
                update(db, actor, "migration_batches", batch,
                       {"status": "VALIDATED", "validated_by": actor.user_id})
            elif action == "post" and status == "VALIDATED":
                items = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=? AND result='PENDING'""",
                    (TENANT_ID, batch_id),
                ).fetchall()
                if not items:
                    invalid("計上する明細がありません")
                for item in items:
                    update(db, actor, "migration_batch_items", item,
                           {"result": "POSTED", "posted_amount": item["source_amount"]})
                update(db, actor, "migration_batches", batch,
                       {"status": "POSTED", "posted_by": actor.user_id})
            elif action == "reconcile" and status == "POSTED":
                if batch["posted_by"] == actor.user_id:
                    invalid("計上者と同じユーザーは照合できません")
                update(db, actor, "migration_batches", batch,
                       {"status": "RECONCILED", "reconciled_by": actor.user_id})
            elif action == "reverse" and status == "POSTED":
                if batch["posted_by"] == actor.user_id:
                    invalid("計上者と同じユーザーは取消承認できません")
                approval_ref = payload.get("reversal_approval_ref")
                if not (isinstance(approval_ref, str) and approval_ref.strip()):
                    invalid("取消には承認参照（reversal_approval_ref）が必要です")
                items = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=? AND result='POSTED'""",
                    (TENANT_ID, batch_id),
                ).fetchall()
                for item in items:
                    insert(db, actor, "migration_batch_items", dict(
                        batch_id=batch_id, source_system=item["source_system"],
                        source_namespace=item["source_namespace"],
                        source_record_key=item["source_record_key"] + ":REVERSAL",
                        source_identity_key=item["source_identity_key"] + ":REVERSAL",
                        object_category=item["object_category"],
                        source_payload_hash=item["source_payload_hash"],
                        target_entity_type=item["target_entity_type"],
                        target_entity_id=item["target_entity_id"],
                        source_amount=-int(item["source_amount"]),
                        posted_amount=-int(item["posted_amount"] or 0),
                        result="POSTED", item_role="REVERSAL",
                        correction_item_id=item["id"],
                    ))
                    update(db, actor, "migration_batch_items", item,
                           {"result": "REVERSED"})
                update(db, actor, "migration_batches", batch,
                       {"status": "REVERSED", "reversed_by": actor.user_id,
                        "reversal_approval_ref": approval_ref})
            else:
                conflict(f"現在の状態（{status}）では {action} はできません")
            audit(db, actor.user_id, "g102.migration.transition",
                  "migration_batches", batch_id, f"{status} -> {action}")
            return get(db, "migration_batches", batch_id)

        return write(operation)

    @router.get("/migration-batches/{batch_id}", dependencies=[Depends(staff)])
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
    # Stored files + links (spec 12)
    # ------------------------------------------------------------------
    @router.post("/files", status_code=201)
    def register_file(payload: dict, actor=Depends(staff)):
        values = body_of(payload, (
            "storage_key", "original_name", "mime_type", "size_bytes", "sha256",
        ), required=("storage_key", "original_name", "mime_type", "size_bytes",
                     "sha256"))

        def operation(db):
            if not SHA256_RE.match(str(values["sha256"])):
                invalid("sha256 は16進64桁で指定してください")
            if type(values["size_bytes"]) is not int or values["size_bytes"] < 0:
                invalid("size_bytes が正しくありません")
            row_id = insert(db, actor, "stored_files", dict(
                values, uploaded_by=actor.user_id, status="ACTIVE",
            ))
            audit(db, actor.user_id, "g102.files.register", "stored_files",
                  row_id, values["storage_key"])
            return get(db, "stored_files", row_id)

        return write(operation)

    @router.post("/files/{file_id}/links", status_code=201)
    def link_file(file_id: int, payload: dict, actor=Depends(staff)):
        values = body_of(payload, ("entity_type", "entity_id", "link_role",
                                   "visibility_class"),
                         required=("entity_type", "entity_id", "link_role"))

        def operation(db):
            get(db, "stored_files", file_id)
            table = FILE_ENTITY_TABLES.get(values["entity_type"])
            if table is None:
                invalid("entity_type が登録されていません")
            get(db, table, values["entity_id"])
            row_id = insert(db, actor, "file_links", dict(
                values, file_id=file_id, linked_by=actor.user_id,
                visibility_class=values.get("visibility_class") or "INTERNAL",
            ))
            audit(db, actor.user_id, "g102.files.link", "file_links", row_id,
                  f"{values['entity_type']}:{values['entity_id']}")
            return get(db, "file_links", row_id)

        return write(operation)

    @router.delete("/file-links/{link_id}")
    def unlink_file(link_id: int, actor=Depends(staff)):
        def operation(db):
            row = get(db, "file_links", link_id, lock=True)
            if row["link_role"] == "CONFIRMED_FACT":
                invalid("確定事実に紐づくリンクは解除できません")
            db.execute("DELETE FROM file_links WHERE tenant_id=? AND id=?",
                       (TENANT_ID, link_id))
            audit(db, actor.user_id, "g102.files.unlink", "file_links", link_id,
                  row["link_role"])
            return {"deleted": link_id}

        return write(operation)

    @router.get("/files/links", dependencies=[Depends(staff)])
    def list_links(entity_type: str = Query(...), entity_id: int = Query(...)):
        with connect() as db:
            if entity_type not in FILE_ENTITY_TABLES:
                invalid("entity_type が登録されていません")
            return db.execute(
                """SELECT l.*, f.original_name, f.mime_type, f.sha256
                   FROM file_links l JOIN stored_files f
                     ON f.tenant_id=l.tenant_id AND f.id=l.file_id
                   WHERE l.tenant_id=? AND l.entity_type=? AND l.entity_id=?
                   ORDER BY l.id""",
                (TENANT_ID, entity_type, entity_id),
            ).fetchall()

    # ------------------------------------------------------------------
    # Contract-month dispositions (spec 9.4)
    # ------------------------------------------------------------------
    @router.post("/contract-month-dispositions", status_code=201)
    def register_disposition(payload: dict, actor=Depends(manager)):
        values = body_of(payload, ("management_contract_id", "period_month",
                                   "result", "reason"),
                         required=("management_contract_id", "period_month",
                                   "result", "reason"))

        def operation(db):
            contract = get(db, "management_contracts",
                           values["management_contract_id"], lock=True)
            try:
                period = date.fromisoformat(values["period_month"]).replace(day=1)
            except (TypeError, ValueError):
                invalid("対象月が正しくありません")
            if values["result"] != "SKIPPED":
                invalid("G1-02 で登録できるのは SKIPPED のみです")
            # Evidence is computed server-side; any nonzero fact in the
            # month blocks a SKIPPED registration (spec 9.4).
            charges = db.execute(
                """SELECT COUNT(*) AS n, COALESCE(SUM(rc.amount),0) AS amount
                   FROM rent_charges rc
                   JOIN leases l ON l.tenant_id=rc.tenant_id AND l.id=rc.lease_id
                   JOIN management_contract_units cu
                     ON cu.tenant_id=l.tenant_id AND cu.unit_id=l.unit_id
                   WHERE rc.tenant_id=? AND cu.management_contract_id=?
                     AND rc.service_month=?""",
                (TENANT_ID, contract["id"], period),
            ).fetchone()
            settlements = db.execute(
                """SELECT COUNT(*) AS n FROM owner_settlements WHERE tenant_id=?
                   AND management_contract_id=? AND settlement_month=?""",
                (TENANT_ID, contract["id"], period),
            ).fetchone()
            accruals = db.execute(
                """SELECT COUNT(*) AS n FROM management_fee_accruals
                   WHERE tenant_id=? AND management_contract_id=? AND period_month=?""",
                (TENANT_ID, contract["id"], period),
            ).fetchone()
            evidence = {
                "rent_charges_count": int(charges["n"]),
                "rent_charges_amount": int(charges["amount"]),
                "settlements_count": int(settlements["n"]),
                "fee_accruals_count": int(accruals["n"]),
            }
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
            row = get(db, "contract_month_dispositions", row_id, lock=True)
            check_version(payload, row)
            if row["status"] != "REGISTERED":
                conflict("登録済みのもののみ確定できます")
            if row["registered_by"] == actor.user_id:
                invalid("登録者と同じユーザーは確定できません")
            update(db, actor, "contract_month_dispositions", row,
                   {"status": "CONFIRMED", "confirmed_by": actor.user_id})
            audit(db, actor.user_id, "g102.dispositions.confirm",
                  "contract_month_dispositions", row_id, "CONFIRMED")
            return get(db, "contract_month_dispositions", row_id)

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

    # ------------------------------------------------------------------
    # Read-only recalculation (spec 6.2 / 7.4). Posting engines are G1-03;
    # these endpoints only recompute balances from stored facts.
    # Interpretation (disclosed in docs/g1-02-constraints.md): R = EFFECTIVE
    # settlement deductions net; W = WRITE_OFF dispositions net; L = other
    # dispositions net; B = A - R - W - L.
    # ------------------------------------------------------------------
    @router.get("/recalc/management-fee", dependencies=[Depends(staff)])
    def recalc_management_fee(management_contract_id: int = Query(...),
                              month: str = Query(...)):
        try:
            period = date.fromisoformat(month).replace(day=1)
        except (TypeError, ValueError):
            invalid("対象月が正しくありません")
        with connect() as db:
            get(db, "management_contracts", management_contract_id)
            accrued = db.execute(
                """SELECT COALESCE(SUM(accrued_amount),0) AS a
                   FROM management_fee_accruals WHERE tenant_id=?
                   AND management_contract_id=? AND period_month=?
                   AND status<>'CANCELLED'""",
                (TENANT_ID, management_contract_id, period),
            ).fetchone()["a"]
            recovered = db.execute(
                """SELECT COALESCE(SUM(d.amount),0) AS r
                   FROM management_fee_deductions d
                   JOIN management_fee_accruals a
                     ON a.tenant_id=d.tenant_id AND a.id=d.root_accrual_id
                   WHERE d.tenant_id=? AND a.management_contract_id=?
                   AND a.period_month=? AND d.effective_status='EFFECTIVE'""",
                (TENANT_ID, management_contract_id, period),
            ).fetchone()["r"]
            dispositions = db.execute(
                """SELECT x.disposition_type, COALESCE(SUM(x.amount),0) AS total
                   FROM management_fee_dispositions x
                   JOIN management_fee_accruals a
                     ON a.tenant_id=x.tenant_id AND a.id=x.root_accrual_id
                   WHERE x.tenant_id=? AND a.management_contract_id=?
                   AND a.period_month=? GROUP BY x.disposition_type""",
                (TENANT_ID, management_contract_id, period),
            ).fetchall()
            write_off = sum(int(row["total"]) for row in dispositions
                            if row["disposition_type"] == "WRITE_OFF")
            other = sum(int(row["total"]) for row in dispositions
                        if row["disposition_type"] != "WRITE_OFF")
            credits = db.execute(
                """SELECT COALESCE(SUM(c.amount - c.settled_amount),0) AS open_amount
                   FROM management_fee_credits c
                   JOIN management_fee_accruals a
                     ON a.tenant_id=c.tenant_id AND a.id=c.root_accrual_id
                   WHERE c.tenant_id=? AND a.management_contract_id=?
                   AND a.period_month=? AND c.status='OPEN'""",
                (TENANT_ID, management_contract_id, period),
            ).fetchone()["open_amount"]
            a, r = int(accrued), int(recovered)
            return {
                "management_contract_id": management_contract_id, "month": period,
                "A_accrued": a, "R_recovered": r, "W_write_off": write_off,
                "L_dispositions": other, "B_balance": a - r - write_off - other,
                "credits_open": int(credits),
            }

    @router.get("/recalc/expense-liability", dependencies=[Depends(staff)])
    def recalc_expense_liability(liability_id: int = Query(...)):
        with connect() as db:
            liability = get(db, "expense_liabilities", liability_id)
            confirmed = int(liability["amount"])
            fulfilled = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS f,
                          COALESCE(SUM(pending_amount),0) AS wt
                   FROM liability_fulfillments WHERE tenant_id=? AND liability_id=?""",
                (TENANT_ID, liability_id),
            ).fetchone()
            reservations = db.execute(
                """SELECT COALESCE(SUM(reserved_amount),0) AS q
                   FROM expense_reservations WHERE tenant_id=? AND liability_id=?
                   AND status='ACTIVE'""",
                (TENANT_ID, liability_id),
            ).fetchone()
            payments = db.execute(
                """SELECT refund_kind, COALESCE(SUM(paid_amount),0) AS total,
                          COALESCE(SUM(t_consumed_amount),0) AS t
                   FROM expense_payments WHERE tenant_id=? AND liability_id=?
                   AND reversal_of_id IS NULL GROUP BY refund_kind""",
                (TENANT_ID, liability_id),
            ).fetchall()
            paid = sum(int(row["total"]) for row in payments
                       if row["refund_kind"] is None)
            cost_reduction = sum(int(row["total"]) for row in payments
                                 if row["refund_kind"] == "COST_REDUCTION")
            withdrawal = sum(int(row["total"]) for row in payments
                             if row["refund_kind"] == "PAYMENT_WITHDRAWAL")
            t_consumed = sum(int(row["t"]) for row in payments)
            advances = db.execute(
                """SELECT COALESCE(SUM(amount - settled_amount),0) AS open_amount
                   FROM advance_refund_obligations WHERE tenant_id=?
                   AND liability_id=? AND status='OPEN'""",
                (TENANT_ID, liability_id),
            ).fetchone()["open_amount"]
            f = int(fulfilled["f"])
            return {
                "liability_id": liability_id,
                "C_confirmed": confirmed, "F_fulfilled": f,
                "U_unfulfilled": confirmed - f,
                "Q_reserved": int(reservations["q"]),
                "P_paid": paid, "R_cost_reduction": cost_reduction,
                "W_withdrawal": withdrawal, "T_consumed": t_consumed,
                "L_advance_open": int(advances),
                "D_advance": paid - cost_reduction + int(advances) + t_consumed,
                "Wt_pending_transfer": int(fulfilled["wt"]),
            }

    app.include_router(router)
    return {
        "get": get, "insert": insert, "update": update, "write": write,
        "month_closed": month_closed,
    }
